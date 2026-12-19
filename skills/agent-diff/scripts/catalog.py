"""Каталог разметки: файлы одного разбора на диске. Только этот модуль знает их имена и как они защищены
от одновременного доступа, а вызывающие зовут операции: данные разбора, журнал Аннотации и Переписки,
версия данных, ожидание next и адрес сервера."""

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
# Вокруг чтения-слияния-записи threads.json: файл пишут prepare, сервер и publish, в том числе без сервера
_THREADS_LOCK = "threads.lock"
_LOCK = "next.lock"
_OWNER = "next.owner"
# Разделяемый замок ожидающего next/serve: ядро снимает его само при SIGKILL, поэтому сервер видит живого слушателя
_LISTENER_LOCK = "agent.lock"
# Внутри процесса сервера probe LOCK_EX|LOCK_NB сериализуется, чтобы параллельные /alive и idle не ловили друг друга
_LISTENER_PROBE_LOCK = threading.Lock()
_ALIVE = "agent.alive"
_URL = "server.url"
_LOG = "server.log"
_SERVER_LOCK = "server.lock"
_SERVER_STOP = "server.stop"
# Последняя страница закрылась: повторный анализ прекращается, а ответы и вопросы идут только в чат
_PAGE_CLOSED = "page.closed"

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
    "action",
    "images",
    "external_id",
)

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


def append_log(path):
    """Открывает лог на дозапись и возвращает файл и смещение, с которого пойдут новые строки.

    Вывод окна идёт в этот файл, а по смещению сервер потом читает только то, что написал сам."""
    f = open(_file(path, _LOG), "a", errors="replace")  # noqa: SIM115 — файл живёт у вызывающего, пока пишет окно
    return f, os.fstat(f.fileno()).st_size


def read_log_from(path, pos):
    """Хвост лога с байтового смещения pos без крайних пробелов; лога нет — пустая строка."""
    try:
        with open(_file(path, _LOG), "rb") as f:
            f.seek(pos)
            return f.read().decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _write(path, name, text):
    with open(_file(path, name), "w") as f:
        f.write(text)


def _remove(path, name):
    with contextlib.suppress(OSError):
        os.remove(_file(path, name))


def read_analysis(path, *, check_version=False):
    """Данные разбора map.json; check_version — ValueError на каталоге, который `prepare` записал старой версией."""
    name = _file(path, _ANALYSIS)
    try:
        with open(name) as f:
            data = json.load(f)
    except FileNotFoundError:
        raise ValueError(f"нет {name}; запустите prepare --dir {path}") from None
    except ValueError as e:
        raise ValueError(f"повреждён {name}: {e}; запустите prepare --dir {path} заново") from None
    if check_version and any("key" not in f for f in data.get("files", ())):
        raise ValueError("каталог разметки старой версии — запустите prepare заново")
    return data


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
    for _, _, data in decoded:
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


def images_dir(path):
    """Каталог вложений сообщений; есть он не всегда — создаётся с первым изображением."""
    return _file(path, _IMAGES)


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


def _is_live(msg):
    """Живое сообщение: не мягко удалённое агентом, не скрытое и не отменённое человеком."""
    return not (msg.get("deleted") or msg.get("hidden") or msg.get("canceled"))


