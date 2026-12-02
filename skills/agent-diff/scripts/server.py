"""HTTP-адаптер сервера страницы и жизненный цикл процесса: сокет, окна браузера, простой и остановка.

Операции разбора живут в session.py, текстовый протокол агента — в agent.py, а клиент CLI — в client.py:
здесь только маршрутизация запросов, коды HTTP и процессы ОС."""

import contextlib
import errno
import http.server
import io
import json
import os
import secrets
import signal
import subprocess
import sys
import threading
import time

import annotate
import catalog
from agent import next_cmd
from client import READY
from gitcmd import DATA, ENV
from output import emit
from page import LAUNCHERS, build_page, open_window, window_cmd
from session import ACTIONS, ReviewSession, Timings

# Тело POST message ограничено до чтения: 25 МБ вложений в base64 — около 33 МБ плюс JSON, 35 МБ — с запасом
MAX_MESSAGE_BODY = (catalog.MAX_IMAGES_BYTES * 4) // 3 + 2 * 1024 * 1024

# Порт и простой больше не настраиваются из CLI: свободный порт выбирает ОС, без открытой страницы сервер живёт 30 минут
PORT = 0
IDLE_MINUTES = 30

# Действия страницы, чьи ошибки 400 подсказывают обновить страницу; у команд CLI подсказки нет
PAGE_ACTIONS = frozenset({"message", "edit", "cancel", "resolve", "refresh-threads"})


