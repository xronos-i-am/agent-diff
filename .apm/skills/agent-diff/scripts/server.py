"""Обмен со страницей: HTTP-сервер — единственная точка записи в journal.jsonl, отдаёт страницу и
мгновенно уведомляет long-poll /events; CLI-команды будят сервер при необходимости."""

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

import ask as ask_mod
import catalog
import discussions
import external
import feedback
import live
from gitcmd import DATA, ENV, NOTHING, OK, USAGE
from output import emit
from page import LAUNCHERS, build_page, open_window, page_data, window_cmd

# Тело POST message ограничено до чтения: 25 МБ вложений в base64 — около 33 МБ плюс JSON, 35 МБ — с запасом
MAX_MESSAGE_BODY = (catalog.MAX_IMAGES_BYTES * 4) // 3 + 2 * 1024 * 1024

SERVER_GONE = "сервер страницы погас"

# Состояния ответов --next и --reply: по ним агент решает, что делать дальше
STATE_MESSAGES = "messages"
STATE_EMPTY = "empty"
STATE_DONE = "done"
STATE_SUPERSEDED = "superseded"
STATE_WAITING = "waiting"

# Множитель всех пауз опроса ниже: тесты ставят 0 и не ждут интервалов, у человека переменной нет, и паузы как есть
POLL_SCALE = float(os.environ.get("AGENT_DIFF_POLL_SCALE", "1"))

# Обновление threads.json: два запроса кнопки не должны писать файл одновременно
_threads_lock = threading.Lock()


# Вкладка шлёт alive раз в минуту: молчит три — закрыта, даже если bye не дошёл
TAB_TTL = 180
# next трогает agent.alive всё время, пока ждёт сообщений, сколько бы ни шёл его --wait, а между вызовами
# агент отвечает на прошлую пачку: файл старше пяти минут — агент не слушает, а не занят ответом
LISTEN_TTL = 5 * 60
# Сколько POST message ждёт, пока next напечатает сообщение агенту: агент, который ждёт, получает его сразу,
# а занятый ответом — следующим вызовом, и страница ставит сообщение в очередь
DELIVER_WAIT = 10 if POLL_SCALE else 0.3
# Без вкладок и без агента сервер ждёт меньше: комментарии со страницы всё равно некому получить
NO_AGENT_IDLE = 5 * 60
# Окно, которое открыл сервер, закрыто: заново его открывает --open, а не ссылка из чата, так что ждать
# полчаса незачем; минуты хватает на перезагрузку и на --open вслед за случайным закрытием
WINDOW_IDLE = 60
# Сколько POST events ждёт изменений, прежде чем ответить пусто:
# висящий запрос держит поток сервера, а страница переподключается сразу, так что ждать дольше незачем
EVENTS_WAIT = 25
# Как часто POST events просыпается для проверки живых правок рабочего дерева (записи через сервер будят сразу)
EVENTS_POLL = 0.3 * POLL_SCALE
# Сколько ждём сразу после запуска окна браузера: падение из-за прав, отсутствия дисплея или битого профиля
# случается за доли секунды, а живое окно остаётся висеть; при POLL_SCALE=0 ждём немного на быстрый выход
WINDOW_LAUNCH_WAIT = 1.0 if POLL_SCALE else 0.2
# next трогает agent.alive раз в 0,5 с: чаще проверять незачем
LISTEN_POLL = 0.5 * POLL_SCALE
# Как часто сервер снимает рабочее дерево, пока страница ждёт событий: снимок стоит сотые доли секунды,
# а правка агента появляется на странице с такой задержкой
REFRESH_EVERY = 1.5
# Снимок большого репозитория стоит секунды CPU: пауза между снимками — не меньше REFRESH_DUTY его длительностей,
# и сервер в простое занимает не больше 1/REFRESH_DUTY процессора
REFRESH_DUTY = 20
# Потолок паузы: один долгий снимок на холодном кэше не прячет правки рабочего дерева на минуты
REFRESH_MAX = 15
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


