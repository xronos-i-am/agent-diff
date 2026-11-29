"""Клиент CLI ↔ сервер: HTTP-адаптер с пробуждением сервера и тестовый адаптер в том же процессе.

Все команды CLI ходят на сервер через ServerClient, поэтому обработка ошибок HTTP, изолированной сети
песочницы и пробуждения погасшего сервера живёт в одном месте."""

import contextlib
import json
import os
import select
import subprocess
import sys
import time
import urllib.error
import urllib.request

import annotate
import catalog
from gitcmd import DATA, ENV, NOTHING, OK, USAGE
from session import Timings

SERVER_GONE = "сервер страницы погас"
# Живой замок при недоступном 127.0.0.1 — сеть песочницы, а не погасший сервер: адрес и подсказку добавляет вызывающий
SANDBOX = "сервер страницы жив, но недоступен на 127.0.0.1 (изолированная сеть песочницы)"

# Признак готовности в канале от сервера к start: нулевой байт не встретится в выводе старта
READY = "\0"
# Сервер гасит потоки и удаляет server.url за доли секунды: пять секунд — с запасом на занятую машину
STOP_WAIT = 5
# Старт сервера — сборка страницы из map.json, секунды даже на большом MR: минута — с запасом на занятую машину
START_WAIT = 60
# Предел ожидания одного HTTP-запроса CLI: сервер отвечает быстро, а long-poll событий держит поток
HTTP_TIMEOUT = 15
# start запускает сервер отдельным процессом той же командой, что и человек, только с --foreground
TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent-diff")


class ServerClient:
    """Шов CLI ↔ сервер: HTTP в проде и тот же интерфейс в процессе для тестов."""

    def post(self, path, action, body, *, wake=True):
        raise NotImplementedError

    def has_server(self, path):
        """Сервер ещё обслуживает разбор: у HTTP — есть server.url, у in-process — сессия не погашена."""
        raise NotImplementedError

    def is_gone(self, path):
        """Сервер погас окончательно; в отличие от has_server, HTTP-адаптер проверяет и замок, и адрес."""
        raise NotImplementedError


def _raise_http_error(e):
    """Переводит HTTPError живого сервера в AnnotateError или ValueError с текстом ошибки."""
    try:
        err = json.loads(e.read().decode(errors="replace"))
    except ValueError:
        raise ValueError(f"сервер ответил {e.code}") from None
    if isinstance(err, dict) and err.get("violations"):
        raise annotate.AnnotateError(err["violations"]) from None
    raise ValueError(err.get("error") if isinstance(err, dict) else str(e)) from None


def _http_post(url, action, body):
    """Отправляет JSON POST на сервер и возвращает декодированный ответ; на 4xx/5xx бросает HTTPError."""
    raw = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url + action, raw, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return json.load(r)


class HttpClient(ServerClient):
    """Продакшен-адаптер: server.url, urllib и пробуждение сервера, когда он спит."""

    def post(self, path, action, body, *, wake=True):
        """Отправляет POST на сервер каталога path; если сервер спит и wake=True — будит его в фоне с --no-open."""
        url = None
        with contextlib.suppress(FileNotFoundError):
            url = catalog.read_url(path)
        if url:
            try:
                return _http_post(url, action, body)
            except urllib.error.HTTPError as e:
                alive = catalog.server_alive(path)
                # Чужой процесс на том же порту или протухший токен при мёртвом/неизвестном замке — сервер погас
                if alive is False or (e.code == 404 and alive is not True):
                    e.close()
                    catalog.remove_url(path)
                else:
                    _raise_http_error(e)
            except OSError:
                if catalog.server_alive(path) is True:
                    raise OSError(f"{SANDBOX}: {url}") from None
                catalog.remove_url(path)
        if not wake:
            raise FileNotFoundError(SERVER_GONE)
        code, payload = start(path, open_browser=False, port=0)
        if code != OK or not payload:
            raise ValueError(f"не удалось запустить сервер для {path} (код {code})")
        try:
            return _http_post(payload["url"], action, body)
        except urllib.error.HTTPError as e:
            _raise_http_error(e)

    def has_server(self, path):
        return catalog.has_url(path)

    def is_gone(self, path):
        return server_gone(path)


