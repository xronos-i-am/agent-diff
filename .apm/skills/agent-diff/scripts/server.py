"""Обмен со страницей: сервер принимает выделенные сообщения, next доставляет их агенту,
а ответы агента и правки аннотации сервер отдаёт странице."""

import contextlib
import errno
import http.server
import io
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

import catalog
import discussions
import feedback
import live
from gitcmd import DATA, ENV, NOTHING, OK, USAGE
from output import emit
from page import LAUNCHERS, build_page, open_window, page_data, violations, window_cmd

SERVER_GONE = "сервер страницы погас"

# Состояния ответов --next и --reply: по ним агент решает, что делать дальше
STATE_MESSAGES = "messages"
STATE_EMPTY = "empty"
STATE_DONE = "done"
STATE_SUPERSEDED = "superseded"
STATE_WAITING = "waiting"

# Множитель всех пауз опроса ниже: тесты ставят 0 и не ждут интервалов, у человека переменной нет, и паузы как есть
POLL_SCALE = float(os.environ.get("AGENT_DIFF_POLL_SCALE", "1"))


# Вкладка шлёт alive раз в минуту: молчит три — закрыта, даже если bye не дошёл
TAB_TTL = 180
# next трогает agent.alive всё время, пока ждёт сообщений, сколько бы ни шёл его --wait, а между вызовами
# агент отвечает на прошлую пачку: файл старше пяти минут — агент не слушает, а не занят ответом
LISTEN_TTL = 5 * 60
# Сколько POST message ждёт, пока next напечатает сообщение агенту: агент, который ждёт, получает его сразу,
# а занятый ответом — следующим вызовом, и страница ставит сообщение в очередь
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
EVENTS_POLL = 0.3 * POLL_SCALE
# Сколько ждём сразу после запуска окна браузера: падение из-за прав, отсутствия дисплея или битого профиля
# случается за доли секунды, а живое окно остаётся висеть; при POLL_SCALE=0 ждём немного на быстрый выход
WINDOW_LAUNCH_WAIT = 1.0 if POLL_SCALE else 0.2
# next трогает agent.alive раз в 0,5 с: чаще проверять незачем
LISTEN_POLL = 0.5 * POLL_SCALE
# Сколько раз GET пробует собрать страницу, пока агент дописывает annotations.json: около трёх секунд
GET_RETRIES = 10
# Как часто сервер снимает рабочее дерево, пока страница ждёт событий: снимок стоит сотые доли секунды,
# а правка агента появляется на странице с такой задержкой
REFRESH_EVERY = 1.5
# Снимок большого репозитория стоит секунды CPU: пауза между снимками — не меньше REFRESH_DUTY его длительностей,
# и сервер в простое занимает не больше 1/REFRESH_DUTY процессора
REFRESH_DUTY = 20
# Потолок паузы: один долгий снимок на холодном кэше не прячет правки рабочего дерева на минуты
REFRESH_MAX = 15
# Как часто POST message смотрит, напечатал ли next сообщение
DELIVER_POLL = 0.2 * POLL_SCALE
# Как часто stop смотрит, убрал ли сервер server.url
STOP_POLL = 0.1 * POLL_SCALE
# Как часто serve_forever смотрит, не просят ли его погаснуть: столько ждёт shutdown после --stop
SHUTDOWN_POLL = 0.5 * POLL_SCALE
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
    replies = catalog.read_replies(path)[cursor:]
    if replies:
        events.update(replies=replies, cursor=cursor + len(replies))
    if catalog.data_version(path) != version:
        with contextlib.suppress(ValueError):
            data, _ = page_data(path)
            known = set(keys)
            data["files"] = [{"key": f["key"]} if f["key"] in known else f for f in data["files"]]
            events.update(data=data)
    return events


def wait_agent(path, since, timeout):
    """Ждёт, пока next тронет agent.alive позже since; True — дождался, False — вышел timeout.

    Файл от прошлого разбора в том же каталоге старше since и не считается."""
    deadline = time.time() + timeout
    while True:
        alive = catalog.alive_at(path)
        if alive is not None and alive >= since:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(LISTEN_POLL)