def serve(path, open_browser, ready_fd=None):
    """Отдаёт страницу и принимает все записи в journal.jsonl; гаснет, когда вкладок нет.

    ready_fd — канал готовности от client.start: в него идёт вывод старта, а когда порт слушается — READY и закрытие."""
    # Любой сайт в браузере может слать запросы на 127.0.0.1: без токена в адресе сервер не отвечает
    token = secrets.token_urlsafe(16)
    timings = Timings()
    port = PORT
    idle_minutes = IDLE_MINUTES
    # Процессы окон, которые открыл сервер: закрыты все — страницу закрыли, а не ушли в другую вкладку
    windows = []
    windows_lock = threading.Lock()

    def shutdown(reason):
        print(reason, flush=True)
        session.mark_stopped()
        # shutdown ждёт выхода serve_forever: из потока обработчика — только отдельным потоком
        threading.Thread(target=srv.shutdown).start()

    def open_page_window(cmd):
        try:
            # stderr и stdout окна идут в лог сервера: в песочнице терминала нет, а хвост лога попадает в сообщение об ошибке
            log, log_pos = catalog.append_log(path)
            with log:
                proc = open_window(cmd, log=log)
        except OSError as e:
            msg = f"не удалось запустить {cmd[0]}: {e}"
            print(f"agent-diff: {msg}", file=sys.stderr, flush=True)
            return False, msg
        try:
            code = proc.wait(timeout=session.timings.window_launch_wait)
        except subprocess.TimeoutExpired:
            code = None
        if code not in (None, 0):
            detail = catalog.read_log_from(path, log_pos)
            msg = f"не удалось открыть окно браузера ({cmd[0]} вышел с кодом {code})"
            print(f"agent-diff: {msg}", file=sys.stderr, flush=True)
            return False, f"{msg}\n{detail}".strip() if detail else msg
        session.mark_window_opened()
        # Команда-открыватель выходит, как только передала адрес браузеру: её выход не значит, что страницу закрыли
        if cmd[0] not in LAUNCHERS:
            with windows_lock:
                windows.append(proc)
        return True, None

    def open_window_fn(url):
        cmd = window_cmd(url)
        if not cmd:
            return False, None
        return open_page_window(cmd)

    # Фоновый процесс пишет вывод в файл блоками: без построчного сброса агент не увидит строк, пока сервер жив
    sys.stdout.reconfigure(line_buffering=True)
    # SIGTERM до первого файла каталога: без обработчика finally не убрал бы server.url, и next ждал бы погасший сервер
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    # Проверяем, что каталог разметки существует и актуальной версии до старта сервера
    catalog.read_analysis(path, check_version=True)

    session = ReviewSession(
        path,
        idle_limit=idle_minutes * 60,
        timings=timings,
        open_window_fn=open_window_fn,
        on_stop=lambda: shutdown("сервер остановлен: stop"),
    )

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
                    404, "нет такой страницы", "откройте адрес из вывода serve или позовите serve --reopen"
                )
            # Страница собирается заново на каждый запрос: в ней последний снимок, аннотация и вся переписка
            session.refresh(force=True)
            try:
                page_html = build_page(path, journal=session.journal)
                return self.reply(200, page_html, "text/html; charset=utf-8")
            except ValueError as e:
                self.reply_error(503, str(e), "запустите prepare заново и обновите страницу")

        def do_POST(self):
            # application/json с чужого сайта браузер шлёт только после preflight, а на него сервер не отвечает
            action = self.path.removeprefix(f"/{token}/")
            if action not in ACTIONS or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.reply_error(
                    404, "нет такого адреса", "обновите страницу или откройте её заново через serve --reopen"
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
                payload = session.dispatch(action, body)
            except annotate.AnnotateError as e:
                return self.reply_error(400, str(e), violations=e.violations)
            except ValueError as e:
                return self.reply_error(400, str(e), "обновите страницу" if action in PAGE_ACTIONS else None)
            except Exception as e:  # noqa: BLE001 — страница получает ответ на запрос при любом сбое
                return self.reply_error(500, str(e), "закройте окно и откройте страницу заново через serve --reopen")
            self.reply_json(200, payload)
            # stop гасит сервер после ответа: иначе daemon-поток обработчика умрёт, не дописав тело
            if action == "stop":
                session.shutdown()

    try:
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            raise OSError(errno.EADDRINUSE, f"порт {port} занят; запустите сервер заново") from None
        raise
    url = f"http://127.0.0.1:{srv.server_port}/{token}/"
    session.url = url

    def idle():
        last_check = time.time()
        while True:
            time.sleep(max(0.05, timings.shutdown_poll))
            if catalog.stop_requested(path):
                shutdown("сервер остановлен: stop")
                return
            now = time.time()
            if now - last_check < min(5, timings.window_idle):
                continue
            last_check = now
            # poll заодно забирает код выхода закрытого окна, и зомби Chrome не остаётся
            with windows_lock:
                window_closed = bool(windows) and all(w.poll() is not None for w in windows)
            if session.should_stop(window_closed):
                shutdown("сервер остановлен: страница закрыта")
                return

    with catalog.server_lock(path):
        try:
            catalog.clear_stop(path)
            catalog.clear_page_closed(path)
            catalog.write_url(path, url)
            serve_thread = threading.Thread(
                target=srv.serve_forever, kwargs={"poll_interval": timings.shutdown_poll}, daemon=True
            )
            serve_thread.start()
            # Вывод старта собирается в буфер: с --ready-fd он уходит каналом готовности start, а человеку —
            # полем display ответа serve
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
            session.mark_stopped()
            catalog.clear_stop(path)
            catalog.remove_url(path)


def main():
    """Процесс HTTP-сервера страницы: DIR [--ready-fd W] [--no-open]; клиент CLI запускает его напрямую."""
    import argparse

    p = argparse.ArgumentParser(
        prog="server.py", description="HTTP-сервер страницы agent-diff: DIR [--ready-fd W] [--no-open]"
    )
    p.add_argument("dir", metavar="DIR", help="каталог разметки, подготовленный prepare")
    # Канал готовности для client.start: человеку не нужен, поэтому не публичный флаг agent-diff
    p.add_argument("--ready-fd", type=int)
    p.add_argument("--no-open", action="store_true", help="не открывать окно браузера (тесты и фоновые вызовы)")
    args = p.parse_args()
    try:
        serve(os.path.abspath(args.dir), not args.no_open, args.ready_fd)
    except ValueError as e:
        print(f"agent-diff: {e}", file=sys.stderr)
        sys.exit(DATA)
    except OSError as e:
        print(f"agent-diff: {e.strerror or e}", file=sys.stderr)
        sys.exit(ENV)


if __name__ == "__main__":
    main()
