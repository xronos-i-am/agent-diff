"""Обмен со страницей: сервер принимает выделенные фрагменты, next доставляет их агенту,
а ответы агента и правки аннотации сервер отдаёт странице."""

import contextlib
import fcntl
import http.server
import json
import os
import secrets
import select
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import live
from page import build_page, data_version, open_window, page_data, read_delivered, read_jsonl, window_cmd


# Вкладка шлёт alive раз в минуту: молчит три — закрыта, даже если bye не дошёл
TAB_TTL = 180
# next трогает agent.alive всё время, пока ждёт фрагментов, сколько бы ни шёл его --wait, а между вызовами
# агент отвечает на прошлую пачку: файл старше пяти минут — агент не слушает, а не занят ответом
LISTEN_TTL = 5 * 60
# Сколько POST note ждёт, пока next напечатает фрагмент агенту: агент, который ждёт, получает его сразу,
# а занятый ответом — следующим вызовом, и страница ставит фрагмент в очередь
DELIVER_WAIT = 10
# Без вкладок и без агента сервер ждёт меньше: комментарии со страницы всё равно некому получить
NO_AGENT_IDLE = 5 * 60
# Окно, которое открыл сервер, закрыто: заново его открывает --open, а не ссылка из чата, так что ждать
# полчаса незачем; минуты хватает на перезагрузку и на --open вслед за случайным закрытием
WINDOW_IDLE = 60
# Сколько POST events ждёт ответа агента или правки аннотации, прежде чем ответить пусто:
# висящий запрос держит поток сервера, а страница переподключается сразу, так что ждать дольше незачем
EVENTS_WAIT = 25
# Как часто POST events проверяет файлы: ответ агента появляется на странице с такой задержкой
EVENTS_POLL = 0.3
# Агент зовёт next следующим шагом после старта сервера, обычно за десяток секунд; окно ждёт его,
# чтобы страница не начинала с «агент не слушает», а без next всё равно открывается и честно это показывает
OPEN_WAIT = 30
# next трогает agent.alive раз в 0,5 с: чаще проверять незачем
LISTEN_POLL = 0.5
# Сколько раз GET пробует собрать страницу, пока агент дописывает annotations.json: около трёх секунд
GET_RETRIES = 10
# Как часто сервер снимает рабочее дерево, пока страница ждёт событий: снимок стоит сотые доли секунды,
# а правка агента появляется на странице с такой задержкой
REFRESH_EVERY = 1.5
# Признак готовности в канале от сервера к start: нулевой байт не встретится в выводе старта
READY = "\0"
# Сервер гасит потоки и удаляет server.url за доли секунды: пять секунд — с запасом на занятую машину
STOP_WAIT = 5
# Старт сервера — сборка страницы из map.json, секунды даже на большом MR: минута — с запасом на занятую машину
START_WAIT = 60
# start запускает сервер отдельным процессом той же командой, что и человек, только с --foreground
TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent-diff")


def pending_events(path, cursor, version, keys=()):
    """Что страница ещё не видела: ответы после первых cursor и данные страницы, если их версия не version.

    Файл с ключом из keys у страницы уже есть: вместо него — только ключ. Пустой словарь — нового нет;
    аннотация, которая не разбирается как JSON, ещё дописывается."""
    events = {}
    replies = read_jsonl(path, "replies.jsonl")[cursor:]
    if replies:
        events.update(replies=replies, cursor=cursor + len(replies))
    if data_version(path) != version:
        with contextlib.suppress(ValueError):
            data, _ = page_data(path)
            known = set(keys)
            data["files"] = [{"key": f["key"]} if f["key"] in known else f for f in data["files"]]
            events.update(data=data)
    return events


def wait_agent(alive, since, timeout):
    """Ждёт, пока next тронет agent.alive позже since; True — дождался, False — вышел timeout.

    Файл от прошлого разбора в том же каталоге старше since и не считается."""
    deadline = time.time() + timeout
    while True:
        with contextlib.suppress(OSError):
            if os.path.getmtime(alive) >= since:
                return True
        if time.time() >= deadline:
            return False
        time.sleep(LISTEN_POLL)


def write_reply(path, note_id, text):
    """Дописывает ответ агента на фрагмент #note_id в replies.jsonl; фрагмента нет — ValueError."""
    if not any(r["id"] == note_id for r in read_jsonl(path, "feedback.jsonl")):
        raise ValueError(f"нет фрагмента #{note_id}")
    with open(os.path.join(path, "replies.jsonl"), "a") as f:
        f.write(json.dumps({"id": note_id, "text": text}, ensure_ascii=False) + "\n")


