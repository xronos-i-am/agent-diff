"""Каталог разметки: файлы одного разбора на диске. Только этот модуль знает их имена и как они защищены
от одновременного доступа, а вызывающие зовут операции: данные разбора, аннотация, версия данных,
Переписка, ожидание --next и адрес сервера."""

import contextlib
import fcntl
import json
import os
import secrets
import threading

import discussions

_ANALYSIS = "map.json"
# Данные страницы на снимке рабочего дерева новее разобранного: их пишет сервер страницы, а не агент
_LIVE = "live.json"
_ANNOTATIONS = "annotations.json"
_READ_DIFF = "read.diff"
_OTHER_DIFF = "other.diff"
_NOTES = "feedback.jsonl"
_REPLIES = "replies.jsonl"
# Вопросы агента человеку: их пишет --ask, а страница и --next читают через catalog
_QUESTIONS = "questions.jsonl"
_QUESTIONS_LOCK = "questions.lock"
# Статус «решено» по id обсуждения: отдельно от annotations.json, который агент переписывает при повторном анализе
_RESOLVED = "resolved.json"
_RESOLVED_LOCK = "resolved.lock"
_DELIVERED = "delivered"
_LOCK = "next.lock"
_OWNER = "next.owner"
_ALIVE = "agent.alive"
_URL = "server.url"
_LOG = "server.log"
_SERVER_LOCK = "server.lock"
_SERVER_STOP = "server.stop"

_NOTE_FIELDS = ("kind", "path", "side", "start", "end", "code", "text", "thread", "snapshot", "client_id")

# Номер фрагмента — следующая строка файла: потоки сервера берут его по одному
_notes_lock = threading.Lock()
# Статус меняют потоки сервера и --reply агента: поток — этим замком, процесс — flock на resolved.lock
_resolved_lock = threading.Lock()

STATUSES = ("open", "resolved")


def _file(path, name):
    return os.path.join(path, name)


def analysis_file(path):
    return _file(path, _ANALYSIS)


def read_diff_file(path):
    return _file(path, _READ_DIFF)


def read_diff_lines(path):
    """Номер последней строки у инструмента чтения агента: завершающий \\n новую строку не начинает.
    Файл читается байтами: текстовый режим сделал бы переводом строки и \\r внутри строки диффа."""
    with open(_file(path, _READ_DIFF), "rb") as f:
        return f.read().removesuffix(b"\n").count(b"\n") + 1


def other_diff_file(path):
    return _file(path, _OTHER_DIFF)


def notes_file(path):
    return _file(path, _NOTES)


def replies_file(path):
    return _file(path, _REPLIES)


def questions_file(path):
    return _file(path, _QUESTIONS)


def log_file(path):
    return _file(path, _LOG)