class Journal:
    """Состояние журнала в памяти, собранное воспроизведением append-only journal.jsonl.

    Хранит сквозной счётчик id, все сообщения (включая удалённые, скрытые и отменённые для проверки ссылок),
    текущий снимок групп аннотации и доставленный delivered. Пишет только сервер под своим замком."""

    def __init__(self, path):
        self.path = path
        # Реентерабельный замок журнала: методы чтения вызываются и изнутри transact
        self._lock = threading.RLock()
        self.next_id = 1
        self._messages = {}
        self.order = []
        self._groups = None
        self._groups_head = None
        self._reanalyzing = False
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
            self._messages[mid] = discussions.message_record(ev)
            self.order.append(mid)
            if mid >= self.next_id:
                self.next_id = mid + 1
            if ev.get("kind") == discussions.REANALYZE:
                self._reanalyzing = True
        elif kind == "edit":
            msg = self._messages.get(ev["id"])
            if msg is not None:
                msg["text"] = ev["text"]
        elif kind == "cancel":
            msg = self._messages.get(ev["id"])
            if msg is not None:
                msg["canceled"] = True
        elif kind == "delete":
            msg = self._messages.get(ev["id"])
            if msg is not None:
                msg["deleted"] = True
                # У мягко удалённого описания группы остаётся её заголовок: страница покажет текст под
                # прежней группой, пока та есть в новом снимке, а без неё — в «Общих»
                if ev.get("group_title") is not None:
                    msg["group_title"] = ev["group_title"]
        elif kind == "clear":
            # Повторный разбор: прежние сообщения уходят, а снимок групп остаётся до нового события groups;
            # прежние описания отвязаны, чтобы не привязаться к сохранённым группам повторно
            for msg in self._messages.values():
                msg["hidden"] = True
            for g in self._groups or []:
                g.pop("description_id", None)
        elif kind == "groups":
            self._groups = copy.deepcopy(ev.get("groups", []))
            self._groups_head = ev.get("head")
            self._reanalyzing = False
        elif kind == "delivered":
            did = ev.get("id", 0)
            if isinstance(did, int) and did > self.delivered:
                self.delivered = did

    def _commit(self, events):
        _append_events(self.path, events)
        for ev in events:
            self._apply_event(ev)

    def transact(self, plan_fn):
        """Под замком журнала получает от plan_fn пачку событий и результат, пишет пачку и возвращает результат.

        plan_fn зовётся с этим журналом и только читает его: исключение в plan_fn не пишет ничего."""
        with self._lock:
            events, result = plan_fn(self)
            self._commit(events)
            return result

    def message(self, message_id):
        """Запись сообщения по номеру или None."""
        return self._messages.get(message_id)

    def root_of(self, message):
        """Корневое сообщение треда message; у сообщения без треда — оно само."""
        if message.get("thread") is None:
            return message
        return self._messages.get(message["thread"]) or message

    def current_groups(self):
        """Текущий снимок групп аннотации или None, если аннотации ещё не было."""
        with self._lock:
            return copy.deepcopy(self._groups)

    def groups_snapshot(self):
        """Группы аннотации и снимок, к которому они привязаны, одним чтением под замком журнала."""
        with self._lock:
            return copy.deepcopy(self._groups), self._groups_head

    def groups_head(self):
        """Снимок, к которому привязаны текущие группы аннотации, или None."""
        with self._lock:
            return self._groups_head

    def is_reanalyzing(self):
        """Активен ли повторный разбор: последняя просьба reanalyze новее последнего события groups."""
        with self._lock:
            return self._reanalyzing

    def reanalyze_snapshot(self):
        """Признак активного повторного разбора и delivered одним чтением под замком журнала."""
        with self._lock:
            return self._reanalyzing, self.delivered

    def snapshot_messages(self):
        """Копия всех сообщений по номерам, включая удалённые и отменённые: для проверок по текущему состоянию."""
        with self._lock:
            return {mid: dict(msg) for mid, msg in self._messages.items()}

    def _root_unavailable(self, msg):
        """Корень треда скрыт или отменён: ответы такого треда не видны и не участвуют в работе."""
        thread = msg.get("thread")
        if thread is None:
            return False
        root = self._messages.get(thread)
        return root is None or root.get("hidden") or root.get("canceled")

    def is_deleted(self, message_id):
        """Не участвует ли сообщение в работе: само мягко удалено, скрыто или отменено, либо скрыт его корень.

        Мягко удалённый корень тред не закрывает: ответы в нём остаются активными, и человек может ответить
        снова — иначе удаление комментария с ответами уносило бы всю переписку."""
        with self._lock:
            msg = self._messages.get(message_id)
            if msg is None or not _is_live(msg):
                return True
            return self._root_unavailable(msg)

    def is_hidden(self, message_id):
        """Скрыто ли сообщение насовсем: собственные hidden или canceled, либо то же у корня треда."""
        with self._lock:
            msg = self._messages.get(message_id)
            if msg is None or msg.get("hidden") or msg.get("canceled"):
                return True
            return self._root_unavailable(msg)

    def active_messages(self):
        """Активные сообщения по порядку создания: мягко удалённые, скрытые и отменённые сюда не входят."""
        with self._lock:
            return [self._messages[mid] for mid in self.order if not self.is_deleted(mid)]

    def _deleted_roots_without_replies(self):
        """Номера мягко удалённых корней тредов агента без единого живого ответа: такой тред страница не видит."""
        live_roots = set()
        for msg in self._messages.values():
            thread = msg.get("thread")
            if thread is not None and _is_live(msg):
                live_roots.add(thread)
        hidden = set()
        for mid in self.order:
            msg = self._messages[mid]
            if (
                msg.get("author") == "agent"
                and msg.get("deleted")
                and msg.get("thread") is None
                and mid not in live_roots
            ):
                hidden.add(mid)
        return hidden

    def visible_messages(self):
        """Сообщения страницы по порядку создания: активные и мягко удалённые, но не скрытые и не отменённые.

        Удалённый корень треда агента без живых ответов скрывает тред целиком: ни он, ни его неактивные
        ответы не попадают на страницу, в панель тредов, в счётчики и в экспорт."""
        with self._lock:
            deleted_roots = self._deleted_roots_without_replies()
            return [
                self._messages[mid]
                for mid in self.order
                if mid not in deleted_roots
                and self._messages[mid].get("thread") not in deleted_roots
                and not self.is_hidden(mid)
            ]

    def human_messages(self):
        """Активные сообщения человека по порядку (для next и проверки незавершённой работы)."""
        return [m for m in self.active_messages() if m.get("author") == "human"]

    def has_pending_work(self):
        """Есть ли доставленная агенту работа человека, которую агент ещё не завершил.

        Сообщение человека ждёт ответа агента, пока нет agent_reply с reply_to (или более позднего ответа в
        том же треде); просьба reanalyze — пока не пришло событие groups новой аннотации. Недоставленная
        работа (id > delivered) агентом ещё не получена — её отправка при статусе «не ждёт» не должна
        переводить индикатор в «в работе»."""
        with self._lock:
            active = self.active_messages()
            delivered = self.delivered
            reanalyzing = self._reanalyzing
        answered_ids = set()
        latest_agent_reply_by_thread = {}
        for m in active:
            if m.get("author") == "agent" and m.get("origin") == "agent_reply":
                reply_to = m.get("reply_to")
                if reply_to is not None:
                    answered_ids.add(reply_to)
                root = m.get("thread")
                if root is not None and m["id"] > latest_agent_reply_by_thread.get(root, 0):
                    latest_agent_reply_by_thread[root] = m["id"]
        for m in active:
            if m.get("author") != "human":
                continue
            if m["id"] > delivered:
                continue
            if m.get("kind") == discussions.REANALYZE:
                # Повторный разбор закрывается группами новой аннотации, а не ответом agent_reply
                if reanalyzing:
                    return True
                continue
            if m.get("text") is None and not m.get("images"):
                continue
            if m["id"] in answered_ids:
                continue
            root = m.get("thread") if m.get("thread") is not None else m["id"]
            if latest_agent_reply_by_thread.get(root, 0) > m["id"]:
                continue
            return True
        return False

    def active_summary(self):
        """Текущее активное summary-сообщение или None."""
        for mid in reversed(self.order):
            m = self._messages[mid]
            if m.get("origin") == "annotation_summary" and not self.is_deleted(mid):
                return m
        return None

    def active_group_desc_ids(self):
        """Множество id активных описаний групп, на которые ссылается текущий снимок groups."""
        if not self._groups:
            return set()
        out = set()
        for g in self._groups:
            did = g.get("description_id")
            if did is not None and not self.is_deleted(did):
                out.add(did)
        return out

    def add_human_message(self, message):
        """Дописывает сообщение человека со следующим сквозным id и возвращает его запись.

        Вложения приходят в message["images"] data-URI, а в журнал попадают ссылками на файлы в images/.
        Проверки идут под замком и до записи: невалидное сообщение не переоткрывает решённый тред."""
        with self._lock:
            thread = message.get("thread")
            if thread is not None:
                if not discussions.is_pos_int(thread):
                    raise ValueError(f"некорректный id треда: {thread!r}")
                # Мягко удалённый корень остаётся на странице: отвечать в такой тред можно, и новый ответ
                # снова открывает его. Скрытый или отменённый тред — нет
                if self.is_hidden(thread):
                    raise ValueError(f"тред #{thread} не найден или удалён")
            external_id = message.get("external_id")
            if external_id is not None and not discussions.is_external_id(external_id):
                raise ValueError(f"некорректный внешний id треда: {external_id!r}")
            # Первое локальное сообщение в импортированном треде — корень треда с привязкой к внешнему id;
            # ответы в нём идут обычным thread и привязку не дублируют
            if thread is not None:
                external_id = None
                message = {k: v for k, v in message.items() if k != "external_id"}
            elif external_id is not None and not any(
                t.get("external_id") == external_id for t in read_threads(self.path)
            ):
                raise ValueError(f"нет импортированного треда {external_id}")
            reanalyze = message.get("kind") == discussions.REANALYZE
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
            # Новое сообщение человека в треде снова открывает решённый тред — только после записи сообщения
            if not message.get("kind") and (thread is not None or external_id is not None):
                set_status(self.path, thread if thread is not None else external_id, "open")
            return {k: v for k, v in ev.items() if k != "type"}

    def edit_human_message(self, message_id, text):
        """Заменяет текст сообщения человека, которое агент ещё не получил; вложения правка не трогает."""
        if not isinstance(text, str):
            raise ValueError("пустой текст сообщения")
        with self._lock:
            msg = self._messages.get(message_id)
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
        with self._lock:
            msg = self._messages.get(message_id)
            if msg is None or msg.get("author") != "human":
                raise ValueError(f"нет сообщения #{message_id}")
            if msg.get("canceled"):
                return
            if self.delivered >= message_id:
                raise ValueError(f"сообщение #{message_id} агент уже получил — менять поздно")
            self._commit([{"type": "cancel", "id": message_id}])

    def mark_delivered(self, message_id):
        """Фиксирует наибольший номер доставленного сообщения человека событием в журнале."""
        if not discussions.is_pos_int(message_id):
            raise ValueError(f"некорректный id delivered: {message_id!r}")
        with self._lock:
            if message_id > self.delivered:
                self._commit([{"type": "delivered", "id": message_id}])

    def add_question(self, text, anchor=None):
        """Дописывает вопрос агента со следующим сквозным id и возвращает его запись."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("пустой текст вопроса")
        with self._lock:
            mid = self.next_id
            place = {k: v for k, v in (anchor or {}).items() if v is not None}
            ev = {"type": "message", "id": mid, "author": "agent", "origin": "agent_question", "text": text, **place}
            self._commit([ev])
            return {k: v for k, v in ev.items() if k != "type"}

    def add_reply(self, target_id, text):
        """Дописывает ответ агента на видимое сообщение #target_id; возвращает запись нового #M."""
        if not discussions.is_pos_int(target_id):
            raise ValueError(f"некорректный номер сообщения: {target_id!r}")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("пустой текст ответа")
        with self._lock:
            target = self._messages.get(target_id)
            if target is None or self.is_hidden(target_id):
                raise ValueError(f"нет сообщения #{target_id} или оно удалено")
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
        """Помечает сообщение агента #message_id мягко удалённым: оно остаётся на странице серым, пока у треда есть живой ответ."""
        if not discussions.is_pos_int(message_id):
            raise ValueError(f"некорректный номер сообщения: {message_id!r}")
        with self._lock:
            msg = self._messages.get(message_id)
            if msg is None:
                raise ValueError(f"нет сообщения #{message_id}")
            if msg.get("author") != "agent":
                raise ValueError(f"сообщение #{message_id} не от агента — удалить можно только сообщение агента")
            if msg.get("deleted") or msg.get("hidden"):
                raise ValueError(f"сообщение #{message_id} уже удалено")
            ev = {"type": "delete", "id": message_id}
            # Удаление описания группы помнит её заголовок: страница оставит старый текст под этой группой
            for g in self._groups or []:
                if g.get("description_id") == message_id:
                    ev["group_title"] = g.get("title") or ""
                    break
            self._commit([ev])

    def withdraw_question(self, question_id):
        """Снимает вопрос агента #question_id (помечает тред resolved)."""
        if not discussions.is_pos_int(question_id):
            raise ValueError(f"некорректный номер вопроса: {question_id!r}")
        msg = self._messages.get(question_id)
        if msg is None or msg.get("origin") != "agent_question" or self.is_deleted(question_id):
            known = [
                f"#{mid}"
                for mid in self.order
                if self._messages[mid].get("origin") == "agent_question" and not self.is_deleted(mid)
            ]
            raise ValueError(
                f"нет вопроса #{question_id}; номер — в выводе ask" + (f", есть: {', '.join(known)}" if known else "")
            )
        set_status(self.path, question_id, "resolved")