def clear_feedback(path):
    """Удаляет файлы переписки: feedback.jsonl, replies.jsonl и delivered."""
    lock_file = os.path.join(path, "next.lock")
    with contextlib.suppress(OSError):
        with open(lock_file, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for name in ("feedback.jsonl", "replies.jsonl", "delivered"):
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(path, name))


def listening(now, alive_mtime):
    """Агент слушает, пока next трогал agent.alive не раньше LISTEN_TTL назад.

    Фрагмент, который ждёт доставки, ещё не значит, что агент не слушает: он отвечает на прошлую пачку,
    а фрагмент уйдёт со следующим вызовом."""
    return alive_mtime is not None and now - alive_mtime <= LISTEN_TTL


def should_stop(now, started, tabs, bye_at, agent, idle_limit, window_closed=False):
    """Пора гаснуть: вкладок нет дольше idle_limit, без агента — дольше NO_AGENT_IDLE,
    а когда закрыты все окна, которые открыл сервер, — дольше WINDOW_IDLE.

    started — когда сервер запущен или последний раз открыл окно, tabs — когда каждая вкладка последний раз
    слала alive, bye_at — когда последняя попрощалась."""
    present = max([started, bye_at] + [t + TAB_TTL for t in tabs.values()])
    limit = idle_limit if agent else min(idle_limit, NO_AGENT_IDLE)
    return now - present > (min(limit, WINDOW_IDLE) if window_closed else limit)