def listening(now, alive_mtime):
    """Агент слушает, пока next трогал agent.alive не раньше LISTEN_TTL назад.

    Сообщение, который ждёт доставки, ещё не значит, что агент не слушает: он отвечает на прошлую пачку,
    а сообщение уйдёт со следующим вызовом."""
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
    """Отдаёт страницу и принимает сообщения с комментарием в feedback.jsonl; гаснет, когда вкладок нет.

    ready_fd — канал готовности от start: в него идёт вывод старта, а когда порт слушается — READY и закрытие."""
    # Любой сайт в браузере может слать запросы на 127.0.0.1: без токена в адресе сервер не отвечает
    token = secrets.token_urlsafe(16)
    lock = threading.Lock()
    tabs = {}
    # Процессы окон, которые открыл сервер: закрыты все — страницу закрыли, а не ушли в другую вкладку
    windows = []
    state = {
        "started": time.time(),
        "opened_at": 0.0,
        "bye_at": 0.0,
        "refreshed": 0.0,
        "refresh_error": None,
        "refresh_cost": 0.0,
    }
    refreshing = threading.Lock()

    def refresh(force=False):
        """Снимает рабочее дерево, если с прошлого раза прошло REFRESH_EVERY: новый снимок — новые данные страницы."""
        if not force and time.time() - state["refreshed"] < POLL_SCALE * min(
            REFRESH_MAX, max(REFRESH_EVERY, REFRESH_DUTY * state["refresh_cost"])
        ):
            return
        if not refreshing.acquire(blocking=force):
            return
        began = time.time()
        try:
            live.refresh(path)
            state["refresh_error"] = None
        except Exception as e:  # noqa: BLE001 — любой сбой обновления агент видит текстом, а сервер живёт дальше
            # Ошибка повторяется на каждом снимке: агенту хватает её первого раза
            if str(e) != state["refresh_error"]:
                state["refresh_error"] = str(e)
                print(f"agent-diff: правки рабочего дерева не показаны: {e}", flush=True)
        finally:
            state["refreshed"] = time.time()
            state["refresh_cost"] = state["refreshed"] - began
            refreshing.release()

    def agent_listening():
        mtime = catalog.alive_at(path)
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

        def reply_error(self, code, error, hint=None):
            self.reply(
                code, json.dumps({"error": error, "hint": hint}, ensure_ascii=False), "application/json; charset=utf-8"
            )

        def do_GET(self):
            if self.path != f"/{token}/":
                return self.reply_error(
                    404, "нет такой страницы", "откройте адрес из вывода --serve или позовите --open"
                )
            # Страница собирается заново на каждый запрос: в ней последний снимок, аннотация и вся переписка
            refresh(force=True)
            last_err = None
            for _ in range(GET_RETRIES):
                try:
                    page_html, _ = build_page(path)
                    return self.reply(200, page_html, "text/html; charset=utf-8")
                except ValueError as e:
                    last_err = str(e)
                time.sleep(EVENTS_POLL)
            self.reply_error(
                503,
                last_err or "не удалось собрать страницу",
                "агент дописывает или исправляет annotations.json — обновите страницу через пару секунд",
            )

        def do_POST(self):
            # application/json с чужого сайта браузер шлёт только после preflight, а на него сервер не отвечает
            action = self.path.removeprefix(f"/{token}/")
            if (
                action not in ("message", "cancel", "edit", "alive", "bye", "events", "open", "stop", "resolve")
                or self.headers.get("Content-Type", "").split(";")[0] != "application/json"
            ):
                return self.reply_error(
                    404, "нет такого адреса", "обновите страницу или откройте её заново через --open"
                )
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            except ValueError as e:
                return self.reply_error(400, f"битый JSON запроса: {e}", "обновите страницу")
            try:
                getattr(self, f"post_{action}")(body)
            except Exception as e:  # noqa: BLE001 — страница получает ответ на запрос при любом сбое
                self.reply_error(500, str(e), "закройте окно и откройте страницу заново через --open")

        def post_alive(self, body):
            with lock:
                tabs[str(body.get("tab"))] = time.time()
            self.reply(
                200,
                json.dumps({"listening": agent_listening(), "delivered": catalog.read_delivered(path)}),
                "application/json",
            )

        def post_events(self, body):
            # Long-poll: запрос висит, пока не появится новое, и страница получает ответ агента сразу
            deadline = time.time() + EVENTS_WAIT
            while True:
                refresh()
                events = pending_events(
                    path, int(body.get("cursor") or 0), str(body.get("version")), body.get("keys") or ()
                )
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
            if not cmd:
                return self.reply(200, json.dumps({"opened": False}), "application/json")
            ok, err = open_page_window(cmd)
            payload = {"opened": ok} if ok else {"opened": False, "error": err, "log": catalog.log_file(path)}
            self.reply(200, json.dumps(payload, ensure_ascii=False), "application/json")

        def post_resolve(self, body):
            try:
                catalog.set_status(path, body.get("id"), body.get("status"))
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            self.reply(200, "{}", "application/json")

        def post_message(self, message):
            record = catalog.add_message(path, message)
            # Ответ ждёт next: страница сразу видит, получил ли агент сообщение
            deadline = time.time() + DELIVER_WAIT
            while catalog.read_delivered(path) < record["id"] and time.time() < deadline:
                time.sleep(DELIVER_POLL)
            self.reply(
                200,
                json.dumps({"id": record["id"], "delivered": catalog.read_delivered(path) >= record["id"]}),
                "application/json",
            )

        def message_number(self, body):
            """Номер сообщения из запроса страницы: положительное целое; иначе ValueError с ответом 400."""
            message_id = body.get("id")
            if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id < 1:
                raise ValueError("нет номера сообщения")
            return message_id

        def post_cancel(self, body):
            # Отмена и правка доходят только до сообщения, которое --next ещё не напечатал
            try:
                catalog.cancel_message(path, self.message_number(body))
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            self.reply(200, "{}", "application/json")

        def post_edit(self, body):
            try:
                catalog.edit_message(path, self.message_number(body), body.get("text"))
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            self.reply(200, "{}", "application/json")

    # Фоновый процесс пишет вывод в файл блоками: без построчного сброса агент не увидит строк, пока сервер жив
    sys.stdout.reconfigure(line_buffering=True)
    # SIGTERM до первого файла каталога: без обработчика finally не убрал бы server.url, и next ждал бы погасший сервер
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # Неверная аннотация страницу не открывает: те же нарушения, что у --render, и сервер не стартует
    found = violations(path)
    if found:
        print("\n".join(found), file=sys.stderr)
        sys.exit(NOTHING)
    try:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            raise OSError(
                errno.EADDRINUSE, f"порт {port} занят; укажите другой --port или запустите без него"
            ) from None
        raise
    url = f"http://127.0.0.1:{srv.server_port}/{token}/"

    def open_page_window(cmd):
        log_path = catalog.log_file(path)
        try:
            # stderr и stdout окна идут в лог сервера: в песочнице терминала нет, а хвост лога попадает в сообщение об ошибке
            with open(log_path, "a") as log:
                log_pos = os.fstat(log.fileno()).st_size
                proc = open_window(cmd, log=log)
        except OSError as e:
            msg = f"не удалось запустить {cmd[0]}: {e}"
            print(f"agent-diff: {msg}", file=sys.stderr, flush=True)
            return False, msg
        try:
            code = proc.wait(timeout=WINDOW_LAUNCH_WAIT)
        except subprocess.TimeoutExpired:
            code = None
        if code not in (None, 0):
            detail = ""
            with contextlib.suppress(OSError), open(log_path, errors="replace") as f:
                f.seek(log_pos)
                detail = f.read().strip()
            msg = f"не удалось открыть окно браузера ({cmd[0]} вышел с кодом {code})"
            print(f"agent-diff: {msg}", file=sys.stderr, flush=True)
            return False, f"{msg}\n{detail}".strip() if detail else msg
        with lock:
            state["opened_at"] = time.time()
            # Команда-открыватель выходит, как только передала адрес браузеру: её выход не значит, что страницу закрыли
            if cmd[0] not in LAUNCHERS:
                windows.append(proc)
        return True, None

    def idle():
        last_check = time.time()
        while True:
            time.sleep(max(0.05, SHUTDOWN_POLL))
            if catalog.stop_requested(path):
                print("сервер остановлен: --stop", flush=True)
                srv.shutdown()
                return
            now = time.time()
            if now - last_check < 5:
                continue
            last_check = now
            with lock:
                tabs_ = dict(tabs)
                # poll заодно забирает код выхода закрытого окна, и зомби Chrome не остаётся
                window_closed = bool(windows) and all(w.poll() is not None for w in windows)
                started = max(state["started"], state["opened_at"])
            if should_stop(now, started, tabs_, state["bye_at"], agent_listening(), idle_minutes * 60, window_closed):
                print("сервер остановлен: страница закрыта", flush=True)
                srv.shutdown()
                return

    with catalog.server_lock(path):
        try:
            catalog.clear_stop(path)
            catalog.write_url(path, url)
            serve_thread = threading.Thread(
                target=srv.serve_forever, kwargs={"poll_interval": SHUTDOWN_POLL}, daemon=True
            )
            serve_thread.start()
            # Вывод старта собирается в буфер: с --ready-fd он уходит каналом готовности start, а человеку —
            # полем display ответа --serve
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown):
                # Без браузера строка «откройте адрес вручную» нужна при старте: она входит в display
                cmd = window_cmd(url) if open_browser else None
                ok, _ = open_page_window(cmd) if cmd else (True, None)
                if not ok:
                    srv.shutdown()
                    serve_thread.join()
                    sys.exit(ENV)
                print(f"страница: {url}")
            display = shown.getvalue().strip()
            if ready_fd is not None:
                with os.fdopen(ready_fd, "w") as ready:
                    print(display, file=ready)
                    ready.write(READY)
            else:
                emit({"url": url, "display": display, "next_cmd": next_cmd(path)})
            threading.Thread(target=idle, daemon=True).start()
            serve_thread.join()
        finally:
            # Без server.url next понимает, что разбор окончен, и выходит
            catalog.clear_stop(path)
            catalog.remove_url(path)


