"""Аннотации и якоря: чистая семантика annotate и ask без дискового ввода-вывода.

Модуль знает, как разобрать пачку операций, проверить её по текущему состоянию журнала и файлам
разбора, собрать события для журнала, привязать группы к файлам страницы и найти место вопроса.
Хранилище — `catalog.py`: он коммитит готовую пачку событий под своим замком и не знает ни про
операции `annotate`, ни про ошибки валидации."""

import contextlib
import json

import discussions
from patch import hunk_lines, side_lines

# Категории файла в группе: что агент с ним сделал
ROLES = ("read", "same", "differs")
SIDES = ("old", "new")
PLACEHOLDER_TITLE = "Ещё не описаны агентом"
FORBIDDEN_PLACEHOLDER_TITLES = frozenset({"Читать", "Без разбора", "Без группы"})


class AnnotateError(ValueError):
    """Пачка операций annotate не прошла проверку: violations — список строк «<место>: <что не так>»."""

    def __init__(self, violations):
        self.violations = list(violations)
        super().__init__("\n".join(self.violations))


def parse_annotate_stdin(raw):
    """Разбирает stdin команды annotate: JSON-массив операций или JSONL (по операции на строку)."""
    text = raw.strip()
    if not text:
        raise AnnotateError(["stdin: нет операций"])
    if text.startswith("["):
        try:
            ops = json.loads(text)
        except json.JSONDecodeError as e:
            raise AnnotateError([f"stdin: невалидный JSON (строка {e.lineno}, столбец {e.colno})"]) from None
        if not isinstance(ops, list):
            raise AnnotateError(["stdin: ожидался JSON-массив или JSONL"])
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
            raise AnnotateError([f"stdin строка {idx}: невалидный JSON (столбец {e.colno})"]) from None
    return ops


class FileIndex:
    """Файлы разбора по путям и строкам диффа: строки патча считаются один раз на файл."""

    def __init__(self, files=None):
        self.files = list(files or [])
        self._by_path = {}
        self._by_new = {}
        self._by_old = {}
        for i, f in enumerate(self.files):
            old, new = f.get("old"), f.get("new")
            if old:
                self._by_path.setdefault(old, i)
                self._by_old.setdefault(old, i)
            if new:
                self._by_path.setdefault(new, i)
                self._by_new.setdefault(new, i)
        self._lines = {}

    def index(self, path):
        """Индекс файла по старому или новому пути; None — такого файла в разборе нет."""
        return self._by_path.get(path)

    def new_index(self, path):
        """Индекс файла по новому пути; None — файла с таким новым путём нет."""
        return self._by_new.get(path)

    def old_index(self, path):
        """Индекс файла по старому пути; None — файла с таким старым путём нет."""
        return self._by_old.get(path)

    def side_path(self, i, side):
        """Путь файла i ровно на стороне side (None, если этой стороны у файла нет)."""
        f = self.files[i]
        return f.get("new") if side == "new" else f.get("old")

    def for_paths(self, paths):
        """Индекс файла, у которого старый или новый путь из paths; None — такого файла нет."""
        wanted = {p for p in paths if p}
        for i, f in enumerate(self.files):
            if wanted & {p for p in (f.get("old"), f.get("new")) if p}:
                return i
        return None

    def name(self, i, side):
        """Путь файла i на стороне side: у удалённого или созданного — тот, что есть."""
        f = self.files[i]
        return (f.get("old") or f.get("new")) if side == "old" else (f.get("new") or f.get("old"))

    def find(self, path, side=None):
        """Файл показанного снимка, который называется path: (сторона, индекс).

        Без стороны — по точному пути: новому, а нет — старому, так что удалённый файл получает
        сторону old; файла нет — (выбранная сторона, None)."""
        if side is not None:
            if side not in SIDES:
                raise ValueError(f"сторона {side!r}: ждали old или new")
            return side, next((i for i, f in enumerate(self.files) if self.name(i, side) == path), None)
        for side_ in ("new", "old"):
            found = next((i for i, f in enumerate(self.files) if f.get(side_) == path), None)
            if found is not None:
                return side_, found
        return "new", None

    def lines(self, i):
        """Номера строк диффа файла i по сторонам: {'old': {...}, 'new': {...}}."""
        if i not in self._lines:
            self._lines[i] = side_lines(self.files[i].get("patch") or "")
        return self._lines[i]

    def has_line(self, i, side, line):
        """Есть ли строка line стороны side в диффе файла i."""
        return line in self.lines(i).get(side, ())

    def line_text(self, i, side, line):
        """Текст строки line стороны side файла i; None — строки не видно ни в файле, ни в патче.

        Строки новой стороны берутся из файла на снимке, а старой — из удалённых и неизменённых строк
        патча: тред хранит исходный текст привязанных строк и показывает его цитатой после правки."""
        f = self.files[i]
        if side == "new":
            lines = f.get("lines") or []
            return lines[line - 1] if discussions.is_pos_int(line) and line <= len(lines) else None
        for sign, old, _, text in hunk_lines(f.get("patch") or ""):
            if sign in ("-", " ") and old == line:
                return text[1:]
        return None

    def reading(self):
        """Индексы файлов, которые агент читает целиком."""
        return [i for i, f in enumerate(self.files) if f.get("category") == "read"]