def serve(path, open_browser, port, idle_minutes=30, ready_fd=None):
    """Отдаёт страницу и принимает фрагменты с комментарием в feedback.jsonl; гаснет, когда вкладок нет.

    ready_fd — канал готовности от start: в него идёт вывод старта, а когда порт слушается — READY и закрытие."""
    # Любой сайт в браузере может слать запросы на 127.0.0.1: без токена в адресе сервер не отвечает
    token = secrets.token_urlsafe(16)
    feedback = os.path.join(path, "feedback.jsonl")
    alive = os.path.join(path, "agent.alive")
    lock = threading.Lock()
    tabs = {}
    # Процессы окон, которые открыл сервер: закрыты все — страницу закрыли, а не ушли в другую вкладку
    windows = []
    state = {"started": time.time(), "opened_at": 0.0, "bye_at": 0.0, "refreshed": 0.0, "refresh_error": None}
    refreshing = threading.Lock()

    def refresh(force=False):
        """Снимает рабочее дерево, если с прошлого раза прошло REFRESH_EVERY: новый снимок — новые данные страницы."""
        if not force and time.time() - state["refreshed"] < REFRESH_EVERY:
            return
        if not refreshing.acquire(blocking=force):
            return
        try:
            live.refresh(path)
            state["refresh_error"] = None
        except Exception as e:
            # Ошибка повторяется на каждом снимке: агенту хватает её первого раза
            if str(e) != state["refresh_error"]:
                state["refresh_error"] = str(e)
                print(f"!!! правки рабочего дерева не показаны: {e}", flush=True)
        finally:
            state["refreshed"] = time.time()
            refreshing.release()

    def agent_listening():
        try:
            mtime = os.path.getmtime(alive)
        except OSError:
            mtime = None
        # agent.alive от прошлого разбора в том же каталоге не значит, что этого сервера кто-то ждёт
        if mtime is not None and mtime < state["started"]:
            mtime = None
        return listening(time.time(), mtime)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, body, ctype):
            data = body.encode()
            # Закрытая или обновлённая вкладка рвёт соединение, чаще всего висящий long-poll: трассировка в выводе сервера
            # читалась бы как его падение, а отвечать уже некому
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

        def do_GET(self):
            if self.path != f"/{token}/":
                return self.reply(404, "нет такой страницы", "text/plain; charset=utf-8")
            # Страница собирается заново на каждый запрос: в ней последний снимок, аннотация и вся переписка
            refresh(force=True)
            for _ in range(GET_RETRIES):
                with contextlib.suppress(ValueError):
                    page_html, _ = build_page(path)
                    return self.reply(200, page_html, "text/html; charset=utf-8")
                time.sleep(EVENTS_POLL)
            self.reply(503, "агент дописывает annotations.json — обновите страницу через пару секунд",
                       "text/plain; charset=utf-8")

        def do_POST(self):
            # application/json с чужого сайта браузер шлёт только после preflight, а на него сервер не отвечает
            action = self.path.removeprefix(f"/{token}/")
            if action not in ("note", "alive", "bye", "events", "open", "stop", "clear_feedback") or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply(404, "нет такого адреса", "text/plain; charset=utf-8")
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            getattr(self, f"post_{action}")(body)

        def post_clear_feedback(self, body):
            with lock:
                clear_feedback(path)
            self.reply(200, "{}", "application/json")

        def post_alive(self, body):
            with lock:
                tabs[str(body.get("tab"))] = time.time()
            self.reply(200, json.dumps({"listening": agent_listening(), "delivered": read_delivered(path)}),
                       "application/json")

        def post_events(self, body):
            # Long-poll: запрос висит, пока не появится новое, и страница получает ответ агента сразу
            deadline = time.time() + EVENTS_WAIT
            while True:
                refresh()
                events = pending_events(path, int(body.get("cursor") or 0), str(body.get("version")), body.get("keys") or ())
                if events or time.time() >= deadline:
                    break
                time.sleep(EVENTS_POLL)
            self.reply(200, json.dumps(events, ensure_ascii=False), "application/json")

        def post_bye(self, body):
            with lock:
                tabs.pop(str(body.get("tab")), None)
                state["bye_at"] = time.time()
            self.reply(200, "{}", "application/json")

        def post_stop(self, body):
            print("сервер остановлен: --stop", flush=True)
            self.reply(200, "{}", "application/json")
            # shutdown ждёт выхода serve_forever: из потока обработчика — только отдельным потоком
            threading.Thread(target=srv.shutdown).start()

        def post_open(self, body):
            cmd = window_cmd(url)
            if cmd:
                open_page_window(cmd)
            self.reply(200, json.dumps({"opened": bool(cmd)}), "application/json")

        def post_note(self, note):
            with lock:
                count = 0
                if os.path.exists(feedback):
                    with open(feedback) as f:
                        count = sum(1 for _ in f)
                fields = ("kind", "path", "side", "start", "end", "code", "text", "thread", "snapshot")
                record = {"id": count + 1, **{k: note.get(k) for k in fields if note.get(k) is not None}}
                with open(feedback, "a") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            # Ответ ждёт next: страница сразу видит, получил ли агент фрагмент
            deadline = time.time() + DELIVER_WAIT
            while read_delivered(path) < record["id"] and time.time() < deadline:
                time.sleep(0.2)
            self.reply(200, json.dumps({"id": record["id"], "delivered": read_delivered(path) >= record["id"]}),
                       "application/json")

    # Фоновый процесс пишет вывод в файл блоками: без построчного сброса агент не увидит строк, пока сервер жив
    sys.stdout.reconfigure(line_buffering=True)
    # SIGTERM до первого файла каталога: без обработчика finally не убрал бы server.url, и next ждал бы погасший сервер
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{srv.server_port}/{token}/"
    url_file = os.path.join(path, "server.url")

    def open_page_window(cmd):
        proc = open_window(cmd)
        with lock:
            state["opened_at"] = time.time()
            # xdg-open выходит, как только передал адрес браузеру: его выход не значит, что страницу закрыли
            if cmd[0] != "xdg-open":
                windows.append(proc)

    def open_after_agent():
        wait_agent(alive, state["started"], OPEN_WAIT)
        open_page_window(cmd)

    def idle():
        while True:
            time.sleep(5)
            with lock:
                tabs_ = dict(tabs)
                # poll заодно забирает код выхода закрытого окна, и зомби Chrome не остаётся
                window_closed = bool(windows) and all(w.poll() is not None for w in windows)
                started = max(state["started"], state["opened_at"])
            if should_stop(time.time(), started, tabs_, state["bye_at"], agent_listening(), idle_minutes * 60,
                           window_closed):
                print("сервер остановлен: страница закрыта", flush=True)
                srv.shutdown()
                return

    try:
        with open(url_file, "w") as f:
            f.write(url + "\n")
        ready = os.fdopen(ready_fd, "w") if ready_fd is not None else sys.stdout
        with contextlib.redirect_stdout(ready):
            _, warnings = build_page(path)
            for w in warnings:
                print(f"!!! {w}")
            # Без браузера строка «откройте адрес вручную» нужна при старте: start повторяет только его вывод
            cmd = window_cmd(url) if open_browser else None
            print(f"страница: {url}", flush=True)
        if ready_fd is not None:
            ready.write(READY)
            ready.close()
        if cmd:
            threading.Thread(target=open_after_agent, daemon=True).start()
        threading.Thread(target=idle, daemon=True).start()
        srv.serve_forever()
    finally:
        # Без server.url next понимает, что разбор окончен, и выходит
        with contextlib.suppress(OSError):
            os.remove(url_file)