def start(path, open_browser, port, idle_minutes=30):
    """Запускает сервер отдельным процессом и ждёт, пока он не начнёт слушать порт: (0, ответ) или (код ошибки, None).

    Готов сервер, когда прислал READY в канал готовности, а не по строке вывода: упавший сервер закрывает
    канал без READY. Вывод сервера после старта идёт в server.log. Ответ — адрес, display и команда ожидания."""
    r, w = os.pipe()
    cmd = [
        sys.executable,
        "-B",
        TOOL,
        "--serve",
        path,
        "--foreground",
        "--ready-fd",
        str(w),
        "--port",
        str(port),
        "--idle-minutes",
        str(idle_minutes),
    ] + ([] if open_browser else ["--no-open"])
    with catalog.open_log(path) as log:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, pass_fds=(w,), start_new_session=True
        )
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
        display = shown[: -len(READY)].strip()
        url = next(
            (line.split(": ", 1)[1].strip() for line in display.splitlines() if line.startswith("страница: ")), None
        )
        if url is None:
            print(
                f"agent-diff: сервер начал слушать, но не назвал адрес страницы; лог: {catalog.log_file(path)}",
                file=sys.stderr,
            )
            return ENV, None
        return OK, {"url": url, "display": display, "next_cmd": next_cmd(path)}
    if time.time() >= deadline and proc.poll() is None:
        # Срок вышел, а READY нет: сервер завис на старте. Закрытый раньше срока канал — упавший сервер, он выходит сам
        proc.terminate()
        print(f"agent-diff: сервер не начал слушать порт за {START_WAIT} с", file=sys.stderr)
    proc.wait()
    print(shown + catalog.read_log(path), end="", file=sys.stderr)
    print(f"лог: {catalog.log_file(path)}", file=sys.stderr)
    return (proc.returncode if proc.returncode in (NOTHING, USAGE, ENV, DATA) else ENV), None