def ask_anchor(files, head, file, side, line):
    """Место вопроса на показанном снимке из файла, стороны и строки; ValueError — файла или строки нет."""
    if line is not None and not discussions.is_pos_int(line):
        raise ValueError("строка вопроса: ожидалось положительное целое число")
    index = FileIndex(files)
    side_, i = index.find(file, side)
    if i is None:
        raise ValueError(f"в диффе показанного снимка нет файла {file}; назовите путь из диффа в --path")
    if line is not None and not index.has_line(i, side_, line):
        raise ValueError(
            f"{file}:{line} ({side_}) нет в диффе показанного снимка; укажите строку из диффа и сторону в --side"
        )
    place = {"path": index.name(i, side_), "side": side_, "start": line, "end": line, "snapshot": head}
    # Вопрос хранит исходный текст своих строк: после правки он показывается цитатой
    code = index.line_text(i, side_, line) if line is not None else None
    return {**place, **({"code": code} if code is not None else {})}


def _check_extra(obj, allowed, prefix, violations):
    """Фиксирует лишние поля объекта в список нарушений; возвращает True, если они есть."""
    extra = set(obj) - allowed
    for k in sorted(extra):
        violations.append(f"{prefix}: лишнее поле {k}")
    return bool(extra)


def _delete_event(message_id, group_titles):
    """Событие мягкого удаления; у описания группы оно помнит заголовок, чтобы страница нашла прежнюю группу."""
    ev = {"type": "delete", "id": message_id}
    if message_id in group_titles:
        ev["group_title"] = group_titles[message_id]
    return ev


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


