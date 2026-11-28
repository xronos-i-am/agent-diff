"""Каталог разметки: файлы одного разбора на диске. Только этот модуль знает их имена и как они защищены
от одновременного доступа, а вызывающие зовут операции: данные разбора, журнал Аннотации и Переписки,
версия данных, ожидание --next и адрес сервера."""

import base64
import binascii
import contextlib
import copy
import fcntl
import json
import os
import secrets
import threading

import discussions
from patch import side_lines

_ANALYSIS = "map.json"
# Данные страницы на снимке рабочего дерева новее разобранного: их пишет сервер страницы, а не агент
_LIVE = "live.json"
_READ_DIFF = "read.diff"
_OTHER_DIFF = "other.diff"
# Вложения сообщений человека: отдельные файлы рядом с журналом, чтобы base64 не раздувал journal.jsonl
_IMAGES = "images"
# Единый append-only журнал: сообщения человека, ответы агента, вопросы, аннотация (summary, группы, комментарии),
# правки/отмены до доставки, удаления и сдвиг delivered
_JOURNAL = "journal.jsonl"
# Статус «решено» по id треда: целому номеру корневого сообщения или внешнему id импортированного треда
_RESOLVED = "resolved.json"
# Импортированные из PR/MR открытые inline-треды — отдельный файл каталога: их пишет сервер, а человек их не правит
_THREADS = "threads.json"
_RESOLVED_LOCK = "resolved.lock"
# Вокруг чтения-слияния-записи threads.json: файл пишут --prepare, сервер и --publish, в том числе без сервера
_THREADS_LOCK = "threads.lock"
_LOCK = "next.lock"
_OWNER = "next.owner"
_ALIVE = "agent.alive"
_URL = "server.url"
_LOG = "server.log"
_SERVER_LOCK = "server.lock"
_SERVER_STOP = "server.stop"

_MESSAGE_FIELDS = (
    "kind",
    "path",
    "side",
    "start",
    "end",
    "start_col",
    "end_col",
    "code",
    "fragment",
    "text",
    "thread",
    "snapshot",
    "client_id",
    "direct",
    "images",
    "external_id",
)
_ROLES = ("read", "same", "differs")
_SIDES = ("old", "new")

# Вложения: типы без перекодирования, расширение по проверенному MIME, а не по имени файла
IMAGE_TYPES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
}
IMAGE_MIME_BY_EXT = {ext: mime for mime, ext in IMAGE_TYPES.items()}
MAX_IMAGE_FILES = 10
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGES_BYTES = 25 * 1024 * 1024

# Замок на операции со статусами в процессе; между процессами — flock на resolved.lock
_resolved_lock = threading.Lock()
# Замок на чтение-слияние-запись threads.json в процессе; между процессами — flock на threads.lock
_threads_lock = threading.Lock()
# Замок на запись в journal.jsonl внутри процесса (единая точка записи — HTTP-сервер)
_journal_lock = threading.Lock()

STATUSES = ("open", "resolved")


class AnnotateError(ValueError):
    """Пачка операций --annotate не прошла проверку: violations — список строк «<место>: <что не так>»."""

    def __init__(self, violations):
        self.violations = list(violations)
        super().__init__("\n".join(self.violations))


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


def journal_file(path):
    return _file(path, _JOURNAL)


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


def threads_file(path):
    return _file(path, _THREADS)