def open_log(path):
    """Открывает лог сервера страницы: старое содержимое стирается, а новые строки пишутся в конец.

    Конец, а не собственное смещение дескриптора: окно браузера пишет в тот же лог своим файлом, и две
    позиции без O_APPEND перезаписали бы вывод друг друга."""
    fd = os.open(_file(path, _LOG), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
    return os.fdopen(fd, "w", errors="replace")


def read_log(path):
    """Содержимое лога сервера страницы; лога нет — пустая строка."""
    try:
        with open(_file(path, _LOG), errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def annotations_file(path):
    return _file(path, _ANNOTATIONS)


def _write(path, name, text):
    with open(_file(path, name), "w") as f:
        f.write(text)


def _remove(path, name):
    with contextlib.suppress(OSError):
        os.remove(_file(path, name))


def read_analysis(path):
    name = _file(path, _ANALYSIS)
    try:
        with open(name) as f:
            return json.load(f)
    except FileNotFoundError:
        raise ValueError(f"нет {name}; запустите --prepare {path}") from None
    except ValueError as e:
        raise ValueError(f"повреждён {name}: {e}; запустите --prepare {path} заново") from None


def write_analysis(path, data, read_diff, other_diff):
    """Пишет разбор: данные страницы, дифф для агента и дифф механики и удалённых."""
    os.makedirs(path, exist_ok=True)
    _write(path, _ANALYSIS, json.dumps(data, ensure_ascii=False))
    # Новый разбор — на новом снимке: прежние живые данные описывают правки после старого
    remove_live(path)
    _write(path, _READ_DIFF, read_diff)
    _write(path, _OTHER_DIFF, other_diff)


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
    """Аннотация или None, когда её нет; ValueError — агент её ещё дописывает или JSON битый."""
    file = _file(path, _ANNOTATIONS)
    try:
        with open(file) as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except json.JSONDecodeError as e:
        raise ValueError(
            f"{file}: невалидный JSON (строка {e.lineno}, столбец {e.colno}); исправьте синтаксис JSON"
        ) from None


def data_version(path):
    """Версия данных страницы — время правки разбора, живых данных, аннотации, статусов и вопросов агента: по ней страница узнаёт,
    что агент переписал аннотацию или разобрал заново, а сервер снял новый снимок."""
    stamps = []
    for name in (_ANALYSIS, _LIVE, _ANNOTATIONS, _RESOLVED, _QUESTIONS):
        try:
            stamps.append(str(os.stat(_file(path, name)).st_mtime_ns))
        except OSError:
            stamps.append("0")
    return ":".join(stamps)


def read_resolved(path):
    """Статусы обсуждений: {id: "open"|"resolved"}; файла нет или он битый — пустой словарь, все обсуждения открыты.

    Записи не удаляются: комментарий агента, пропавший из аннотации и вернувшийся с тем же id, снова решён."""
    try:
        with open(_file(path, _RESOLVED)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if v in STATUSES} if isinstance(data, dict) else {}


def set_status(path, discussion, status):
    """Ставит обсуждению discussion статус status; неизвестный статус — ValueError."""
    if status not in STATUSES:
        raise ValueError(f"статус {status!r}: ждали open или resolved")
    if not isinstance(discussion, str) or not discussion:
        raise ValueError("нет id обсуждения")
    with _resolved_lock, open(_file(path, _RESOLVED_LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        statuses = read_resolved(path)
        if statuses.get(discussion, "open") == status:
            return
        statuses[discussion] = status
        # Страница читает файл, пока его пишут: она видит или прежний, или новый целиком
        name = _file(path, _RESOLVED)
        with open(name + ".tmp", "w") as f:
            json.dump(statuses, f, ensure_ascii=False, indent=1)
        os.replace(name + ".tmp", name)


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
    """Фрагменты по порядку, кроме отменённых человеком до получения агентом: их не видит никто."""
    return [n for n in _read_jsonl(path, _NOTES) if not n.get("canceled")]


def find_note(path, note_id, notes=None):
    """Фрагмент с номером note_id; notes — уже прочитанные фрагменты. Нет такого — ValueError с подсказкой."""
    note = next((n for n in (read_notes(path) if notes is None else notes) if n["id"] == note_id), None)
    if note is None:
        raise ValueError(f"нет фрагмента #{note_id}; проверьте номер в выводе --next")
    return note


def read_replies(path):
    return _read_jsonl(path, _REPLIES)


def add_note(path, note):
    """Дописывает фрагмент со следующим номером и возвращает его запись; поля вне записи фрагмента отбрасывает."""
    # Статус — до записи фрагмента: упавшая запись статуса не оставит фрагмента, который клиент отправил бы заново.
    # Новая реплика человека в ветке возвращает решённое обсуждение в открытые
    if note.get("thread") is not None and not note.get("kind"):
        set_status(path, discussions.thread_id(note["thread"]), "open")
    with _notes_lock:
        count = 0
        if os.path.exists(_file(path, _NOTES)):
            with open(_file(path, _NOTES)) as f:
                count = sum(1 for _ in f)
        record = {"id": count + 1, **{k: note.get(k) for k in _NOTE_FIELDS if note.get(k) is not None}}
        _append_jsonl(path, _NOTES, record)
    return record


def _change_note(path, note_id, change, repeat=False):
    """Переписывает запись ещё не полученного агентом фрагмента note_id вызовом change.

    Под next_lock: --next читает фрагменты и двигает delivered под тем же замком, так что полученный
    фрагмент не перепишется. Строка остаётся на месте — номера следующих фрагментов не сдвигаются.
    repeat — уже достигнутое состояние не ошибка: отменённый фрагмент не отменяют второй раз."""
    with _notes_lock, next_lock(path):
        records = _read_jsonl(path, _NOTES)
        record = next((r for r in records if r.get("id") == note_id), None)
        if record is None:
            raise ValueError(f"нет фрагмента #{note_id}")
        if record.get("canceled"):
            if repeat:
                return
            raise ValueError(f"фрагмент #{note_id} уже отменён")
        if read_delivered(path) >= note_id:
            raise ValueError(f"фрагмент #{note_id} агент уже получил — менять поздно")
        change(record)
        # Файл переписан целиком: --next и страница видят или прежние записи, или новые
        name = _file(path, _NOTES)
        with open(name + ".tmp", "w") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
        os.replace(name + ".tmp", name)


def cancel_note(path, note_id):
    """Отменяет фрагмент, которого агент ещё не получил: --next его не напечатает, а номер остаётся занятым.

    Повторная отмена — не ошибка: фрагмент уже не дойдёт до агента."""
    _change_note(path, note_id, lambda record: record.update(canceled=True), repeat=True)


def edit_note(path, note_id, text):
    """Заменяет текст фрагмента, которого агент ещё не получил: до агента дойдёт правка."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("пустой текст фрагмента")
    _change_note(path, note_id, lambda record: record.update(text=text))


def read_questions(path):
    return _read_jsonl(path, _QUESTIONS)


def add_question(path, text, anchor=None):
    """Дописывает вопрос агента со следующим номером и возвращает его запись; anchor — поля места вопроса
    (path, side, start, end, snapshot) или None у общего вопроса."""
    # Номера пишет только --ask, но два --ask подряд из разных процессов не должны взять один номер
    with open(_file(path, _QUESTIONS_LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = {
            "id": len(read_questions(path)) + 1,
            "text": text,
            **{k: v for k, v in (anchor or {}).items() if v is not None},
        }
        _append_jsonl(path, _QUESTIONS, record)
    return record


def add_reply(path, note_id, text):
    """Дописывает ответ агента на фрагмент #note_id; фрагмента нет — ValueError."""
    note = find_note(path, note_id)
    # Ответ агента, как и реплика человека, возвращает решённое обсуждение в открытые; статус — до записи ответа.
    # Ветка фидбека — такое же обсуждение, а просьба о повторном анализе обсуждением не является
    if note.get("kind") != discussions.REANALYZE:
        set_status(path, discussions.of_note(note), "open")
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
    """Замок доставки между процессами: под ним --next читает и отмечает доставленное."""
    with open(_file(path, _LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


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


@contextlib.contextmanager
def server_lock(path):
    """Удерживает замок живого сервера: по нему --next, --stop и --open видят сервер без сети на 127.0.0.1."""
    with open(_file(path, _SERVER_LOCK), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"сервер для {path} уже запущен") from None
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def server_alive(path):
    """Жив ли сервер по замку в каталоге: True — держит замок, False — замок свободен, None — файла замка нет."""
    try:
        with open(_file(path, _SERVER_LOCK)) as f:
            try:
                fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(f, fcntl.LOCK_UN)
            return False
    except FileNotFoundError:
        return None


def request_stop(path):
    """Просит живой сервер погаснуть через каталог, когда HTTP 127.0.0.1 недоступен из песочницы."""
    _write(path, _SERVER_STOP, "")


def stop_requested(path):
    return os.path.exists(_file(path, _SERVER_STOP))


def clear_stop(path):
    _remove(path, _SERVER_STOP)