def plan(journal, ops, files, head=None):
    """Валидирует пачку операций annotate по журналу и файлам и возвращает (события, результат).

    Ничего не пишет и не меняет журнал: при любом нарушении бросает AnnotateError со списком
    нарушений. Журнал читается через его публичные методы, поэтому вызов идёт под его замком."""
    if not isinstance(ops, list) or not ops:
        raise AnnotateError(["корень: нужен непустой список операций"])

    index = FileIndex(files)
    reading = index.reading()
    sim_next_id = journal.next_id
    sim_messages = journal.snapshot_messages()
    active_sum = journal.active_summary()
    sim_summary_id = active_sum["id"] if active_sum else None
    sim_group_desc_ids = journal.active_group_desc_ids()
    # Заголовки текущих описаний: мягко удалённое описание остаётся под своей группой, пока та есть в пачке
    sim_group_titles = {
        g["description_id"]: g.get("title") or ""
        for g in journal.current_groups() or []
        if g.get("description_id") is not None
    }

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
            sim_messages[mid] = discussions.message_record(ev)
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
                elif title in FORBIDDEN_PLACEHOLDER_TITLES:
                    violations.append(f"{gp}.title: {title!r} — зарезервированный заголовок системной группы")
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
                        sim_messages[mid] = discussions.message_record(ev)
                        desc_id = mid
                        new_ids.append(mid)
                elif has_desc_id:
                    did = g["description_id"]
                    if not discussions.is_pos_int(did):
                        violations.append(f"{gp}.description_id: ожидалось положительное целое число")
                    else:
                        ref = sim_messages.get(did)
                        if (
                            ref is None
                            or ref.get("deleted")
                            or ref.get("hidden")
                            or ref.get("origin") != "annotation_group"
                        ):
                            violations.append(f"{gp}.description_id: нет активного описания группы #{did}")
                        elif did in seen_desc_ids:
                            violations.append(f"{gp}.description_id: описание #{did} уже привязано к другой группе")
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
                    fidx = index.index(fpath)
                    if fidx is None:
                        violations.append(f"{fp}: в MR нет файла {fpath}")
                    elif fidx in seen_files:
                        violations.append(
                            f"{fp}: файл {fpath} уже в группе groups[{seen_files[fidx]}] — оставь его в одной группе"
                        )
                    else:
                        seen_files[fidx] = gi
                    role = item.get("role", "read")
                    if role not in ROLES:
                        violations.append(f"{fp}.role: {role!r} — не из допустимых: read, same, differs")
                    note = item.get("note", "")
                    if not isinstance(note, str):
                        violations.append(f"{fp}.note: ожидалась строка")
                    elif role in ("same", "differs") and not note.strip():
                        violations.append(f"{fp}.note: для роли {role} нужен непустой note")
                    built_files.append({"path": fpath, "role": role, "note": note if isinstance(note, str) else ""})

                if any(f["role"] in ("same", "differs") for f in built_files) and not any(
                    f["role"] == "read" for f in built_files
                ):
                    violations.append(
                        f"{gp}.files: при ролях same или differs нужен хотя бы один эталонный файл с ролью read"
                    )

                desc_ids_out.append(desc_id)
                if desc_id is not None:
                    sim_group_titles[desc_id] = title if isinstance(title, str) else ""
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
                names = ", ".join(index.name(i, "new") or "" for i in lost_reading)
                violations.append(f"{prefix}.groups: файлы «читать» без группы ({len(lost_reading)}): {names}")

            if len(violations) == op_errors_before:
                events.extend(new_events)
                event = {"type": "groups", "groups": built_groups}
                if head is not None:
                    event["head"] = head
                events.append(event)
                new_desc_set = {d for d in desc_ids_out if d is not None}
                for old_did in sorted(sim_group_desc_ids - new_desc_set):
                    if not sim_messages[old_did].get("deleted"):
                        events.append(_delete_event(old_did, sim_group_titles))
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
                fidx = index.index(fpath)
                if fidx is None:
                    violations.append(f"{prefix}.path: файла {fpath} нет в MR")
            side = op.get("side", "new")
            if side not in SIDES:
                violations.append(f"{prefix}.side: {side!r} — не из допустимых: old, new")
            if "line" not in op:
                violations.append(f"{prefix}: нет поля line")
                line = None
            else:
                line = op["line"]
                if line is not None and not discussions.is_pos_int(line):
                    violations.append(f"{prefix}.line: ожидалось целое число >= 1 или null")
                elif line is not None and fidx is not None and side in SIDES and not index.has_line(fidx, side, line):
                    violations.append(f"{prefix}.line: {fpath}:{line} ({side}) нет в диффе")
            text = op.get("text")
            if not isinstance(text, str) or not text.strip():
                violations.append(f"{prefix}.text: ожидалась непустая строка")

            if len(violations) == op_errors_before:
                mid = sim_next_id
                sim_next_id += 1
                # Текст привязанной строки хранится в сообщении: после правки тред показывает его цитатой
                code = index.line_text(fidx, side, line) if line is not None else None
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
                    **({"code": code} if code is not None else {}),
                    **({"snapshot": head} if head else {}),
                }
                events.append(ev)
                sim_messages[mid] = discussions.message_record(ev)
                issued_ids.append(mid)
                results.append({"op": "comment", "id": mid, "path": fpath, "side": side, "line": line})

        elif kind == "delete":
            has_extra = _check_extra(op, {"op", "id"}, prefix, violations)
            mid = op.get("id")
            if not discussions.is_pos_int(mid):
                violations.append(f"{prefix}.id: ожидалось положительное целое число")
                continue
            target = sim_messages.get(mid)
            if target is None:
                violations.append(f"{prefix}.id: нет сообщения #{mid}")
                continue
            if target.get("author") != "agent":
                violations.append(f"{prefix}.id: сообщение #{mid} не от агента")
                continue
            if target.get("deleted") or target.get("hidden"):
                violations.append(f"{prefix}.id: сообщение #{mid} уже удалено")
                continue
            if has_extra:
                continue
            events.append(_delete_event(mid, sim_group_titles))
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
    return events, {"ids": issued_ids, "results": results}