def refresh_external_threads(path):
    """Перечитывает открытые треды PR/MR, сливает их с threads.json и возвращает счётчики и предупреждение."""
    m = catalog.read_analysis(path)
    review = m.get("review")
    if not review:
        raise ValueError("разбор не по PR/MR — обновлять нечего")
    root = m.get("root") or ((m.get("live") or {}).get("root"))
    if not root:
        raise ValueError("в карте нет корня репозитория — запустите --prepare заново")
    with _threads_lock:
        fetched, warning = external.fetch_threads(root, review, m.get("files"))
        if fetched is None:
            return {"added": 0, "updated": 0, "resolved": 0, "total": 0, "warning": warning}
        old = catalog.read_threads(path)
        old_ids = {t.get("external_id") for t in old}
        fresh_ids = {t.get("external_id") for t in fetched}
        merged = external.merge_threads(old, fetched)
        catalog.write_threads(path, merged)
        added = [t for t in fetched if t.get("external_id") not in old_ids]
        resolved = [t for t in old if t.get("external_id") not in fresh_ids and not t.get("resolved_externally")]
        return {
            "added": len(added),
            "updated": len(fetched) - len(added),
            "resolved": len(resolved),
            "total": len(merged),
            "warning": warning,
        }


def pending_events(path, version, keys=(), journal=None):
    """Новые данные страницы, если её версия ушла от version; файл с ключом из keys идёт одним ключом."""
    if catalog.data_version(path) == version:
        return {}
    with contextlib.suppress(ValueError):
        data = page_data(path, journal=journal)
        known = set(keys)
        data["files"] = [{"key": f["key"]} if f["key"] in known else f for f in data["files"]]
        return {"data": data}
    return {}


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

    Сообщение, которое ждёт доставки, ещё не значит, что агент не слушает: он отвечает на прошлую пачку,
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
    """Отдаёт страницу и принимает все записи в journal.jsonl; гаснет, когда вкладок нет.

    ready_fd — канал готовности от start: в него идёт вывод старта, а когда порт слушается — READY и закрытие."""
    # Любой сайт в браузере может слать запросы на 127.0.0.1: без токена в адресе сервер не отвечает
    token = secrets.token_urlsafe(16)
    lock = threading.Lock()
    cond = threading.Condition()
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
    journal = catalog.Journal(path)

    def notify():
        with cond:
            cond.notify_all()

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
            changed = live.refresh(path)
            state["refresh_error"] = None
            if changed:
                notify()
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
            self.reply_bytes(code, body.encode(), ctype)

        def reply_bytes(self, code, data, ctype, cache="no-store"):
            # Закрытая или обновлённая вкладка рвёт соединение, чаще всего висящий long-poll: трассировка в выводе сервера
            # читалась бы как его падение, а отвечать уже некому
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)

        def reply_json(self, code, payload):
            self.reply(code, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

        def reply_error(self, code, error, hint=None, **extra):
            self.reply_json(code, {"error": error, "hint": hint, **extra})

        def do_GET(self):
            # Вложение отдаётся относительным путём images/<имя> со страницы: имя проверяет каталог
            images_prefix = f"/{token}/images/"
            if self.path.startswith(images_prefix):
                name = self.path[len(images_prefix) :]
                try:
                    data, ctype = catalog.read_image(path, name)
                except (ValueError, OSError):
                    return self.reply_error(404, "нет такого изображения")
                return self.reply_bytes(200, data, ctype, "private, max-age=31536000, immutable")
            if self.path != f"/{token}/":
                return self.reply_error(
                    404, "нет такой страницы", "откройте адрес из вывода --serve или позовите --open"
                )
            # Страница собирается заново на каждый запрос: в ней последний снимок, аннотация и вся переписка
            refresh(force=True)
            try:
                page_html = build_page(path, journal=journal)
                return self.reply(200, page_html, "text/html; charset=utf-8")
            except ValueError as e:
                self.reply_error(503, str(e), "запустите --prepare заново и обновите страницу")

        def do_POST(self):
            # application/json с чужого сайта браузер шлёт только после preflight, а на него сервер не отвечает
            action = self.path.removeprefix(f"/{token}/")
            allowed = (
                "message",
                "cancel",
                "edit",
                "alive",
                "bye",
                "events",
                "open",
                "stop",
                "resolve",
                "annotate",
                "delete",
                "ask",
                "withdraw",
                "reply",
                "deliver",
                "refresh-threads",
            )
            if action not in allowed or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply_error(
                    404, "нет такого адреса", "обновите страницу или откройте её заново через --open"
                )
            try:
                length = int(self.headers.get("Content-Length", 0))
            except ValueError:
                return self.reply_error(400, "битый Content-Length", "обновите страницу")
            # Огромное тело не читаем: 413 приходит до того, как сервер выделит под него память
            if action == "message" and length > MAX_MESSAGE_BODY:
                return self.reply_error(413, "слишком большое сообщение", "не больше 25 МБ вложений на сообщение")
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError as e:
                return self.reply_error(400, f"битый JSON запроса: {e}", "обновите страницу")
            try:
                getattr(self, f"post_{action.replace('-', '_')}")(body)
            except Exception as e:  # noqa: BLE001 — страница получает ответ на запрос при любом сбое
                self.reply_error(500, str(e), "закройте окно и откройте страницу заново через --open")

        def post_alive(self, body):
            with lock:
                tabs[str(body.get("tab"))] = time.time()
            self.reply_json(200, {"listening": agent_listening(), "delivered": journal.delivered})

        def post_events(self, body):
            # Long-poll: запись через сервер будит через Condition мгновенно; периодически проверяет живое дерево
            version = str(body.get("version"))
            keys = body.get("keys") or ()
            deadline = time.time() + EVENTS_WAIT
            while True:
                refresh()
                events = pending_events(path, version, keys, journal=journal)
                if events or time.time() >= deadline:
                    break
                wait_for = min(max(0.05, EVENTS_POLL), max(0.0, deadline - time.time()))
                with cond:
                    if catalog.data_version(path) == version:
                        cond.wait(timeout=wait_for)
            self.reply_json(200, events)

        def post_bye(self, body):
            with lock:
                tabs.pop(str(body.get("tab")), None)
                state["bye_at"] = time.time()
            self.reply_json(200, {})

        def post_stop(self, body):
            print("сервер остановлен: --stop", flush=True)
            self.reply_json(200, {})
            # shutdown ждёт выхода serve_forever: из потока обработчика — только отдельным потоком
            threading.Thread(target=srv.shutdown).start()

        def post_open(self, body):
            cmd = window_cmd(url)
            if not cmd:
                return self.reply_json(200, {"opened": False})
            ok, err = open_page_window(cmd)
            payload = {"opened": ok} if ok else {"opened": False, "error": err, "log": catalog.log_file(path)}
            self.reply_json(200, payload)

        def message_number(self, body, key="id"):
            """Положительное целое из запроса; иначе ValueError с ответом 400."""
            message_id = body.get(key)
            if not isinstance(message_id, int) or isinstance(message_id, bool) or message_id < 1:
                raise ValueError("нет номера сообщения")
            return message_id

        def thread_key(self, body):
            """id треда: целый номер корневого сообщения или внешний id импортированного треда."""
            key = body.get("id")
            if isinstance(key, int) and not isinstance(key, bool) and key >= 1:
                return key
            if isinstance(key, str) and key.startswith(("gh:", "gl:")) and len(key) > 3:
                return key
            raise ValueError("нет id треда")

        def post_resolve(self, body):
            try:
                catalog.set_status(path, self.thread_key(body), body.get("status"))
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            notify()
            self.reply_json(200, {})

        def post_refresh_threads(self, body):
            try:
                res = refresh_external_threads(path)
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            notify()
            self.reply_json(200, res)

        def post_message(self, message):
            try:
                record = journal.add_human_message(message)
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            notify()
            # Ответ ждёт next: страница сразу видит, получил ли агент сообщение
            deadline = time.time() + DELIVER_WAIT
            with cond:
                while journal.delivered < record["id"]:
                    left = deadline - time.time()
                    if left <= 0:
                        break
                    cond.wait(timeout=left)
            self.reply_json(200, {"id": record["id"], "delivered": journal.delivered >= record["id"]})

        def post_cancel(self, body):
            try:
                journal.cancel_human_message(self.message_number(body))
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            notify()
            self.reply_json(200, {})

        def post_edit(self, body):
            try:
                journal.edit_human_message(self.message_number(body), body.get("text"))
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу")
            notify()
            self.reply_json(200, {})

        def post_deliver(self, body):
            try:
                journal.mark_delivered(self.message_number(body))
            except ValueError as e:
                return self.reply_error(400, str(e))
            notify()
            self.reply_json(200, {"delivered": journal.delivered})

        def post_annotate(self, body):
            try:
                m = catalog.read_analysis(path)
                res = journal.apply_annotate(body.get("ops"), m["files"], m.get("head"))
            except catalog.AnnotateError as e:
                return self.reply_error(400, str(e), violations=e.violations)
            except ValueError as e:
                return self.reply_error(400, str(e))
            notify()
            self.reply_json(200, res)

        def post_delete(self, body):
            try:
                mid = self.message_number(body)
                journal.delete_message(mid)
            except ValueError as e:
                return self.reply_error(400, str(e))
            notify()
            self.reply_json(200, {"deleted": mid})

        def post_ask(self, body):
            try:
                m = catalog.read_analysis(path)
                file = body.get("path")
                place = None if file is None else ask_mod.anchor(path, m, file, body.get("side"), body.get("line"))
                record = journal.add_question(body.get("text"), place)
            except ValueError as e:
                return self.reply_error(400, str(e))
            notify()
            self.reply_json(200, {"id": record["id"], "text": record["text"]})

        def post_withdraw(self, body):
            try:
                mid = self.message_number(body)
                journal.withdraw_question(mid)
            except ValueError as e:
                return self.reply_error(400, str(e))
            notify()
            self.reply_json(200, {"question": mid})

        def post_reply(self, body):
            try:
                target_id = self.message_number(body)
                text = body.get("text")

                def check_feedback(target, messages):
                    if discussions.feedback_root(target, messages):
                        problem = feedback.check(text or "")
                        if problem:
                            raise ValueError(problem)

                record = journal.add_reply(target_id, text, before_write=check_feedback)
            except ValueError as e:
                return self.reply_error(400, str(e))
            notify()
            self.reply_json(200, {"id": record["id"], "replied": target_id})

    # Фоновый процесс пишет вывод в файл блоками: без построчного сброса агент не увидит строк, пока сервер жив
    sys.stdout.reconfigure(line_buffering=True)
    # SIGTERM до первого файла каталога: без обработчика finally не убрал бы server.url, и next ждал бы погасший сервер
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # Проверяем, что каталог разбора существует и актуальной версии до старта сервера
    m = catalog.read_analysis(path)
    if any("key" not in f for f in m.get("files", ())):
        raise ValueError("каталог разметки старой версии — запустите --prepare заново")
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

    Если сервер уже работает (например, его разбудил --annotate с --no-open), --serve переиспользует его
    и при open_browser=True открывает окно."""
    if catalog.server_alive(path) is True and catalog.has_url(path):
        if open_browser:
            return open_page(path)
        url = catalog.read_url(path)
        return OK, {"url": url, "display": f"страница: {url}", "next_cmd": next_cmd(path)}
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


def _http_post(url, action, body):
    """Отправляет JSON POST на сервер и возвращает декодированный ответ; на 4xx бросает AnnotateError или ValueError."""
    raw = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url + action, raw, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode(errors="replace"))
        except ValueError:
            raise ValueError(f"сервер ответил {e.code}") from None
        if isinstance(err, dict) and err.get("violations"):
            raise catalog.AnnotateError(err["violations"]) from None
        raise ValueError(err.get("error") if isinstance(err, dict) else str(e)) from None


def post_server(path, action, body, wake=True):
    """Отправляет POST на сервер каталога path; если сервер спит и wake=True — будит его в фоне с --no-open."""
    url = None
    with contextlib.suppress(FileNotFoundError):
        url = catalog.read_url(path)
    if url:
        try:
            return _http_post(url, action, body)
        except OSError:
            if catalog.server_alive(path) is True:
                raise OSError(
                    f"сервер страницы жив, но недоступен на 127.0.0.1 (изолированная сеть песочницы): {url}"
                ) from None
            catalog.remove_url(path)
    if not wake:
        raise FileNotFoundError(SERVER_GONE)
    code, payload = start(path, open_browser=False, port=0)
    if code != OK or not payload:
        raise ValueError(f"не удалось запустить сервер для {path} (код {code})")
    return _http_post(payload["url"], action, body)


def parse_annotate_stdin(raw):
    """Разбирает stdin команды --annotate: JSON-массив операций или JSONL (по операции на строку)."""
    text = raw.strip()
    if not text:
        raise catalog.AnnotateError(["stdin: нет операций"])
    if text.startswith("["):
        try:
            ops = json.loads(text)
        except json.JSONDecodeError as e:
            raise catalog.AnnotateError([f"stdin: невалидный JSON (строка {e.lineno}, столбец {e.colno})"]) from None
        if not isinstance(ops, list):
            raise catalog.AnnotateError(["stdin: ожидался JSON-массив или JSONL"])
        return ops
    ops = []
    lines = [line for line in text.splitlines() if line.strip()]
    for idx, line in enumerate(lines, 1):
        try:
            ops.append(json.loads(line))
        except json.JSONDecodeError as e:
            # Одиночный многострочный JSON-объект на stdin тоже принимаем
            if len(lines) > 1 and text.startswith("{"):
                with contextlib.suppress(json.JSONDecodeError):
                    obj = json.loads(text)
                    if isinstance(obj, dict):
                        return [obj]
            raise catalog.AnnotateError([f"stdin строка {idx}: невалидный JSON (столбец {e.colno})"]) from None
    return ops


def annotate(path, ops):
    """Отправляет пачку операций --annotate серверу (будит его, если спит) и возвращает ответ с выданными #N."""
    res = post_server(path, "annotate", {"ops": ops}, wake=True)
    ids = res.get("ids") or []
    shown = ", ".join(f"#{i}" for i in ids)
    display = f"аннотация записана: {shown}" if shown else "аннотация записана"
    return {**res, "display": display}


def delete_message(path, message_id):
    """Удаляет сообщение агента #message_id вместе с тредом через сервер."""
    post_server(path, "delete", {"id": message_id}, wake=True)
    return {"deleted": message_id, "display": f"сообщение #{message_id} удалено"}


def ask_question(path, text, file=None, side=None, line=None):
    """Записывает вопрос агента через сервер и возвращает ответ команды --ask."""
    res = post_server(path, "ask", {"text": text, "path": file, "side": side, "line": line}, wake=True)
    qid = res["id"]
    return {
        "id": qid,
        "text": res["text"],
        "display": f"вопрос #{qid} записан — он на странице, ответ придёт в --next",
    }


def withdraw_question(path, question_id):
    """Снимает вопрос агента #question_id (статус resolved) через сервер."""
    post_server(path, "withdraw", {"id": question_id}, wake=True)
    return {"question": question_id, "display": f"вопрос #{question_id} снят"}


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


# Длинное сообщение целиком лежит в journal.jsonl: в выводе агенту хватает начала
MESSAGE_CODE_LINES = 40
# Ответ в треде напоминает агенту его последний ответ в нём: начала хватает, чтобы узнать разговор
REPLY_LINES = 5
# Сколько next ждёт сообщений без --wait, прежде чем выйти пустым: обычный вызов шелла у Codex ограничен
# 5 минутами, а висящую дольше команду харнесс убил бы, не дав ей сказать, что делать дальше.
# Фоновой команде SKILL.md велит --wait 540: каждый её выход будит агента, а фон у Kimi Code по умолчанию
# живёт 10 минут, у Claude Code — 30
NEXT_WAIT = 240


def wait_arg(wait):
    """Ключ --wait для команд, которые next и reply печатают агенту: цикл ждёт так же долго, как начатый."""
    return "" if wait is None else f" --wait {wait:g}"


def last_agent_reply(journal, root_id, before_id):
    """Последний ответ агента в треде root_id до сообщения before_id или None."""
    texts = [
        m["text"]
        for m in journal.active_messages()
        if m.get("author") == "agent"
        and m.get("origin") == "agent_reply"
        and m.get("thread") == root_id
        and m["id"] < before_id
    ]
    return texts[-1] if texts else None


def wants_reply(r):
    """Сообщение с комментарием или картинками ждёт ответа агента, а просьба о повторном анализе — нет."""
    return r.get("kind") != discussions.REANALYZE and (r.get("text") is not None or bool(r.get("images")))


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


def quoted(text, source):
    """Строки текста агента для блока: первые REPLY_LINES, а об остальном — где их прочесть."""
    lines = text.split("\n")
    out = [f"  🤖 {line}" for line in lines[:REPLY_LINES]]
    if len(lines) > REPLY_LINES:
        out.append(f"  🤖 … ещё {len(lines) - REPLY_LINES} строк — {source}")
    return out


_AGENT_ORIGIN_LABELS = {
    "agent_question": ("вопрос", "твой"),
    "annotation_group": ("описание группы", "твоё"),
    "annotation_summary": ("summary", "твоё"),
    "annotation": ("комментарий", "твой"),
}


def external_thread_of(path, r, journal):
    """Внешний тред импортированного обсуждения, к которому относится сообщение r: (id, запись) или None."""
    root_id = discussions.of_message(r)
    root = journal.messages.get(root_id) or r
    ext_id = root.get("external_id") or r.get("external_id")
    if not ext_id:
        return None
    thread = next((t for t in catalog.read_threads(path) if t.get("external_id") == ext_id), None)
    return ext_id, thread


def publish_cmd(path, external_id):
    """Команда публикации ответа в существующий тред PR/MR: текст агент подаёт в stdin."""
    return f"{TOOL} --publish {shlex.quote(path)} --external-id {shlex.quote(external_id)}"


def external_lines(path, ext_id, thread):
    """Строки блока агента о внешнем треде: источник, ссылка, первые сообщения и команда ответа."""
    source = "GitHub" if ext_id.startswith("gh:") else "GitLab"
    lines = [f"  внешний тред {source}: {thread.get('url')}" if thread and thread.get("url") else ""]
    for msg in ((thread or {}).get("messages") or [])[:3]:
        body = (msg.get("body") or "").split("\n")[0][:300]
        lines.append(f"  {msg.get('author') or '?'}: {body}")
    lines.append(f"  ответ в PR/MR: {publish_cmd(path, ext_id)}")
    return [line for line in lines if line]


def message_block(path, r, journal, wait=None):
    """Блок `◆ agent-diff #N` сообщения r для агента; journal — состояние журнала, для тредов;
    wait — --wait, с которым ждёт команда ответа."""
    # Выделенный фрагмент точнее строк: он и печатается, когда он есть
    if r.get("fragment") is not None:
        lines = r["fragment"].split("\n")
    elif r.get("code") is not None:
        lines = (r["code"] or "").split("\n")
    else:
        lines = None
    # Тред без якоря — без стороны и строк: слова None в заголовке нет
    where = "" if r.get("side") is None else str(r["side"])
    # У сообщения без строк — файл удалён между снимками — только сторона, как where на странице
    if r.get("start") is not None and where:
        where += f":{r['start']}" + (f"–{r.get('end')}" if r.get("end") != r["start"] else "")
    # Правые строки сообщения — на снимке, который показывала страница: после правок он новее
    # разобранного, а левые всегда на базе разбора
    where += f" · снимок {r['snapshot'][:10]}" if r.get("snapshot") and r.get("side") == "new" else ""
    thread = r.get("thread")
    source = catalog.journal_file(path)

    if r.get("kind") == discussions.FEEDBACK:
        # Обращение к владельцу скилла: у сообщения нет ни файла, ни строк — заголовок называет её вид.
        # direct — человек выбрал отправку сразу в issue, черновик на просмотр не нужен; в ответе треда
        # флаг смысла не имеет — там уже есть черновик, о котором идёт речь
        direct = r.get("direct") and thread is None
        out_ = [f"◆ agent-diff #{r['id']} · фидбек" + (" · сразу в issue" if direct else "")]
    elif r.get("kind") == discussions.REANALYZE:
        # Просьба без строк и комментария: агенту хватает её названия и команды разбора
        out_ = [f"◆ agent-diff #{r['id']} · повторный анализ", "  человек просит разобрать рабочее дерево заново"]
        cmd = prepare_cmd(path)
        if cmd:
            out_.append(f"  разобрать заново: {cmd}")
    elif thread is not None:
        root = journal.messages.get(thread)
        if root is not None and root.get("author") == "agent":
            kind, owner = _AGENT_ORIGIN_LABELS.get(root.get("origin"), ("сообщение", "твоё"))
            anchor = " ".join(x for x in (r.get("path"), where) if x)
            out_ = [f"◆ agent-diff #{r['id']} · ответ на {kind} #{thread}" + (f" · {anchor}" if anchor else "")]
            out_.append(f"  {owner} {kind}:")
            out_ += quoted(root.get("text", ""), f"#{thread} в {source}")
        elif discussions.feedback_root(r, journal.messages):
            out_ = [f"◆ agent-diff #{r['id']} · фидбек · ответ в треде #{thread}"]
        else:
            anchor = " ".join(x for x in (r.get("path"), where) if x)
            out_ = [f"◆ agent-diff #{r['id']} · ответ в треде #{thread}" + (f" · {anchor}" if anchor else "")]
        answer = last_agent_reply(journal, thread, r["id"])
        if answer:
            out_.append("  твой последний ответ в треде:")
            out_ += quoted(answer, f"в {source}")
    else:
        anchor = " ".join(x for x in (r.get("path"), where) if x)
        out_ = [f"◆ agent-diff #{r['id']}" + (f" · {anchor}" if anchor else "")]
        if lines is not None:
            out_ += [f"  │ {line}" for line in lines[:MESSAGE_CODE_LINES]]
            if len(lines) > MESSAGE_CODE_LINES:
                out_.append(f"  │ … ещё {len(lines) - MESSAGE_CODE_LINES} строк — #{r['id']} в {source}")
    ext = external_thread_of(path, r, journal)
    if ext is not None:
        out_ += external_lines(path, *ext)
    if wants_reply(r):
        if r.get("text"):
            out_.append(f"  комментарий: {r['text']}")
        images = r.get("images") or []
        if images:
            out_.append("  изображения:")
            out_ += [f"  {catalog.stored_image_file(path, img['file'])}" for img in images]
        # Номер ответа — этого блока, а не треда: ответ закрывает в unanswered только это сообщение
        out_.append(f"  ответ — текст в stdin: {reply_cmd(path, r['id'], wait)}")
    return "\n".join(out_)


def next_cmd(path, wait=None):
    """Команда ожидания в ответе --next: цикл ждёт так же долго, как начатый."""
    return f"{TOOL} --next {path}{wait_arg(wait)}"


def reply_cmd(path, message_id, wait=None):
    """Команда ответа на сообщение: та же, что стоит строкой «ответ — текст в stdin» блока."""
    return f"{TOOL} --reply {path} {message_id}{wait_arg(wait)}"


def message(path, r, journal, wait=None):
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
    kind = r.get("kind") or (discussions.FEEDBACK if discussions.feedback_root(r, journal.messages) else None)
    if kind is not None:
        item["kind"] = kind
    if kind == discussions.FEEDBACK and r.get("direct"):
        item["direct"] = True
    for key in ("start_col", "end_col", "fragment", "thread", "snapshot"):
        if r.get(key) is not None:
            item[key] = r[key]
    images = r.get("images") or []
    if images:
        item["images"] = [catalog.stored_image_file(path, img["file"]) for img in images]
    ext = external_thread_of(path, r, journal)
    if ext is not None:
        ext_id, thread = ext
        item["external_id"] = ext_id
        item["source"] = "github" if ext_id.startswith("gh:") else "gitlab"
        if thread and thread.get("url"):
            item["external_url"] = thread["url"]
        item["publish_cmd"] = publish_cmd(path, ext_id)
    if wants_reply(r):
        item["reply_cmd"] = reply_cmd(path, r["id"], wait)
    return item


def _mark_delivered(path, last_id):
    """Фиксирует delivered через HTTP-сервер (единая точка записи journal.jsonl)."""
    with contextlib.suppress(FileNotFoundError, OSError):
        post_server(path, "deliver", {"id": last_id}, wake=False)


def next_messages(path, wait=None):
    """Ждёт сообщения человека, которые агент ещё не получил (id > delivered), и возвращает ответ --next."""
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
            journal = catalog.load_journal(path)
            seen = journal.delivered
            fresh = [r for r in journal.human_messages() if r["id"] > seen]
            if fresh:
                blocks = [message_block(path, r, journal, wait) for r in fresh]
                blocks.append(
                    "ждать следующих: ответ на последнее сообщение ждёт сам, а без строки «ответ — текст в stdin» — "
                    f"{next_cmd(path, wait)}"
                )
                _mark_delivered(path, fresh[-1]["id"])
                return {
                    "state": STATE_MESSAGES,
                    "messages": [message(path, r, journal, wait) for r in fresh],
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


def publish(path, text, thread=None, external_id=None, file=None, side=None, line=None):
    """Публикует текст в PR/MR и обновляет импортированные треды.

    Ответ в тред ищется по внешнему id корня локальной переписки (--thread N) или приходит готовым
    (--external-id ID); без них текст становится новым inline-комментарием к файлу и строке."""
    m = catalog.read_analysis(path)
    review = m.get("review")
    if not review:
        raise ValueError("разбор не по PR/MR — публиковать некуда")
    if thread is not None:
        journal = catalog.load_journal(path)
        msg = journal.messages.get(thread)
        if msg is None or journal.is_deleted(thread):
            raise ValueError(f"нет сообщения #{thread} или оно удалено")
        root = journal.messages.get(msg["thread"]) if msg.get("thread") is not None else msg
        external_id = (root or msg).get("external_id") or msg.get("external_id")
        if not external_id:
            file, side, line = msg.get("path"), msg.get("side"), msg.get("start")
    root_dir = m.get("root") or ((m.get("live") or {}).get("root"))
    if not root_dir:
        raise ValueError("в карте нет корня репозитория — запустите --prepare заново")
    res, warning = external.publish_comment(
        root_dir,
        review,
        text,
        path=file,
        side=side,
        line=line,
        external_id=external_id,
        head=m.get("head"),
    )
    if res is None:
        raise ValueError(warning or "комментарий не опубликован")
    # Открытая страница получает новый тред сразу; без сервера файл обновляется здесь же
    try:
        post_server(path, "refresh-threads", {}, wake=False)
    except (OSError, ValueError):
        with contextlib.suppress(Exception):
            refresh_external_threads(path)
    return res


def send_reply(path, message_id, text, wait=None):
    """Ответ агента на любое неудалённое сообщение #message_id через сервер; возвращает ответ команды --reply."""
    res = post_server(path, "reply", {"id": message_id, "text": text}, wake=True)
    reply_id = res["id"]
    waiting = unanswered(path)
    if waiting:
        return {
            "id": reply_id,
            "replied": message_id,
            "state": STATE_WAITING,
            "messages": [],
            "display": f"ответ #{reply_id} на #{message_id} на странице\n"
            f"ждут ответа: {', '.join(f'#{i}' for i in waiting)} — ответ на последнее ждёт следующих сообщений",
            "next_cmd": None,
        }
    payload = next_messages(path, wait)
    payload["id"] = reply_id
    payload["replied"] = message_id
    payload["display"] = f"ответ #{reply_id} на #{message_id} на странице\n" + payload["display"]
    return payload


def unanswered(path):
    """Номера сообщений человека, которые агент получил и которые ждут его ответа, а он ещё не ответил.

    Ответ агента с reply_to=N закрывает в unanswered только конкретное #N."""
    journal = catalog.load_journal(path)
    delivered = journal.delivered
    answered = {
        m.get("reply_to")
        for m in journal.active_messages()
        if m.get("author") == "agent" and m.get("origin") == "agent_reply"
    }
    return [
        m["id"] for m in journal.human_messages() if m["id"] <= delivered and wants_reply(m) and m["id"] not in answered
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
