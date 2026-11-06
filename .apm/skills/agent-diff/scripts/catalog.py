"""Каталог разметки: файлы одного разбора на диске. Только этот модуль знает их имена и как они защищены
от одновременного доступа, а вызывающие зовут операции: данные разбора, аннотация, версия данных,
Переписка, ожидание --next и адрес сервера."""

import contextlib
import fcntl
import json
import os
import secrets
import threading

_ANALYSIS = "map.json"
# Данные страницы на снимке рабочего дерева новее разобранного: их пишет сервер страницы, а не агент
_LIVE = "live.json"
_ANNOTATIONS = "annotations.json"
_READ_DIFF = "read.diff"
_OTHER_DIFF = "other.diff"
_DESCRIPTION = "mr.md"
_PAGE = "index.html"
_NOTES = "feedback.jsonl"
_REPLIES = "replies.jsonl"
_DELIVERED = "delivered"
_LOCK = "next.lock"
_OWNER = "next.owner"
_ALIVE = "agent.alive"
_URL = "server.url"
_LOG = "server.log"

_NOTE_FIELDS = ("kind", "path", "side", "start", "end", "code", "text", "thread", "snapshot")

# Номер фрагмента — следующая строка файла: потоки сервера берут его по одному
_notes_lock = threading.Lock()


def _file(path, name):
    return os.path.join(path, name)


def analysis_file(path):
    return _file(path, _ANALYSIS)


def read_diff_file(path):
    return _file(path, _READ_DIFF)


def read_diff_lines(path):
    """Номер последней строки у инструмента чтения агента: он считает и строку после последнего \\n.
    Файл читается байтами: текстовый режим сделал бы переводом строки и \\r внутри строки диффа."""
    with open(_file(path, _READ_DIFF), "rb") as f:
        return f.read().count(b"\n") + 1


def other_diff_file(path):
    return _file(path, _OTHER_DIFF)


def description_file(path):
    return _file(path, _DESCRIPTION)


def notes_file(path):
    return _file(path, _NOTES)


def replies_file(path):
    return _file(path, _REPLIES)


def log_file(path):
    return _file(path, _LOG)


def _write(path, name, text):
    with open(_file(path, name), "w") as f:
        f.write(text)


def _remove(path, name):
    with contextlib.suppress(OSError):
        os.remove(_file(path, name))


def read_analysis(path):
    with open(_file(path, _ANALYSIS)) as f:
        return json.load(f)


def write_analysis(path, data, read_diff, other_diff, description):
    """Пишет разбор: данные страницы, дифф для агента, дифф механики и удалённых, описание и коммиты."""
    os.makedirs(path, exist_ok=True)
    _write(path, _ANALYSIS, json.dumps(data, ensure_ascii=False))
    # Новый разбор — на новом снимке: прежние живые данные описывают правки после старого
    remove_live(path)
    _write(path, _READ_DIFF, read_diff)
    _write(path, _OTHER_DIFF, other_diff)
    _write(path, _DESCRIPTION, description)