def system_group(files):
    """Единая системная группа для файлов «читать» вне групп агента."""
    return {
        "title": PLACEHOLDER_TITLE,
        "description": "",
        "theme": "",
        "placeholder": True,
        "files": files,
    }


def _is_system_group(group):
    return bool(group.get("placeholder")) or group.get("title") in FORBIDDEN_PLACEHOLDER_TITLES


def assemble_groups(prepared, reading):
    """Собирает группы страницы из пар (группа, записи её файлов) и нераспределённых файлов чтения.

    Опустевшие группы скрываются, системные сливаются в одну, а файлы reading вне групп попадают в неё же."""
    seen, out, system_files = set(), [], []
    for group, entries in prepared:
        kept = []
        for entry in entries:
            i = entry.get("file")
            if i is None or i in seen:
                continue
            seen.add(i)
            kept.append(entry)
        if _is_system_group(group):
            system_files.extend(kept)
        elif kept:
            out.append({**group, "files": kept})
    for i in reading:
        if i not in seen:
            system_files.append({"file": i, "role": "read", "note": ""})
    if system_files:
        out.append(system_group(system_files))
    return out


def _locate_group_file(index, files, path, d):
    """Индекс файла группы по пути её снимка и Дельте к файлам текущего снимка."""
    if path is None:
        return None
    if d is None:
        return index.index(path)
    moved = d.path(path)
    if moved is None:
        # Карточка удалённого файла остаётся в разборе под старым путём, но не карточка переименованного
        i = index.old_index(path)
        return i if i is not None and files[i].get("new") is None else None
    return index.new_index(moved)


def load_groups(journal, files, d=None, groups=None):
    """Привязывает снимок групп из журнала к файлам разбора.

    Группы без файлов скрываются, а нераспределённые файлы «читать» собираются в одну системную группу."""
    index = FileIndex(files)
    reading = index.reading()
    if groups is None:
        groups = journal.current_groups() or []
    prepared = []
    for g in groups:
        entries = []
        for item in g.get("files", []):
            i = _locate_group_file(index, files, item.get("path"), d)
            if i is not None:
                entries.append({"file": i, "role": item.get("role", "read"), "note": item.get("note", "")})
        did = g.get("description_id")
        desc = ""
        msg = journal.message(did) if did is not None and not journal.is_deleted(did) else None
        if msg is not None:
            desc = msg["text"]
        else:
            did = None
        group_entry = {
            "title": g.get("title", ""),
            "description": desc,
            "theme": g.get("theme") or "",
            "placeholder": False,
        }
        if did is not None:
            group_entry["description_id"] = did
        prepared.append((group_entry, entries))
    return assemble_groups(prepared, reading)