def read_threads(path):
    """Импортированные внешние треды; файла нет или он битый — пустой список."""
    try:
        with open(_file(path, _THREADS)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def write_threads(path, threads):
    """Пишет threads.json атомарно: страница читает файл, пока его пишут, и видит прежний или новый целиком."""
    os.makedirs(path, exist_ok=True)
    name = _file(path, _THREADS)
    with open(name + ".tmp", "w") as f:
        json.dump(threads, f, ensure_ascii=False, indent=1)
    os.replace(name + ".tmp", name)


def update_threads(path, merge_fn):
    """Транзакционно обновляет threads.json: под threads.lock читает файл, сливает merge_fn(old) и пишет.

    Возвращает (old, updated). Сетевой вызов gh/glab остаётся снаружи замка: под ним только чтение,
    слияние и запись, поэтому медленная сеть не держит остальных писателей."""
    os.makedirs(path, exist_ok=True)
    with _threads_lock, open(_file(path, _THREADS_LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read_threads(path)
        updated = merge_fn(old)
        write_threads(path, updated)
        return old, updated


def data_version(path):
    """Версия данных страницы — время правки и размер разбора, живых данных, журнала, статусов и внешних тредов."""
    stamps = []
    for name in (_ANALYSIS, _LIVE, _JOURNAL, _RESOLVED, _THREADS):
        try:
            st = os.stat(_file(path, name))
            stamps.append(f"{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            stamps.append("0:0")
    return "|".join(stamps)


def read_resolved(path):
    """Статусы тредов: {int_id | "gh:…" | "gl:…": "open"|"resolved"}; файла нет или он битый — пустой
    словарь, все треды открыты."""
    try:
        with open(_file(path, _RESOLVED)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():
        if v not in STATUSES:
            continue
        try:
            num = int(k)
        except (ValueError, TypeError):
            num = None
        if num is not None and num >= 1:
            out[num] = v
        elif discussions.is_external_id(k):
            out[k] = v
    return out


def _write_resolved(path, statuses):
    """Пишет resolved.json атомарно: страница читает файл, пока его пишут, и видит прежний или новый целиком."""
    name = _file(path, _RESOLVED)
    with open(name + ".tmp", "w") as f:
        json.dump(statuses, f, ensure_ascii=False, indent=1)
    os.replace(name + ".tmp", name)


def set_status(path, discussion, status):
    """Ставит треду discussion (целый номер корневого сообщения или внешний id) статус status; иначе ValueError."""
    if status not in STATUSES:
        raise ValueError(f"статус {status!r}: ждали open или resolved")
    discussion = discussions.parse_thread_key(discussion)
    with _resolved_lock, open(_file(path, _RESOLVED_LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        statuses = read_resolved(path)
        if statuses.get(discussion, "open") == status:
            return
        statuses[discussion] = status
        _write_resolved(path, {str(k): v for k, v in statuses.items()})


def clear_resolved(path):
    """Стирает статусы «решено»: после повторного анализа ни один прежний тред не решён.

    Между процессами — flock на resolved.lock, как у set_status."""
    with _resolved_lock, open(_file(path, _RESOLVED_LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.exists(_file(path, _RESOLVED)):
            _write_resolved(path, {})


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


def _append_events(path, events):
    """Дописывает пачку событий в journal.jsonl одной записью."""
    if not events:
        return
    payload = "".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in events)
    with open(_file(path, _JOURNAL), "a") as f:
        f.write(payload)
        f.flush()


def _is_pos_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _image_signature_ok(mime, data):
    """Сигнатура байтов соответствует MIME: тип из запроса не подменяет содержимое."""
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _decode_image(item):
    """MIME, исходное имя и байты вложения из элемента запроса; ValueError — что не так с картинкой."""
    if not isinstance(item, dict):
        raise ValueError("изображение: ожидался объект")
    mime = item.get("mime")
    if mime not in IMAGE_TYPES:
        raise ValueError(f"изображение: тип {mime!r} не поддерживается — можно PNG, JPEG, WebP и GIF")
    url = item.get("url")
    prefix = f"data:{mime};base64,"
    if not isinstance(url, str) or not url.startswith(prefix):
        raise ValueError("изображение: ожидались data-URI с base64-данными")
    try:
        data = base64.b64decode(url[len(prefix) :], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("изображение: битые base64-данные") from None
    if not _image_signature_ok(mime, data):
        raise ValueError(f"изображение: данные не похожи на {mime}")
    name = item.get("name", "")
    if not isinstance(name, str) or len(name) > 255:
        raise ValueError("изображение: ожидалось имя файла не длиннее 255 символов")
    return mime, name, data


def store_images(path, images):
    """Проверяет вложения запроса и пишет их файлами в images/; возвращает ссылки для журнала.

    В журнал попадают только ссылки: base64 остаётся в запросе и на диске, а не в каждой строке journal.jsonl."""
    if images is None:
        return []
    if not isinstance(images, list):
        raise ValueError("изображения: ожидался список")
    if len(images) > MAX_IMAGE_FILES:
        raise ValueError(f"изображения: не больше {MAX_IMAGE_FILES} файлов в сообщении")
    decoded = [_decode_image(item) for item in images]
    total = sum(len(data) for _, _, data in decoded)
    for mime, _, data in decoded:
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError(f"изображение: больше {MAX_IMAGE_BYTES // (1024 * 1024)} МБ")
    if total > MAX_IMAGES_BYTES:
        raise ValueError(f"изображения: больше {MAX_IMAGES_BYTES // (1024 * 1024)} МБ на сообщение")
    refs = []
    if decoded:
        os.makedirs(_file(path, _IMAGES), exist_ok=True)
    for mime, name, data in decoded:
        filename = f"{secrets.token_hex(8)}.{IMAGE_TYPES[mime]}"
        with open(_file(path, f"{_IMAGES}/{filename}"), "wb") as f:
            f.write(data)
        refs.append({"file": f"{_IMAGES}/{filename}", "mime": mime, "name": name})
    return refs


def image_file(path, name):
    """Путь к сохранённому изображению по имени файла; ValueError — имя выходит из images/."""
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
        raise ValueError("недопустимое имя изображения")
    return _file(path, f"{_IMAGES}/{name}")


def stored_image_file(path, file):
    """Абсолютный путь к изображению по ссылке из журнала (images/<имя>)."""
    prefix = f"{_IMAGES}/"
    if not isinstance(file, str) or not file.startswith(prefix):
        raise ValueError("недопустимая ссылка на изображение")
    return image_file(path, file[len(prefix) :])


def image_mime(name):
    """MIME сохранённого изображения по расширению; неизвестное расширение — None."""
    ext = os.path.splitext(name)[1].lstrip(".").lower()
    return IMAGE_MIME_BY_EXT.get(ext)


def read_image(path, name):
    """Байты и MIME сохранённого изображения; ValueError — имя вне images/, OSError — файла нет."""
    with open(image_file(path, name), "rb") as f:
        data = f.read()
    return data, image_mime(name) or "application/octet-stream"


def _scattered_themes(groups):
    """Нарушения: темы, группы которых идут не подряд, — страница считает их разными темами."""
    done, last, warnings = set(), "", []
    for i, g in enumerate(groups):
        theme = g.get("theme") or ""
        if theme and theme != last and theme in done:
            warnings.append(f"groups[{i}].theme: группы темы «{theme}» идут не подряд — сгруппируйте их рядом")
            done.discard(theme)
        if theme:
            done.add(theme)
        last = theme
    return warnings


def _message_record(ev):
    """Преобразует событие создания сообщения в запись словаря сообщений журнала."""
    msg = {k: v for k, v in ev.items() if k != "type"}
    msg.setdefault("canceled", False)
    msg.setdefault("deleted", False)
    return msg


def _check_extra(obj, allowed, prefix, violations):
    """Фиксирует лишние поля объекта в список нарушений; возвращает True, если лишние поля найдены."""
    extra = set(obj) - allowed
    for k in sorted(extra):
        violations.append(f"{prefix}: лишнее поле {k}")
    return bool(extra)


class Journal:
    """Состояние журнала в памяти, собранное воспроизведением append-only journal.jsonl.

    Хранит сквозной счётчик id, все сообщения (включая удалённые/отменённые для проверки ссылок),
    текущий снимок групп аннотации и доставленный delivered. Пишет только сервер под своим замком."""

    def __init__(self, path):
        self.path = path
        self.next_id = 1
        self.messages = {}
        self.order = []
        self.groups = None
        self.delivered = 0
        self.event_count = 0
        self._load()

    def _load(self):
        for ev in _read_jsonl(self.path, _JOURNAL):
            self._apply_event(ev)

    def _apply_event(self, ev):
        self.event_count += 1
        kind = ev.get("type")
        if kind == "message":
            mid = ev["id"]
            self.messages[mid] = _message_record(ev)
            self.order.append(mid)
            if mid >= self.next_id:
                self.next_id = mid + 1
        elif kind == "edit":
            msg = self.messages.get(ev["id"])
            if msg is not None:
                msg["text"] = ev["text"]
        elif kind == "cancel":
            msg = self.messages.get(ev["id"])
            if msg is not None:
                msg["canceled"] = True
        elif kind == "delete":
            msg = self.messages.get(ev["id"])
            if msg is not None:
                msg["deleted"] = True
        elif kind == "clear":
            # Повторный анализ: прежние сообщения и снимок групп уходят, а сквозная нумерация и delivered —
            # общие для жизни каталога, и новая аннотация получает следующие номера
            for msg in self.messages.values():
                msg["deleted"] = True
            self.groups = None
        elif kind == "groups":
            self.groups = copy.deepcopy(ev.get("groups", []))
        elif kind == "delivered":
            did = ev.get("id", 0)
            if isinstance(did, int) and did > self.delivered:
                self.delivered = did

    def _commit(self, events):
        _append_events(self.path, events)
        for ev in events:
            self._apply_event(ev)

    def is_deleted(self, message_id):
        """Удалено ли само сообщение или его корневой тред."""
        msg = self.messages.get(message_id)
        if msg is None or msg.get("deleted") or msg.get("canceled"):
            return True
        thread = msg.get("thread")
        if thread is not None:
            root = self.messages.get(thread)
            if root is None or root.get("deleted") or root.get("canceled"):
                return True
        return False

    def active_messages(self):
        """Все неудалённые и неотменённые сообщения по порядку создания."""
        return [self.messages[mid] for mid in self.order if not self.is_deleted(mid)]

    def human_messages(self):
        """Активные сообщения человека по порядку (для --next и проверки unanswered)."""
        return [m for m in self.active_messages() if m.get("author") == "human"]

    def active_summary(self):
        """Текущее активное summary-сообщение или None."""
        for mid in reversed(self.order):
            m = self.messages[mid]
            if m.get("origin") == "annotation_summary" and not m.get("deleted"):
                return m
        return None

    def active_group_desc_ids(self):
        """Множество id активных описаний групп, на которые ссылается текущий снимок groups."""
        if not self.groups:
            return set()
        out = set()
        for g in self.groups:
            did = g.get("description_id")
            if did is not None and not self.is_deleted(did):
                out.add(did)
        return out

    def add_human_message(self, message):
        """Дописывает сообщение человека со следующим сквозным id и возвращает его запись.

        Вложения приходят в message["images"] data-URI, а в журнал попадают ссылками на файлы в images/."""
        thread = message.get("thread")
        if thread is not None:
            if not _is_pos_int(thread):
                raise ValueError(f"некорректный id треда: {thread!r}")
            if self.is_deleted(thread):
                raise ValueError(f"тред #{thread} не найден или удалён")
        external_id = message.get("external_id")
        if external_id is not None and not discussions.is_external_id(external_id):
            raise ValueError(f"некорректный внешний id треда: {external_id!r}")
        # Первое локальное сообщение в импортированном треде — корень треда с привязкой к внешнему id;
        # ответы в нём идут обычным thread и привязку не дублируют
        if thread is not None:
            external_id = None
            message = {k: v for k, v in message.items() if k != "external_id"}
        elif external_id is not None and not any(t.get("external_id") == external_id for t in read_threads(self.path)):
            raise ValueError(f"нет импортированного треда {external_id}")
        # Новое сообщение человека в треде снова открывает решённый тред
        if not message.get("kind") and (thread is not None or external_id is not None):
            set_status(self.path, thread if thread is not None else external_id, "open")
        reanalyze = message.get("kind") == discussions.REANALYZE
        with _journal_lock:
            text = message.get("text")
            images = store_images(self.path, message.get("images"))
            # Пустое сообщение без картинок ничего не говорит агенту; просьба о повторном анализе текста не несёт
            if not reanalyze and not (isinstance(text, str) and text.strip()) and not images:
                raise ValueError("пустое сообщение: нужен текст или изображение")
            # Сообщение из одних картинок хранит пустой текст, а не отсутствие поля
            if images and not isinstance(text, str):
                message = {**message, "text": ""}
            mid = self.next_id
            origin = "human_reply" if thread is not None else "human_question"
            data = {**message, "images": images} if images else {k: v for k, v in message.items() if k != "images"}
            fields = {k: data.get(k) for k in _MESSAGE_FIELDS if data.get(k) is not None}
            # Флаг «сразу в issue» — только true: другого значения провод не несёт, а любое другое
            # включило бы у агента заголовок отправки без черновика
            if fields.get("direct") is not True:
                fields.pop("direct", None)
            # Ответ в треде своего фрагмента не имеет: он берёт якорь и выделение корневого сообщения
            if thread is not None:
                for key in ("start_col", "end_col", "fragment"):
                    fields.pop(key, None)
            ev = {"type": "message", "id": mid, "author": "human", "origin": origin, **fields}
            # Просьба о повторном анализе одной записью очищает страницу и оставляет в журнале саму просьбу:
            # якоря и треды прежнего разбора больше не нужны, а новый разбор запишет аннотацию с нуля
            events = [{"type": "clear"}, ev] if reanalyze else [ev]
            self._commit(events)
            if reanalyze:
                clear_resolved(self.path)
            return {k: v for k, v in ev.items() if k != "type"}

    def edit_human_message(self, message_id, text):
        """Заменяет текст сообщения человека, которое агент ещё не получил; вложения правка не трогает."""
        if not isinstance(text, str):
            raise ValueError("пустой текст сообщения")
        with _journal_lock:
            msg = self.messages.get(message_id)
            if msg is None or msg.get("author") != "human":
                raise ValueError(f"нет сообщения #{message_id}")
            if msg.get("canceled"):
                raise ValueError(f"сообщение #{message_id} уже отменён")
            if self.delivered >= message_id:
                raise ValueError(f"сообщение #{message_id} агент уже получил — менять поздно")
            if not text.strip() and not msg.get("images"):
                raise ValueError("пустой текст сообщения")
            self._commit([{"type": "edit", "id": message_id, "text": text}])

    def cancel_human_message(self, message_id):
        """Отменяет сообщение человека, которое агент ещё не получил; повторная отмена — не ошибка."""
        with _journal_lock:
            msg = self.messages.get(message_id)
            if msg is None or msg.get("author") != "human":
                raise ValueError(f"нет сообщения #{message_id}")
            if msg.get("canceled"):
                return
            if self.delivered >= message_id:
                raise ValueError(f"сообщение #{message_id} агент уже получил — менять поздно")
            self._commit([{"type": "cancel", "id": message_id}])

    def mark_delivered(self, message_id):
        """Фиксирует наибольший номер доставленного сообщения человека событием в журнале."""
        if not _is_pos_int(message_id):
            raise ValueError(f"некорректный id delivered: {message_id!r}")
        with _journal_lock:
            if message_id > self.delivered:
                self._commit([{"type": "delivered", "id": message_id}])

    def add_question(self, text, anchor=None):
        """Дописывает вопрос агента со следующим сквозным id и возвращает его запись."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("пустой текст вопроса")
        with _journal_lock:
            mid = self.next_id
            place = {k: v for k, v in (anchor or {}).items() if v is not None}
            ev = {"type": "message", "id": mid, "author": "agent", "origin": "agent_question", "text": text, **place}
            self._commit([ev])
            return {k: v for k, v in ev.items() if k != "type"}

    def add_reply(self, target_id, text, before_write=None):
        """Дописывает ответ агента на любое неудалённое сообщение #target_id; возвращает запись нового #M."""
        if not _is_pos_int(target_id):
            raise ValueError(f"некорректный номер сообщения: {target_id!r}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("пустой текст ответа")
        with _journal_lock:
            target = self.messages.get(target_id)
            if target is None or self.is_deleted(target_id):
                raise ValueError(f"нет сообщения #{target_id} или оно удалено")
            if before_write is not None:
                before_write(target, self.messages)
            root_id = discussions.of_message(target)
            # Ответ агента, как и сообщение человека, снова открывает решённый тред; reanalyze тредом не является
            if target.get("kind") != discussions.REANALYZE:
                set_status(self.path, root_id, "open")
            mid = self.next_id
            ev = {
                "type": "message",
                "id": mid,
                "author": "agent",
                "origin": "agent_reply",
                "thread": root_id,
                "reply_to": target_id,
                "text": text,
            }
            self._commit([ev])
            return {k: v for k, v in ev.items() if k != "type"}

    def delete_message(self, message_id):
        """Помечает сообщение агента #message_id удалённым (исчезает со страницы вместе со своим тредом)."""
        if not _is_pos_int(message_id):
            raise ValueError(f"некорректный номер сообщения: {message_id!r}")
        with _journal_lock:
            msg = self.messages.get(message_id)
            if msg is None:
                raise ValueError(f"нет сообщения #{message_id}")
            if msg.get("author") != "agent":
                raise ValueError(f"сообщение #{message_id} не от агента — удалить можно только сообщение агента")
            if msg.get("deleted"):
                raise ValueError(f"сообщение #{message_id} уже удалено")
            self._commit([{"type": "delete", "id": message_id}])

    def withdraw_question(self, question_id):
        """Снимает вопрос агента #question_id (помечает тред resolved)."""
        if not _is_pos_int(question_id):
            raise ValueError(f"некорректный номер вопроса: {question_id!r}")
        msg = self.messages.get(question_id)
        if msg is None or msg.get("origin") != "agent_question" or msg.get("deleted"):
            known = [
                f"#{mid}"
                for mid in self.order
                if self.messages[mid].get("origin") == "agent_question" and not self.messages[mid].get("deleted")
            ]
            raise ValueError(
                f"нет вопроса #{question_id}; номер — в выводе --ask" + (f", есть: {', '.join(known)}" if known else "")
            )
        set_status(self.path, question_id, "resolved")

    def apply_annotate(self, ops, files, head):
        """Атомарно валидирует и применяет пачку операций --annotate.

        При любом нарушении не пишет ничего и бросает AnnotateError со списком нарушений.
        На успехе возвращает {"ids": [...], "results": [...]}."""
        if not isinstance(ops, list) or not ops:
            raise AnnotateError(["корень: нужен непустой список операций"])

        by_path = {}
        for i, f in enumerate(files):
            for p in (f.get("old"), f.get("new")):
                if p:
                    by_path.setdefault(p, i)
        reading = [i for i, f in enumerate(files) if f.get("category") == "read"]
        patch_lines = {}

        def file_side_lines(idx):
            if idx not in patch_lines:
                patch_lines[idx] = side_lines(files[idx].get("patch") or "")
            return patch_lines[idx]

        with _journal_lock:
            sim_next_id = self.next_id
            sim_messages = {mid: dict(m) for mid, m in self.messages.items()}
            active_sum = self.active_summary()
            sim_summary_id = active_sum["id"] if active_sum else None
            sim_group_desc_ids = self.active_group_desc_ids()

            violations = []
            events = []
            issued_ids = []
            results = []

            for oi, op in enumerate(ops):
                prefix = f"op[{oi}]"
                if not isinstance(op, dict):
                    violations.append(f"{prefix}: ожидался объект операции")
                    continue
                kind = op.get("op")
                if kind == "summary":
                    has_extra = _check_extra(op, {"op", "text"}, prefix, violations)
                    text = op.get("text")
                    if not isinstance(text, str) or not text.strip():
                        violations.append(f"{prefix}.text: ожидалась непустая строка")
                        continue
                    if has_extra:
                        continue
                    if sim_summary_id is not None:
                        events.append({"type": "delete", "id": sim_summary_id})
                        sim_messages[sim_summary_id]["deleted"] = True
                    mid = sim_next_id
                    sim_next_id += 1
                    ev = {"type": "message", "id": mid, "author": "agent", "origin": "annotation_summary", "text": text}
                    events.append(ev)
                    sim_messages[mid] = _message_record(ev)
                    sim_summary_id = mid
                    issued_ids.append(mid)
                    results.append({"op": "summary", "id": mid})

                elif kind == "groups":
                    _check_extra(op, {"op", "groups"}, prefix, violations)
                    raw_groups = op.get("groups")
                    if not isinstance(raw_groups, list):
                        violations.append(f"{prefix}.groups: ожидался список групп")
                        continue
                    op_errors_before = len(violations)
                    seen_files = {}
                    seen_desc_ids = set()
                    built_groups = []
                    desc_ids_out = []
                    new_events = []
                    new_ids = []

                    for gi, g in enumerate(raw_groups):
                        gp = f"{prefix}.groups[{gi}]"
                        if not isinstance(g, dict):
                            violations.append(f"{gp}: ожидался объект группы")
                            continue
                        _check_extra(g, {"title", "theme", "files", "description", "description_id"}, gp, violations)
                        title = g.get("title")
                        if not isinstance(title, str):
                            violations.append(f"{gp}.title: ожидалась строка")
                        theme = g.get("theme")
                        if theme is not None and not isinstance(theme, str):
                            violations.append(f"{gp}.theme: ожидалась строка")

                        has_desc = g.get("description") is not None
                        has_desc_id = g.get("description_id") is not None
                        desc_id = None
                        if has_desc and has_desc_id:
                            violations.append(f"{gp}: нельзя задавать description и description_id одновременно")
                        elif has_desc:
                            desc = g["description"]
                            if not isinstance(desc, str):
                                violations.append(f"{gp}.description: ожидалась строка")
                            elif desc.strip():
                                mid = sim_next_id
                                sim_next_id += 1
                                ev = {
                                    "type": "message",
                                    "id": mid,
                                    "author": "agent",
                                    "origin": "annotation_group",
                                    "text": desc,
                                }
                                new_events.append(ev)
                                sim_messages[mid] = _message_record(ev)
                                desc_id = mid
                                new_ids.append(mid)
                        elif has_desc_id:
                            did = g["description_id"]
                            if not _is_pos_int(did):
                                violations.append(f"{gp}.description_id: ожидалось положительное целое число")
                            else:
                                ref = sim_messages.get(did)
                                if ref is None or ref.get("deleted") or ref.get("origin") != "annotation_group":
                                    violations.append(f"{gp}.description_id: нет активного описания группы #{did}")
                                elif did in seen_desc_ids:
                                    violations.append(
                                        f"{gp}.description_id: описание #{did} уже привязано к другой группе"
                                    )
                                else:
                                    seen_desc_ids.add(did)
                                    desc_id = did

                        raw_files = g.get("files")
                        if not isinstance(raw_files, list):
                            violations.append(f"{gp}.files: ожидался список файлов")
                            raw_files = []
                        built_files = []
                        for fi, item in enumerate(raw_files):
                            fp = f"{gp}.files[{fi}]"
                            if not isinstance(item, dict):
                                violations.append(f"{fp}: ожидался объект файла")
                                continue
                            _check_extra(item, {"path", "role", "note"}, fp, violations)
                            fpath = item.get("path")
                            if not isinstance(fpath, str) or not fpath:
                                violations.append(f"{fp}.path: ожидалась непустая строка")
                                continue
                            fidx = by_path.get(fpath)
                            if fidx is None:
                                violations.append(f"{fp}: в MR нет файла {fpath}")
                            elif fidx in seen_files:
                                violations.append(
                                    f"{fp}: файл {fpath} уже в группе groups[{seen_files[fidx]}] — оставь его в одной группе"
                                )
                            else:
                                seen_files[fidx] = gi
                            role = item.get("role", "read")
                            if role not in _ROLES:
                                violations.append(f"{fp}.role: {role!r} — не из допустимых: read, same, differs")
                            note = item.get("note", "")
                            if not isinstance(note, str):
                                violations.append(f"{fp}.note: ожидалась строка")
                            built_files.append(
                                {"path": fpath, "role": role, "note": note if isinstance(note, str) else ""}
                            )

                        desc_ids_out.append(desc_id)
                        entry = {"title": title if isinstance(title, str) else "", "files": built_files}
                        if theme:
                            entry["theme"] = theme
                        if desc_id is not None:
                            entry["description_id"] = desc_id
                        built_groups.append(entry)

                    for msg in _scattered_themes(built_groups):
                        violations.append(f"{prefix}.{msg}")
                    lost_reading = [i for i in reading if i not in seen_files]
                    if lost_reading:
                        names = ", ".join(files[i].get("new") or files[i].get("old") or "" for i in lost_reading)
                        violations.append(f"{prefix}.groups: файлы «читать» без группы ({len(lost_reading)}): {names}")

                    if len(violations) == op_errors_before:
                        events.extend(new_events)
                        events.append({"type": "groups", "groups": built_groups})
                        new_desc_set = {d for d in desc_ids_out if d is not None}
                        for old_did in sorted(sim_group_desc_ids - new_desc_set):
                            if not sim_messages[old_did].get("deleted"):
                                events.append({"type": "delete", "id": old_did})
                                sim_messages[old_did]["deleted"] = True
                        sim_group_desc_ids = new_desc_set
                        issued_ids.extend(new_ids)
                        results.append({"op": "groups", "description_ids": desc_ids_out})

                elif kind == "comment":
                    _check_extra(op, {"op", "path", "side", "line", "text"}, prefix, violations)
                    op_errors_before = len(violations)
                    fpath = op.get("path")
                    fidx = None
                    if not isinstance(fpath, str) or not fpath:
                        violations.append(f"{prefix}.path: ожидалась непустая строка")
                    else:
                        fidx = by_path.get(fpath)
                        if fidx is None:
                            violations.append(f"{prefix}.path: файла {fpath} нет в MR")
                    side = op.get("side", "new")
                    if side not in _SIDES:
                        violations.append(f"{prefix}.side: {side!r} — не из допустимых: old, new")
                    if "line" not in op:
                        violations.append(f"{prefix}: нет поля line")
                        line = None
                    else:
                        line = op["line"]
                        if line is not None and not _is_pos_int(line):
                            violations.append(f"{prefix}.line: ожидалось целое число >= 1 или null")
                        elif (
                            line is not None
                            and fidx is not None
                            and side in _SIDES
                            and line not in file_side_lines(fidx)[side]
                        ):
                            violations.append(f"{prefix}.line: {fpath}:{line} ({side}) нет в диффе")
                    text = op.get("text")
                    if not isinstance(text, str) or not text.strip():
                        violations.append(f"{prefix}.text: ожидалась непустая строка")

                    if len(violations) == op_errors_before:
                        mid = sim_next_id
                        sim_next_id += 1
                        ev = {
                            "type": "message",
                            "id": mid,
                            "author": "agent",
                            "origin": "annotation",
                            "path": fpath,
                            "side": side,
                            "start": line,
                            "end": line,
                            "text": text,
                            **({"snapshot": head} if head else {}),
                        }
                        events.append(ev)
                        sim_messages[mid] = _message_record(ev)
                        issued_ids.append(mid)
                        results.append({"op": "comment", "id": mid, "path": fpath, "side": side, "line": line})

                elif kind == "delete":
                    has_extra = _check_extra(op, {"op", "id"}, prefix, violations)
                    mid = op.get("id")
                    if not _is_pos_int(mid):
                        violations.append(f"{prefix}.id: ожидалось положительное целое число")
                        continue
                    target = sim_messages.get(mid)
                    if target is None:
                        violations.append(f"{prefix}.id: нет сообщения #{mid}")
                        continue
                    if target.get("author") != "agent":
                        violations.append(f"{prefix}.id: сообщение #{mid} не от агента")
                        continue
                    if target.get("deleted"):
                        violations.append(f"{prefix}.id: сообщение #{mid} уже удалено")
                        continue
                    if has_extra:
                        continue
                    events.append({"type": "delete", "id": mid})
                    target["deleted"] = True
                    if sim_summary_id == mid:
                        sim_summary_id = None
                    sim_group_desc_ids.discard(mid)
                    results.append({"op": "delete", "id": mid})

                else:
                    violations.append(
                        f"{prefix}.op: неизвестная операция {kind!r}; допустимы: summary, groups, comment, delete"
                    )

            if violations:
                raise AnnotateError(violations)

            self._commit(events)
            return {"ids": issued_ids, "results": results}


def load_journal(path):
    """Загружает текущее состояние журнала с диска (для чтения в --next, page_data и тестах)."""
    return Journal(path)


def read_messages(path):
    """Активные сообщения человека по порядку."""
    return load_journal(path).human_messages()


def read_delivered(path):
    """Номер последнего сообщения человека, которое получил агент; 0 — ещё ни одного."""
    return load_journal(path).delivered


@contextlib.contextmanager
def next_lock(path):
    """Замок доставки между процессами: под ним --next читает и отмечает доставленное."""
    with open(_file(path, _LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def take_wait(path):
    """Делает вызов владельцем ожидания сообщений и возвращает его метку: ждёт только последний."""
    me = secrets.token_hex(8)
    _write(path, _OWNER, me)
    return me


def owns_wait(path, me):
    with open(_file(path, _OWNER)) as f:
        return f.read() == me


def touch_alive(path):
    """Отмечает, что агент слушает сообщения."""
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
