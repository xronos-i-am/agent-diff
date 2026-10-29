"""Обмен со страницей: сервер принимает выделенные фрагменты, watch доставляет их агенту."""

import contextlib
import http.server
import json
import os
import secrets
import signal
import sys
import threading
import time

from page import build_page, open_window


# Вкладка шлёт alive раз в минуту: молчит три — закрыта, даже если bye не дошёл
TAB_TTL = 180
# watch трогает watch.alive раз в 0,5 с: файл старше двух минут — агент не слушает
WATCH_TTL = 120
# Сколько POST note ждёт, пока watch напечатает фрагмент агенту
DELIVER_WAIT = 10
# Без вкладок и без агента сервер ждёт меньше: комментарии со страницы всё равно некому получить
NO_AGENT_IDLE = 5 * 60


def read_delivered(path):
    try:
        with open(os.path.join(path, "delivered")) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def listening(now, watch_mtime, delivered, posted):
    """Агент слушает, пока watch.alive свежий и ни один фрагмент не ждёт доставки дольше DELIVER_WAIT."""
    if watch_mtime is None or now - watch_mtime > WATCH_TTL:
        return False
    return not any(i > delivered and now - t > DELIVER_WAIT for i, t in posted.items())


def should_stop(now, started, tabs, bye_at, agent, idle_limit):
    """Пора гаснуть: вкладок нет дольше idle_limit, а без агента — дольше NO_AGENT_IDLE.

    tabs — когда каждая вкладка последний раз слала alive, bye_at — когда последняя попрощалась."""
    present = max([started, bye_at] + [t + TAB_TTL for t in tabs.values()])
    return now - present > (idle_limit if agent else min(idle_limit, NO_AGENT_IDLE))


def serve(path, open_browser, port, idle_minutes=30):
    """Отдаёт страницу и принимает фрагменты с комментарием в feedback.jsonl; гаснет, когда вкладок нет."""
    # Любой сайт в браузере может слать запросы на 127.0.0.1: без токена в адресе сервер не отвечает
    token = secrets.token_urlsafe(16)
    feedback = os.path.join(path, "feedback.jsonl")
    alive = os.path.join(path, "watch.alive")
    lock = threading.Lock()
    tabs, posted = {}, {}
    state = {"started": time.time(), "bye_at": 0.0}

    def agent_listening():
        try:
            mtime = os.path.getmtime(alive)
        except OSError:
            mtime = None
        with lock:
            return listening(time.time(), mtime, read_delivered(path), dict(posted))

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, ctype):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != f"/{token}/":
                return self.reply(404, "нет такой страницы", "text/plain; charset=utf-8")
            # Страница собирается заново на каждый запрос: правка аннотации видна после обновления
            page_html, _ = build_page(path)
            self.reply(200, page_html, "text/html; charset=utf-8")

        def do_POST(self):
            # application/json с чужого сайта браузер шлёт только после preflight, а на него сервер не отвечает
            action = self.path.removeprefix(f"/{token}/")
            if action not in ("note", "alive", "bye") or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply(404, "нет такого адреса", "text/plain; charset=utf-8")
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            getattr(self, f"post_{action}")(body)

        def post_alive(self, body):
            with lock:
                tabs[str(body.get("tab"))] = time.time()
            self.reply(200, json.dumps({"listening": agent_listening(), "delivered": read_delivered(path)}),
                       "application/json")

        def post_bye(self, body):
            with lock:
                tabs.pop(str(body.get("tab")), None)
                state["bye_at"] = time.time()
            self.reply(200, "{}", "application/json")

        def post_note(self, note):
            with lock:
                count = 0
                if os.path.exists(feedback):
                    with open(feedback) as f:
                        count = sum(1 for _ in f)
                record = {"id": count + 1, **{k: note.get(k) for k in ("path", "side", "start", "end", "code", "text")}}
                with open(feedback, "a") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
                posted[record["id"]] = time.time()
            # Ответ ждёт watch: страница сразу видит, получил ли агент фрагмент
            deadline = time.time() + DELIVER_WAIT
            while read_delivered(path) < record["id"] and time.time() < deadline:
                time.sleep(0.2)
            self.reply(200, json.dumps({"id": record["id"], "delivered": read_delivered(path) >= record["id"]}),
                       "application/json")

    # Фоновый процесс пишет вывод в файл блоками: без построчного сброса агент не увидит строк, пока сервер жив
    sys.stdout.reconfigure(line_buffering=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{srv.server_port}/{token}/"
    url_file = os.path.join(path, "server.url")
    with open(url_file, "w") as f:
        f.write(url + "\n")
    _, warnings = build_page(path)
    for w in warnings:
        print(f"!!! {w}")
    print(f"страница: {url}", flush=True)
    if open_browser:
        open_window(url)

    def idle():
        while True:
            time.sleep(5)
            with lock:
                tabs_ = dict(tabs)
            if should_stop(time.time(), state["started"], tabs_, state["bye_at"], agent_listening(), idle_minutes * 60):
                print("сервер остановлен: страница закрыта", flush=True)
                srv.shutdown()
                return

    # TaskStop шлёт SIGTERM: без обработчика server.url остался бы, и watch ждал бы погасший сервер
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    threading.Thread(target=idle, daemon=True).start()
    try:
        srv.serve_forever()
    finally:
        # Без server.url watch понимает, что разбор окончен, и выходит
        with contextlib.suppress(OSError):
            os.remove(url_file)


# Длинный фрагмент целиком лежит в feedback.jsonl: в уведомлении агенту хватает начала
WATCH_CODE_LINES = 40


def watch(path):
    """Печатает фрагменты, которые агент ещё не получил, и ждёт новых; доставленное помнит в delivered.

    Выходит с кодом 0, когда сервер погас и удалил server.url."""
    feedback = os.path.join(path, "feedback.jsonl")
    delivered = os.path.join(path, "delivered")
    alive = os.path.join(path, "watch.alive")
    url_file = os.path.join(path, "server.url")
    seen = read_delivered(path)
    while True:
        # Сервер по свежести watch.alive решает, слушает ли агент
        with open(alive, "a"):
            os.utime(alive)
        if os.path.exists(feedback):
            with open(feedback) as f:
                records = [json.loads(line) for line in f if line.strip()]
            for r in records:
                if r["id"] <= seen:
                    continue
                lines = (r.get("code") or "").split("\n")
                where = f"{r.get('side')}:{r.get('start')}" + (f"–{r.get('end')}" if r.get("end") != r.get("start") else "")
                out_ = [f"◆ agent-diff #{r['id']} · {r.get('path')} {where}"]
                out_ += [f"  │ {line}" for line in lines[:WATCH_CODE_LINES]]
                if len(lines) > WATCH_CODE_LINES:
                    out_.append(f"  │ … ещё {len(lines) - WATCH_CODE_LINES} строк — #{r['id']} в {feedback}")
                out_.append(f"  комментарий: {r.get('text')}")
                print("\n".join(out_), flush=True)
                seen = r["id"]
                with open(delivered, "w") as f:
                    f.write(str(seen))
        # Фрагменты уже напечатаны: последний комментарий перед закрытием страницы не теряется
        if not os.path.exists(url_file):
            print("разбор окончен: страница закрыта", flush=True)
            return
        time.sleep(0.5)