def start(path, open_browser, port, idle_minutes=30):
    """Запускает сервер отдельным процессом и ждёт, пока он не начнёт слушать порт; код выхода — 0, если слушает.

    Готов сервер, когда прислал READY в канал готовности, а не по строке вывода: упавший сервер закрывает
    канал без READY. Вывод сервера после старта идёт в server.log."""
    r, w = os.pipe()
    cmd = [sys.executable, "-B", TOOL, "--serve", path, "--foreground", "--ready-fd", str(w),
           "--port", str(port), "--idle-minutes", str(idle_minutes)] + ([] if open_browser else ["--no-open"])
    log_path = os.path.join(path, "server.log")
    with open(log_path, "w") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                pass_fds=(w,), start_new_session=True)
    os.close(w)
    chunks, deadline = [], time.time() + START_WAIT
    with os.fdopen(r, "rb") as f:
        while (left := deadline - time.time()) > 0 and select.select([f], [], [], left)[0]:
            chunk = os.read(f.fileno(), 65536)
            if not chunk:
                break
            chunks.append(chunk)
    shown = b"".join(chunks).decode(errors="replace")
    if shown.endswith(READY):
        print(shown[:-len(READY)], end="")
        return 0
    if time.time() >= deadline and proc.poll() is None:
        # Срок вышел, а READY нет: сервер завис на старте. Закрытый раньше срока канал — упавший сервер, он выходит сам
        proc.terminate()
        print(f"agent-diff: сервер не начал слушать порт за {START_WAIT} с")
    proc.wait()
    print(shown, end="")
    with open(log_path) as f:
        print(f.read(), end="")
    return 1