def load_journal(path):
    """Загружает текущее состояние журнала с диска (для чтения в next, page_data и тестах)."""
    return Journal(path)


def read_messages(path):
    """Активные сообщения человека по порядку."""
    return load_journal(path).human_messages()


def read_delivered(path):
    """Номер последнего сообщения человека, которое получил агент; 0 — ещё ни одного."""
    return load_journal(path).delivered


@contextlib.contextmanager
def next_lock(path):
    """Замок доставки между процессами: под ним next читает и отмечает доставленное."""
    with open(_file(path, _LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def listener_lock(path):
    """Разделяемый замок ожидающего next/serve: живого слушателя сервер узнаёт по нему даже после SIGKILL.

    LOCK_SH, а не LOCK_EX: второй next не блокируется на замке, а штатно забирает ожидание через take_wait."""
    with open(_file(path, _LISTENER_LOCK), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        yield


def listener_active(path):
    """Ждёт ли сейчас сообщений next/serve: замок agent.lock удерживается, а пробный LOCK_EX занят."""
    with _LISTENER_PROBE_LOCK:
        try:
            with open(_file(path, _LISTENER_LOCK), "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
                fcntl.flock(lock, fcntl.LOCK_UN)
                return False
        except OSError:
            return False


def take_wait(path):
    """Делает вызов владельцем ожидания сообщений и возвращает его метку: ждёт только последний."""
    me = secrets.token_hex(8)
    _write(path, _OWNER, me)
    return me


def owns_wait(path, me):
    with open(_file(path, _OWNER)) as f:
        return f.read() == me


def alive_file(path):
    return _file(path, _ALIVE)


def touch_alive(path):
    """Отмечает, что агент слушает сообщения."""
    alive = alive_file(path)
    with open(alive, "a"):
        os.utime(alive)


def alive_at(path):
    """Когда агент последний раз отметился или None, если ни разу."""
    try:
        return os.path.getmtime(alive_file(path))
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
    """Удерживает замок живого сервера: по нему next, stop и serve --reopen видят сервер без сети на 127.0.0.1."""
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


def mark_page_closed(path):
    """Помечает, что последняя страница закрылась: маркер переживает и сервер, и перезагрузку каталога."""
    _write(path, _PAGE_CLOSED, "")


def clear_page_closed(path):
    """Снимает маркер закрытой страницы: новый alive или явное открытие вернули страницу."""
    _remove(path, _PAGE_CLOSED)


def page_closed(path):
    """Закрыта ли последняя страница разбора."""
    return os.path.exists(_file(path, _PAGE_CLOSED))