class InProcessClient(ServerClient):
    """Тестовый адаптер: действия идут прямо в ReviewSession, без сокета и подпроцессов."""

    def __init__(self, session):
        self.session = session

    def post(self, path, action, body, *, wake=True):
        if self.session.stopped and not wake:
            raise FileNotFoundError(SERVER_GONE)
        return self.session.dispatch(action, body)

    def has_server(self, path):
        return not self.session.stopped

    def is_gone(self, path):
        return self.session.stopped


def post_server(path, action, body, *, wake=True):
    """Отправляет POST на сервер каталога path HTTP-адаптером по умолчанию."""
    return HttpClient().post(path, action, body, wake=wake)


def wait_agent(path, since, timeout, timings=None):
    """Ждёт, пока next тронет agent.alive позже since; True — дождался, False — вышел timeout.

    Файл от прошлого разбора в том же каталоге старше since и не считается."""
    poll = (timings if timings is not None else Timings()).listen_poll
    deadline = time.time() + timeout
    while True:
        alive = catalog.alive_at(path)
        if alive is not None and alive >= since:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(poll)


def start(path, open_browser, port, idle_minutes=30):
    """Запускает сервер отдельным процессом и ждёт, пока он не начнёт слушать порт: (0, ответ) или (код ошибки, None).

    Если сервер уже работает (например, его разбудил --annotate с --no-open), --serve переиспользует его
    и при open_browser=True открывает окно."""
    # next_cmd — текстовый слой агента; импорт внутри функции разрывает цикл client → agent
    from agent import next_cmd

    if catalog.server_alive(path) is True and catalog.has_url(path):
        if open_browser:
            return open_page(path, auto=True)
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


def stop(path, client=None, timings=None):
    """Просит сервер страницы из path погаснуть и ждёт, пока он не удалит server.url; сервера нет — ValueError.

    Просьба идёт по адресу с токеном, а не сигналом по pid: погасший сервер не отвечает, и чужой процесс
    с тем же pid её не получит. Возвращает ответ команды с display для чата."""
    client = client if client is not None else HttpClient()
    timings = timings if timings is not None else Timings()
    try:
        client.post(path, "stop", {}, wake=False)
    except FileNotFoundError:
        raise ValueError(SERVER_GONE) from None
    except OSError:
        # Песочница: 127.0.0.1 недоступен, а сервер жив — просим его погаснуть через каталог
        catalog.request_stop(path)
    deadline = time.time() + STOP_WAIT
    while client.has_server(path):
        if time.time() >= deadline:
            raise ValueError(f"сервер страницы не погас за {STOP_WAIT} с")
        time.sleep(timings.stop_poll)
    return {"display": "сервер остановлен"}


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


def open_page(path, auto=False):
    """Просит запущенный --serve снова открыть окно страницы, а погасший сервер запускает заново.

    Возвращает (код выхода, ответ): код — как у start, ответ — данные и display для чата. Окно нового сервера
    открывает он сам: второе окно от --open встало бы рядом. При auto=True (повторный --serve) уже закрытую
    страницу сервер не переоткрывает."""
    # next_cmd — текстовый слой агента; импорт внутри функции разрывает цикл client → agent
    from agent import next_cmd

    wait_cmd = next_cmd(path)
    res = None
    try:
        res = HttpClient().post(path, "open", {"auto": True} if auto else {}, wake=False)
    except FileNotFoundError:
        # server.url нет или сервер погас: его запускает start ниже
        res = None
    except OSError as e:
        # Живой замок при недоступном loopback — сеть песочницы, а не погасший сервер
        print(f"agent-diff: {e}; откройте страницу вручную или запустите --open вне песочницы", file=sys.stderr)
        return ENV, None
    if res is not None:
        url = catalog.read_url(path)
        if res.get("already"):
            # Страница уже подключена: второе окно не открывается, а человек получает её адрес
            return OK, {
                "url": url,
                "opened": False,
                "already": True,
                "display": f"страница уже открыта: {url}",
                "next_cmd": wait_cmd,
            }
        if res.get("page_closed"):
            # Автоматический --serve после закрытия страницы не возвращает окно сам
            return OK, {
                "url": url,
                "opened": False,
                "page_closed": True,
                "display": f"страница закрыта: {url}",
            }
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