def stop(path):
    """Просит сервер страницы из path погаснуть и ждёт, пока он не удалит server.url; сервера нет — ValueError.

    Просьба идёт по адресу с токеном, а не сигналом по pid: погасший сервер не отвечает, и чужой процесс
    с тем же pid её не получит."""
    url_file = os.path.join(path, "server.url")
    try:
        with open(url_file) as f:
            url = f.read().strip()
    except FileNotFoundError:
        raise ValueError("сервер страницы уже погас") from None
    req = urllib.request.Request(url + "stop", b"{}", {"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=5).close()
    except OSError:
        # server.url от сервера, которого убили без finally: next ждал бы его до таймаута
        with contextlib.suppress(OSError):
            os.remove(url_file)
        raise ValueError("сервер страницы уже погас — server.url от него убран") from None
    deadline = time.time() + STOP_WAIT
    while os.path.exists(url_file):
        if time.time() >= deadline:
            raise ValueError(f"сервер страницы не погас за {STOP_WAIT} с")
        time.sleep(0.1)
    print("сервер остановлен")


# Длинный фрагмент целиком лежит в feedback.jsonl: в выводе агенту хватает начала
NOTE_CODE_LINES = 40
# Ответ в ветке напоминает агенту его последний ответ в ней: начала хватает, чтобы узнать разговор
NOTE_REPLY_LINES = 5
# Сколько next ждёт фрагментов без --wait, прежде чем выйти пустым: обычный вызов шелла у Codex ограничен
# 5 минутами, а висящую дольше команду харнесс убил бы, не дав ей сказать, что делать дальше.
# Фоновой команде SKILL.md велит --wait 540: каждый её выход будит агента, а фон у Kimi Code по умолчанию
# живёт 10 минут, у Claude Code — 30
NEXT_WAIT = 240


def wait_arg(wait):
    """Ключ --wait для команд, которые next и reply печатают агенту: цикл ждёт так же долго, как начатый."""
    return "" if wait is None else f" --wait {wait:g}"


def last_reply(replies, ids):
    """Последний ответ агента на фрагменты ids или None."""
    texts = [r["text"] for r in replies if r["id"] in ids]
    return texts[-1] if texts else None


def wants_reply(r):
    """Фрагмент с комментарием ждёт ответа агента, а просьба о повторном анализе — нет."""
    return r.get("kind") != "reanalyze" and r.get("text") is not None


def prepare_cmd(path):
    """Команда --prepare повторного анализа: те же цель, база и пороги, что у разбора path, и тот же каталог.
    По памяти агент мог бы их спутать, а --prepare без каталога положил бы данные мимо страницы.
    None — разбор не живой: повторного анализа у него нет."""
    with open(os.path.join(path, "map.json")) as f:
        cfg = json.load(f).get("live")
    if not cfg:
        return None
    args = [TOOL]
    for key, value in (("--base", cfg.get("base")), ("--remote", cfg.get("remote"))):
        if value:
            args += [key, value]
    args += ["-M", str(cfg["renames"]), "--min-lines", str(cfg["min_lines"]), "--prepare", path]
    return f"cd {shlex.quote(cfg['root'])} && {shlex.join(args)}"


def note_block(path, r, records, wait=None):
    """Блок `◆ agent-diff #N` фрагмента r для агента; records — все фрагменты каталога, для веток;
    wait — --wait, с которым ждёт команда ответа."""
    feedback = os.path.join(path, "feedback.jsonl")
    lines = (r.get("code") or "").split("\n")
    where = f"{r.get('side')}:{r.get('start')}" + (f"–{r.get('end')}" if r.get("end") != r.get("start") else "")
    # Правые строки фрагмента — на снимке, который показывала страница: после правок он новее
    # разобранного, а левые всегда на базе разбора
    where += f" · снимок {r['snapshot'][:10]}" if r.get("snapshot") and r.get("side") == "new" else ""
    thread = r.get("thread")
    if r.get("kind") == "reanalyze":
        # Просьба без строк и комментария: агенту хватает её названия и команды разбора
        out_ = [f"◆ agent-diff #{r['id']} · повторный анализ",
                "  человек просит разобрать рабочее дерево заново"]
        cmd = prepare_cmd(path)
        if cmd:
            out_.append(f"  разобрать заново: {cmd}")
    elif thread:
        # Код ветки агент уже видел в её первом фрагменте: вместо кода — его последний ответ в ветке
        ids = {x["id"] for x in records if x["id"] == thread or x.get("thread") == thread}
        out_ = [f"◆ agent-diff #{r['id']} · ответ в ветке #{thread} · {r.get('path')} {where}"]
        answer = last_reply(read_jsonl(path, "replies.jsonl"), ids - {r["id"]})
        if answer:
            answer_lines = answer.split("\n")
            out_.append("  твой последний ответ в ветке:")
            out_ += [f"  🤖 {line}" for line in answer_lines[:NOTE_REPLY_LINES]]
            if len(answer_lines) > NOTE_REPLY_LINES:
                out_.append(f"  🤖 … ещё {len(answer_lines) - NOTE_REPLY_LINES} строк — "
                            f"в {os.path.join(path, 'replies.jsonl')}")
    else:
        out_ = [f"◆ agent-diff #{r['id']} · {r.get('path')} {where}"]
        out_ += [f"  │ {line}" for line in lines[:NOTE_CODE_LINES]]
        if len(lines) > NOTE_CODE_LINES:
            out_.append(f"  │ … ещё {len(lines) - NOTE_CODE_LINES} строк — #{r['id']} в {feedback}")
    if wants_reply(r):
        out_.append(f"  комментарий: {r.get('text')}")
        # Номер ответа — этого блока, а не ветки: ответ встаёт под тем фрагментом, на который отвечает
        out_.append(f"  ответ — текст в stdin: {TOOL} --reply {path} {r['id']}{wait_arg(wait)}")
    return "\n".join(out_)


def next_notes(path, wait=None):
    """Ждёт фрагменты, которые агент ещё не получил, печатает их одной пачкой и выходит; доставленное помнит в delivered.

    Пока ждёт, трогает agent.alive: по нему сервер решает, слушает ли агент. Без фрагментов выходит через wait
    секунд, без wait — через NEXT_WAIT, а когда сервер погас и удалил server.url, — сразу. Ждёт только последний вызов: прежний выходит,
    и ждущих процессов не становится больше от ответа на старый фрагмент или лишнего --next."""
    alive = os.path.join(path, "agent.alive")
    url_file = os.path.join(path, "server.url")
    owner_file = os.path.join(path, "next.owner")
    me = secrets.token_hex(8)
    deadline = time.time() + (NEXT_WAIT if wait is None else wait)
    with open(owner_file, "w") as f:
        f.write(me)
    while True:
        with open(alive, "a"):
            os.utime(alive)
        # Под замком: прежний вызов, ещё не заметивший нового, не напечатает тот же фрагмент второй раз
        with open(os.path.join(path, "next.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with open(owner_file) as f:
                if f.read() != me:
                    print("ожидание перешло к новому вызову --next или --reply: этот вышел, звать заново не нужно",
                          flush=True)
                    return
            seen = read_delivered(path)
            records = read_jsonl(path, "feedback.jsonl")
            fresh = [r for r in records if r["id"] > seen]
            if fresh:
                print("\n".join(note_block(path, r, records, wait) for r in fresh))
                print(f"ждать следующих: ответ на последний фрагмент ждёт сам, а без строки «ответ — текст в stdin» — "
                      f"{TOOL} --next {path}{wait_arg(wait)}", flush=True)
                with open(os.path.join(path, "delivered"), "w") as f:
                    f.write(str(fresh[-1]["id"]))
                return
        # Фрагменты уже напечатаны: последний комментарий перед закрытием страницы не теряется
        if not os.path.exists(url_file):
            print("разбор окончен: страница закрыта", flush=True)
            return
        if time.time() >= deadline:
            if server_gone(url_file):
                print("разбор окончен: сервер страницы погас без --stop", flush=True)
            else:
                print(f"фрагментов нет — ждать дальше: {TOOL} --next {path}{wait_arg(wait)}", flush=True)
            return
        time.sleep(LISTEN_POLL)


def server_gone(url_file):
    """Сервер из server.url не отвечает: его убили без finally, и файл убирается, чтобы next не ждал его вечно."""
    try:
        with open(url_file) as f:
            url = f.read().strip()
        # Адрес без действия: живой сервер отвечает 404, а погасший не принимает соединение
        urllib.request.urlopen(url + "ping", timeout=5).close()
    except urllib.error.HTTPError as e:
        e.close()
        return False
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(url_file)
        return True
    return False


def send_reply(path, note_id, text, wait=None):
    """Ответ агента на фрагмент #note_id: страница показывает его под фрагментом.

    Ответ на последний полученный фрагмент без ответа ждёт следующих, как next: ответ и ожидание — одна
    команда, и цикл не рвётся оттого, что агент забыл позвать --next."""
    write_reply(path, note_id, text)
    if not os.path.exists(os.path.join(path, "server.url")):
        # Тем же началом, что у next: агент узнаёт конец разбора по одной строке
        print(f"разбор окончен: сервер страницы погас, ответ на #{note_id} записан — его покажет страница "
              f"от нового --serve")
        return
    print(f"ответ на #{note_id} на странице", flush=True)
    waiting = unanswered(path)
    if waiting:
        print(f"ждут ответа: {', '.join(f'#{i}' for i in waiting)} — ответ на последний ждёт следующих фрагментов")
        return
    next_notes(path, wait)


def unanswered(path):
    """Номера фрагментов, которые агент получил и которые ждут его ответа, а он ещё не ответил."""
    delivered = read_delivered(path)
    answered = {r["id"] for r in read_jsonl(path, "replies.jsonl")}
    return [r["id"] for r in read_jsonl(path, "feedback.jsonl")
            if r["id"] <= delivered and wants_reply(r) and r["id"] not in answered]


def open_page(path):
    """Просит запущенный --serve снова открыть окно страницы, а погасший сервер запускает заново; код выхода — как у start.

    Окно нового сервера открывает он сам: второе окно от --open встало бы рядом."""
    url_file = os.path.join(path, "server.url")
    try:
        with open(url_file) as f:
            url = f.read().strip()
        req = urllib.request.Request(url + "open", b"{}", {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            opened = json.load(r)["opened"]
    except OSError:
        # server.url от сервера, которого убили без finally, новый сервер перепишет
        code = start(path, True, 0)
        if code == 0:
            print(f"сервер страницы погас и запущен заново: --next вышел вместе с ним — ждать фрагментов: "
                  f"{TOOL} --next {path}")
        return code
    print(f"страница: {url}" if opened else f"нет ни Chrome, ни xdg-open — откройте адрес вручную: {url}")
    return 0