def stop(path):
    """Просит сервер страницы из path погаснуть и ждёт, пока он не удалит server.url; сервера нет — ValueError.

    Просьба идёт по адресу с токеном, а не сигналом по pid: погасший сервер не отвечает, и чужой процесс
    с тем же pid её не получит. Возвращает ответ команды с display для чата."""
    try:
        url = catalog.read_url(path)
    except FileNotFoundError:
        raise ValueError(SERVER_GONE) from None
    req = urllib.request.Request(url + "stop", b"{}", {"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=5).close()
    except OSError:
        if catalog.server_alive(path) is True:
            catalog.request_stop(path)
        else:
            # server.url от сервера, которого убили без finally: next ждал бы его до таймаута
            catalog.remove_url(path)
            raise ValueError(f"{SERVER_GONE} — server.url от него убран") from None
    deadline = time.time() + STOP_WAIT
    while catalog.has_url(path):
        if time.time() >= deadline:
            raise ValueError(f"сервер страницы не погас за {STOP_WAIT} с")
        time.sleep(STOP_POLL)
    return {"display": "сервер остановлен"}


# Длинное сообщение целиком лежит в feedback.jsonl: в выводе агенту хватает начала
MESSAGE_CODE_LINES = 40
# Ответ в треде напоминает агенту его последний ответ в нём: начала хватает, чтобы узнать разговор
NOTE_REPLY_LINES = 5
# Сколько next ждёт сообщений без --wait, прежде чем выйти пустым: обычный вызов шелла у Codex ограничен
# 5 минутами, а висящую дольше команду харнесс убил бы, не дав ей сказать, что делать дальше.
# Фоновой команде SKILL.md велит --wait 540: каждый её выход будит агента, а фон у Kimi Code по умолчанию
# живёт 10 минут, у Claude Code — 30
NEXT_WAIT = 240


def wait_arg(wait):
    """Ключ --wait для команд, которые next и reply печатают агенту: цикл ждёт так же долго, как начатый."""
    return "" if wait is None else f" --wait {wait:g}"


def last_reply(replies, ids):
    """Последний ответ агента на сообщения ids или None."""
    texts = [r["text"] for r in replies if r["id"] in ids]
    return texts[-1] if texts else None


def wants_reply(r):
    """Сообщение с комментарием ждёт ответа агента, а просьба о повторном анализе — нет."""
    return r.get("kind") != discussions.REANALYZE and r.get("text") is not None


def prepare_cmd(path):
    """Команда --prepare повторного анализа: те же цель и пороги, что у разбора path, и тот же каталог.
    По памяти агент мог бы их спутать, а --prepare без каталога положил бы данные мимо страницы.
    None — разбор не живой: повторного анализа у него нет."""
    cfg = catalog.read_analysis(path).get("live")
    if not cfg:
        return None
    args = [TOOL]
    args += ["-M", str(cfg["renames"]), "--min-lines", str(cfg["min_lines"]), "--prepare", path]
    # Вычитка — те же файлы и маски, что у первого разбора; пути после `--`, чтобы имя файла не стало ключом
    if cfg.get("doc") is not None:
        args += ["--doc", "--", *cfg["doc"]]
    elif cfg.get("review"):
        args.append("--review")
    elif cfg.get("target"):
        # Исходная цель разбора: без неё повторный анализ взял бы рабочее дерево
        args.append(cfg["target"])
    return f"cd {shlex.quote(cfg['root'])} && {shlex.join(args)}"


def find_comment(path, thread):
    """Комментарий или описание группы аннотации по id треда `a:<id>` и `g:<id>`; None — аннотации нет,
    её дописывают или id в ней нет."""
    try:
        ann = catalog.read_annotations(path)
    except ValueError:
        return None
    if thread == "a:summary":
        return {"id": "summary", "text": ann["summary"]} if (ann or {}).get("summary") else None
    if discussions.is_group(thread):
        for g in (ann or {}).get("groups", []):
            if f"g:{discussions.group_id(g)}" == thread and g.get("description"):
                return {"id": g.get("id") or None, "text": g["description"]}
        return None
    for c in (ann or {}).get("comments", []):
        if f"a:{discussions.comment_id(c)}" == thread:
            return c
    return None


def find_question(path, thread):
    """Вопрос агента по id треда `q:<n>` или None: такой записи в questions.jsonl нет."""
    return next((q for q in catalog.read_questions(path) if discussions.question_id(q["id"]) == thread), None)


def quoted(text, source):
    """Строки текста агента для блока: первые NOTE_REPLY_LINES, а об остальном — где их прочесть."""
    lines = text.split("\n")
    out = [f"  🤖 {line}" for line in lines[:NOTE_REPLY_LINES]]
    if len(lines) > NOTE_REPLY_LINES:
        out.append(f"  🤖 … ещё {len(lines) - NOTE_REPLY_LINES} строк — {source}")
    return out


def message_block(path, r, records, wait=None):
    """Блок `◆ agent-diff #N` сообщения r для агента; records — все сообщения каталога, для тредов;
    wait — --wait, с которым ждёт команда ответа."""
    lines = (r.get("code") or "").split("\n")
    # Тред без якоря — без стороны и строк: слова None в заголовке нет
    where = "" if r.get("side") is None else str(r["side"])
    # У сообщения без строк — файл удалён между снимками — только сторона, как where на странице
    if r.get("start") is not None and where:
        where += f":{r['start']}" + (f"–{r.get('end')}" if r.get("end") != r["start"] else "")
    # Правые строки сообщения — на снимке, который показывала страница: после правок он новее
    # разобранного, а левые всегда на базе разбора
    where += f" · снимок {r['snapshot'][:10]}" if r.get("snapshot") and r.get("side") == "new" else ""
    thread = r.get("thread")
    if r.get("kind") == discussions.FEEDBACK:
        # Обращение к владельцу скилла: у сообщения нет ни файла, ни строк — заголовок называет её вид
        out_ = [f"◆ agent-diff #{r['id']} · фидбек"]
    elif r.get("kind") == discussions.REANALYZE:
        # Просьба без строк и комментария: агенту хватает её названия и команды разбора
        out_ = [f"◆ agent-diff #{r['id']} · повторный анализ", "  человек просит разобрать рабочее дерево заново"]
        cmd = prepare_cmd(path)
        if cmd:
            out_.append(f"  разобрать заново: {cmd}")
    elif isinstance(thread, str):
        # Ответ на комментарий или вопрос агента: сам текст — в annotations.json или questions.jsonl по id,
        # а не копией в записи сообщения
        # Вид треда задаёт и метку блока, и поиск текста, и файл источника: остальное ниже общее
        if discussions.is_question(thread):
            kind, owner, finder, missing = "вопрос", "твой", find_question, "записи о вопросе нет"
            source = catalog.questions_file(path)
        elif discussions.is_group(thread):
            kind, owner, finder = "описание группы", "твоё", find_comment
            missing = "описание группы убрано из аннотации или её id сменился"
            source = catalog.annotations_file(path)
        else:
            kind, owner, finder, missing = (
                "комментарий",
                "твой",
                find_comment,
                ("комментарий убран из аннотации или его id сменился"),
            )
            source = catalog.annotations_file(path)
        anchor = " ".join(x for x in (r.get("path"), where) if x)
        out_ = [f"◆ agent-diff #{r['id']} · ответ на {kind} {thread}" + (f" · {anchor}" if anchor else "")]
        found = finder(path, thread)
        if found is None:
            out_.append(f"  тред {thread} не найден в {source}: {missing}")
        else:
            out_.append(f"  {owner} {kind}:")
            has_id = found.get("id") is not None
            out_ += quoted(found["text"], f"в {source}, id {found['id']}" if has_id else f"в {source}")
        ids = {x["id"] for x in records if x.get("thread") == thread}
        answer = last_reply(catalog.read_replies(path), ids - {r["id"]})
        if answer:
            out_.append("  твой последний ответ в треде:")
            out_ += quoted(answer, f"в {catalog.replies_file(path)}")
    elif thread:
        # Код треда агент уже видел в его первом сообщении: вместо кода — его последний ответ в треде
        ids = {x["id"] for x in records if x["id"] == thread or x.get("thread") == thread}
        if discussions.feedback_root(r, records):
            # Тред фидбека без файла и строк: заголовок называет вид, а не место
            out_ = [f"◆ agent-diff #{r['id']} · фидбек · ответ в треде #{thread}"]
        else:
            out_ = [f"◆ agent-diff #{r['id']} · ответ в треде #{thread} · {r.get('path')} {where}"]
        answer = last_reply(catalog.read_replies(path), ids - {r["id"]})
        if answer:
            answer_lines = answer.split("\n")
            out_.append("  твой последний ответ в треде:")
            out_ += [f"  🤖 {line}" for line in answer_lines[:NOTE_REPLY_LINES]]
            if len(answer_lines) > NOTE_REPLY_LINES:
                out_.append(f"  🤖 … ещё {len(answer_lines) - NOTE_REPLY_LINES} строк — в {catalog.replies_file(path)}")
    else:
        out_ = [f"◆ agent-diff #{r['id']} · {r.get('path')} {where}"]
        out_ += [f"  │ {line}" for line in lines[:MESSAGE_CODE_LINES]]
        if len(lines) > MESSAGE_CODE_LINES:
            out_.append(
                f"  │ … ещё {len(lines) - MESSAGE_CODE_LINES} строк — #{r['id']} в {catalog.messages_file(path)}"
            )
    if wants_reply(r):
        out_.append(f"  комментарий: {r.get('text')}")
        # Номер ответа — этого блока, а не треда: ответ встаёт под тем сообщением, на которое отвечает
        out_.append(f"  ответ — текст в stdin: {reply_cmd(path, r['id'], wait)}")
    return "\n".join(out_)


def next_cmd(path, wait=None):
    """Команда ожидания в ответе --next: цикл ждёт так же долго, как начатый."""
    return f"{TOOL} --next {path}{wait_arg(wait)}"


def reply_cmd(path, message_id, wait=None):
    """Команда ответа на сообщение: та же, что стоит строкой «ответ — текст в stdin» блока."""
    return f"{TOOL} --reply {path} {message_id}{wait_arg(wait)}"


def message(path, r, records, wait=None):
    """Сообщение ответа --next: данные строки и команда, которой на него отвечают."""
    item = {
        "id": r["id"],
        "path": r.get("path"),
        "side": r.get("side"),
        "start": r.get("start"),
        "end": r.get("end"),
        "code": r.get("code"),
        "comment": r.get("text"),
    }
    # Вид треда: у ответа в треде фидбека своего kind нет, но агент должен видеть, куда он отвечает
    kind = r.get("kind") or (discussions.FEEDBACK if discussions.feedback_root(r, records) else None)
    if kind is not None:
        item["kind"] = kind
    for key in ("thread", "snapshot"):
        if r.get(key) is not None:
            item[key] = r[key]
    if wants_reply(r):
        item["reply_cmd"] = reply_cmd(path, r["id"], wait)
    return item


def next_messages(path, wait=None):
    """Ждёт сообщения, которые агент ещё не получил, и возвращает ответ команды --next: состояние, сообщения,
    display и команду ожидания. Печатает его вызывающий.

    Пока ждёт, трогает agent.alive: по нему сервер решает, слушает ли агент. Без сообщений выходит через wait
    секунд, без wait — через NEXT_WAIT, а когда сервер погас и удалил server.url, — сразу. Ждёт только последний вызов: прежний выходит,
    и ждущих процессов не становится больше от ответа на старое сообщение или лишнего --next."""
    me = catalog.take_wait(path)
    deadline = time.time() + (NEXT_WAIT if wait is None else wait)
    while True:
        catalog.touch_alive(path)
        # Под замком: прежний вызов, ещё не заметивший нового, не напечатает то же сообщение второй раз
        with catalog.next_lock(path):
            if not catalog.owns_wait(path, me):
                return {
                    "state": STATE_SUPERSEDED,
                    "messages": [],
                    "display": "ожидание перешло к новому вызову --next или --reply: этот вышел, звать заново не нужно",
                    "next_cmd": None,
                }
            seen = catalog.read_delivered(path)
            records = catalog.read_messages(path)
            fresh = [r for r in records if r["id"] > seen]
            if fresh:
                blocks = [message_block(path, r, records, wait) for r in fresh]
                blocks.append(
                    "ждать следующих: ответ на последнее сообщение ждёт сам, а без строки «ответ — текст в stdin» — "
                    f"{next_cmd(path, wait)}"
                )
                catalog.mark_delivered(path, fresh[-1]["id"])
                return {
                    "state": STATE_MESSAGES,
                    "messages": [message(path, r, records, wait) for r in fresh],
                    "display": "\n".join(blocks),
                    "next_cmd": next_cmd(path, wait),
                }
        # Сообщения уже напечатаны: последний комментарий перед закрытием страницы не теряется
        if not catalog.has_url(path):
            return {
                "state": STATE_DONE,
                "messages": [],
                "display": "разбор окончен: страница закрыта",
                "next_cmd": None,
            }
        if time.time() >= deadline:
            if server_gone(path):
                return {
                    "state": STATE_DONE,
                    "messages": [],
                    "display": f"разбор окончен: {SERVER_GONE}",
                    "next_cmd": None,
                }
            return {
                "state": STATE_EMPTY,
                "messages": [],
                "display": f"сообщений нет — ждать дальше: {next_cmd(path, wait)}",
                "next_cmd": next_cmd(path, wait),
            }
        time.sleep(LISTEN_POLL)


def server_gone(path):
    """Сервер из server.url погас: замок и ping говорят, что его нет, и файл убирается, чтобы next не ждал его вечно.

    Живой сервер — замок держится или адрес отвечает ping — файлы каталога не трогает: возвращает False."""
    alive = catalog.server_alive(path)
    if alive is True:
        return False
    if alive is False:
        catalog.remove_url(path)
        return True
    try:
        url = catalog.read_url(path)
        # Адрес без действия: живой сервер отвечает 404, а погасший не принимает соединение
        urllib.request.urlopen(url + "ping", timeout=5).close()
    except urllib.error.HTTPError as e:
        e.close()
        return False
    except OSError:
        catalog.remove_url(path)
        return True
    return False


def send_reply(path, message_id, text, wait=None):
    """Ответ агента на сообщение #message_id: страница показывает его под сообщением; возвращает ответ команды --reply.

    Ответ на последнее полученное сообщение без ответа ждёт следующих, как next: ответ и ожидание — одна
    команда, и цикл не рвётся оттого, что агент забыл позвать --next."""
    messages = catalog.read_messages(path)
    record = catalog.find_message(path, message_id, messages)
    # Черновик фидбека едет в адрес New issue: слишком длинный не откроется формой, и агент узнаёт об этом
    # до записи ответа — сокращает и присылает заново
    if discussions.feedback_root(record, messages):
        problem = feedback.check(text)
        if problem:
            raise ValueError(problem)
    catalog.add_reply(path, message_id, text)
    if not catalog.has_url(path):
        # Тем же началом, что у next: агент узнаёт конец разбора по одной строке
        return {
            "replied": message_id,
            "state": STATE_DONE,
            "messages": [],
            "display": f"разбор окончен: {SERVER_GONE}, ответ на #{message_id} записан — "
            "его покажет страница от нового --serve",
            "next_cmd": None,
        }
    waiting = unanswered(path)
    if waiting:
        return {
            "replied": message_id,
            "state": STATE_WAITING,
            "messages": [],
            "display": f"ответ на #{message_id} на странице\n"
            f"ждут ответа: {', '.join(f'#{i}' for i in waiting)} — ответ на последнее ждёт следующих сообщений",
            "next_cmd": None,
        }
    payload = next_messages(path, wait)
    payload["replied"] = message_id
    payload["display"] = f"ответ на #{message_id} на странице\n" + payload["display"]
    return payload


def unanswered(path):
    """Номера сообщений, которые агент получил и которые ждут его ответа, а он ещё не ответил."""
    delivered = catalog.read_delivered(path)
    answered = {r["id"] for r in catalog.read_replies(path)}
    return [
        r["id"]
        for r in catalog.read_messages(path)
        if r["id"] <= delivered and wants_reply(r) and r["id"] not in answered
    ]


def open_page(path):
    """Просит запущенный --serve снова открыть окно страницы, а погасший сервер запускает заново.

    Возвращает (код выхода, ответ): код — как у start, ответ — данные и display для чата. Окно нового сервера
    открывает он сам: второе окно от --open встало бы рядом."""
    wait_cmd = next_cmd(path)
    try:
        url = catalog.read_url(path)
    except FileNotFoundError:
        url = None
    if url:
        try:
            req = urllib.request.Request(url + "open", b"{}", {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                res = json.load(r)
        except OSError:
            if catalog.server_alive(path) is True:
                print(
                    f"agent-diff: сервер страницы жив, но недоступен на 127.0.0.1 (изолированная сеть песочницы): "
                    f"откройте {url} или запустите --open вне песочницы",
                    file=sys.stderr,
                )
                return ENV, None
        else:
            if res.get("error"):
                print(f"agent-diff: {res['error']}", file=sys.stderr)
                if res.get("log") and os.path.exists(res["log"]):
                    print(f"лог: {res['log']}", file=sys.stderr)
                return ENV, None
            opened = bool(res.get("opened"))
            display = (
                f"страница: {url}" if opened else f"нет ни Chrome, ни xdg-open или open — откройте адрес вручную: {url}"
            )
            return OK, {"url": url, "opened": opened, "display": display, "next_cmd": wait_cmd}
    code, payload = start(path, True, 0)
    if code == OK:
        payload["restarted"] = True
        payload["display"] = (
            payload["display"]
            + f"\n{SERVER_GONE} и запущен заново: --next вышел вместе с ним — ждать сообщений: {wait_cmd}"
        )
        payload["next_cmd"] = wait_cmd
    return code, payload