def read_live(path):
    """Живые данные или None: их нет или сервер их ещё не записал."""
    try:
        with open(_file(path, _LIVE)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_live(path, data):
    # Страница читает файл, пока сервер его пишет: она видит или прежний, или новый целиком
    name = _file(path, _LIVE)
    with open(name + ".tmp", "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(name + ".tmp", name)


def remove_live(path):
    with contextlib.suppress(FileNotFoundError):
        os.remove(_file(path, _LIVE))


def has_annotations(path):
    return os.path.exists(_file(path, _ANNOTATIONS))


def annotations_stale(path):
    """Аннотация старше данных разбора описывает прошлый разбор: её строки на другом снимке."""
    try:
        return os.path.getmtime(_file(path, _ANNOTATIONS)) < os.path.getmtime(_file(path, _ANALYSIS))
    except FileNotFoundError:
        return False


def read_annotations(path):
    """Аннотация или None, когда её нет; ValueError — агент её ещё дописывает."""
    try:
        with open(_file(path, _ANNOTATIONS)) as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def data_version(path):
    """Версия данных страницы — время правки разбора, живых данных и аннотации: по ней страница узнаёт,
    что агент переписал аннотацию или разобрал заново, а сервер снял новый снимок."""
    stamps = []
    for name in (_ANALYSIS, _LIVE, _ANNOTATIONS):
        try:
            stamps.append(str(os.stat(_file(path, name)).st_mtime_ns))
        except OSError:
            stamps.append("0")
    return ":".join(stamps)


def _read_jsonl(path, name):
    """Записи файла по порядку; недописанная последняя строка ещё не запись."""
    records = []
    try:
        with open(_file(path, name)) as f:
            for line in f:
                if not line.endswith("\n"):
                    break
                if line.strip():
                    records.append(json.loads(line))
    except OSError:
        pass
    return records


def _append_jsonl(path, name, record):
    with open(_file(path, name), "a") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_notes(path):
    return _read_jsonl(path, _NOTES)


def read_replies(path):
    return _read_jsonl(path, _REPLIES)


def add_note(path, note):
    """Дописывает фрагмент со следующим номером и возвращает его запись; поля вне записи фрагмента отбрасывает."""
    with _notes_lock:
        count = 0
        if os.path.exists(_file(path, _NOTES)):
            with open(_file(path, _NOTES)) as f:
                count = sum(1 for _ in f)
        record = {"id": count + 1, **{k: note.get(k) for k in _NOTE_FIELDS if note.get(k) is not None}}
        _append_jsonl(path, _NOTES, record)
    return record


def add_reply(path, note_id, text):
    """Дописывает ответ агента на фрагмент #note_id; фрагмента нет — ValueError."""
    if not any(r["id"] == note_id for r in read_notes(path)):
        raise ValueError(f"нет фрагмента #{note_id}")
    _append_jsonl(path, _REPLIES, {"id": note_id, "text": text})


def read_delivered(path):
    """Номер последнего фрагмента, который получил агент; 0 — ещё ни одного."""
    try:
        with open(_file(path, _DELIVERED)) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def mark_delivered(path, note_id):
    _write(path, _DELIVERED, str(note_id))


@contextlib.contextmanager
def next_lock(path):
    """Замок доставки между процессами: под ним --next читает и отмечает доставленное, а страница чистит Переписку."""
    with open(_file(path, _LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def clear_feedback(path):
    """Удаляет Переписку: фрагменты, ответы и счётчик доставленного."""
    with _notes_lock, contextlib.suppress(OSError), next_lock(path):
        for name in (_NOTES, _REPLIES, _DELIVERED):
            _remove(path, name)


def take_wait(path):
    """Делает вызов владельцем ожидания фрагментов и возвращает его метку: ждёт только последний."""
    me = secrets.token_hex(8)
    _write(path, _OWNER, me)
    return me


def owns_wait(path, me):
    with open(_file(path, _OWNER)) as f:
        return f.read() == me


def touch_alive(path):
    """Отмечает, что агент слушает фрагменты."""
    alive = _file(path, _ALIVE)
    with open(alive, "a"):
        os.utime(alive)


def alive_at(path):
    """Когда агент последний раз отметился или None, если ни разу."""
    try:
        return os.path.getmtime(_file(path, _ALIVE))
    except OSError:
        return None


def has_url(path):
    return os.path.exists(_file(path, _URL))


def read_url(path):
    """Адрес сервера страницы; нет файла — FileNotFoundError: сервер погас."""
    with open(_file(path, _URL)) as f:
        return f.read().strip()


def write_url(path, url):
    _write(path, _URL, url + "\n")


def remove_url(path):
    _remove(path, _URL)


def write_page(path, html):
    """Пишет страницу для file:// и возвращает её путь."""
    _write(path, _PAGE, html)
    return _file(path, _PAGE)
