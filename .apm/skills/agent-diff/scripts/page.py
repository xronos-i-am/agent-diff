"""Страница MR: аннотация агента, привязанная к диффу, в шаблоне assets/page.html."""

import html
import json
import os
import shutil
import subprocess

import live
from patch import side_lines
from prepare import LIVE

PAGE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "assets", "page.html")
HUNKS = os.path.join(os.path.dirname(PAGE), "hunks.js")
# Свой профиль — свой процесс Chrome: окно уже запущенного Chrome флаги размера пропускает
CHROME_PROFILE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "agent-diff", "chrome")
# Окну страницы из Chrome нужен только показ страницы и микрофон, которого флаги не касаются.
# Новый профиль без этих флагов встречает приветствием, вопросом о браузере по умолчанию и паролем
# связки ключей и выбором поисковика, предлагает перевод, после закрытия убийством процесса — восстановить
# страницы, а в фоне ставит расширения и ходит в сеть
CHROME_FLAGS = [
    "--no-first-run", "--no-default-browser-check", "--password-store=basic",
    "--disable-search-engine-choice-screen", "--hide-crash-restore-bubble",
    "--disable-features=Translate,MediaRouter,OptimizationHints",
    "--disable-extensions", "--disable-default-apps", "--disable-sync", "--disable-component-update",
    "--disable-background-networking", "--disable-client-side-phishing-detection", "--no-pings",
    "--start-maximized",
]


class OldCatalog(ValueError):
    """Каталог разбора записан версией без key и fresh в файлах разбора: страница не получала бы обновлений.
    Разбор дешевле повторить, а каталог всё равно временный. Текст — для человека, без префикса agent-diff."""


def load_annotations(path, files):
    """Привязывает комментарии агента к файлам и строкам диффа; что не привязалось — в предупреждения."""
    ann_path = os.path.join(path, "annotations.json")
    ann = None
    warnings = []
    # Аннотация старше map.json описывает прошлый разбор: её строки на другом снимке, и пока агент
    # пишет новую, страница показывает разбор без неё
    if os.path.exists(ann_path) and os.path.getmtime(ann_path) < os.path.getmtime(os.path.join(path, "map.json")):
        warnings.append("annotations.json от прошлого разбора — запиши аннотацию заново")
    elif os.path.exists(ann_path):
        with open(ann_path) as f:
            ann = json.load(f)
    by_path = {}
    for i, f in enumerate(files):
        for p in (f["old"], f["new"]):
            if p:
                by_path.setdefault(p, i)

    reading = [i for i, f in enumerate(files) if f["category"] == "read"]
    if ann is None:
        return {"summary": "", "comments": [],
                "groups": [{"title": "Читать", "description": "", "files": [
                    {"file": i, "role": "read", "note": ""} for i in reading]}]}, warnings

    seen, groups = set(), []
    for g in ann.get("groups", []):
        entries_ = []
        for item in g.get("files", []):
            i = by_path.get(item.get("path"))
            if i is None:
                warnings.append(f"группа «{g.get('title')}»: в MR нет файла {item.get('path')}")
            elif i in seen:
                warnings.append(f"файл в двух группах: {item.get('path')}")
            else:
                seen.add(i)
                entries_.append({"file": i, "role": item.get("role", "read"), "note": item.get("note", "")})
        groups.append({"title": g.get("title", ""), "description": g.get("description", ""), "files": entries_})
    lost = [i for i in reading if i not in seen]
    if lost:
        warnings.append(f"файлы «читать» без группы ({len(lost)}): "
                        + ", ".join(files[i]["new"] or files[i]["old"] for i in lost))
        groups.append({"title": "Без группы", "description": "Агент не отнёс эти файлы ни к одной группе.",
                       "files": [{"file": i, "role": "read", "note": ""} for i in lost]})

    lines = {}
    comments = []
    for c in ann.get("comments", []):
        p = c.get("path")
        i = by_path.get(p)
        if i is None:
            warnings.append(f"комментарий к файлу, которого нет в MR: {p}:{c.get('line')}")
            continue
        side = "old" if c.get("side") == "old" else "new"
        if i not in lines:
            lines[i] = side_lines(files[i]["patch"])
        line = c.get("line")
        if line is not None and line not in lines[i][side]:
            warnings.append(f"{p}:{line} ({side}) нет в диффе — комментарий ушёл в шапку файла")
            line = None
        comments.append({"file": i, "side": side, "line": line, "text": c.get("text", "")})

    return {"summary": ann.get("summary", ""), "groups": groups, "comments": comments}, warnings


def read_delivered(path):
    try:
        with open(os.path.join(path, "delivered")) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def read_jsonl(path, name):
    """Записи файла по порядку; недописанная последняя строка ещё не запись."""
    records = []
    try:
        with open(os.path.join(path, name)) as f:
            for line in f:
                if not line.endswith("\n"):
                    break
                if line.strip():
                    records.append(json.loads(line))
    except OSError:
        pass
    return records


def data_version(path):
    """Версия данных страницы — время правки разбора, живых данных и аннотации: по ней страница узнаёт,
    что агент переписал annotations.json или разобрал заново, а сервер снял новый снимок."""
    stamps = []
    for name in ("map.json", LIVE, "annotations.json"):
        try:
            stamps.append(str(os.stat(os.path.join(path, name)).st_mtime_ns))
        except OSError:
            stamps.append("0")
    return ":".join(stamps)


def page_data(path):
    """Данные страницы: карта, аннотация и переписка — фрагменты человека и ответы агента на них.

    Рабочее дерево правили после разбора — карта и строки нового снимка."""
    version = data_version(path)
    with open(os.path.join(path, "map.json")) as f:
        m = json.load(f)
    if any("key" not in f for f in m["files"]):
        raise OldCatalog("каталог разбора старой версии — запустите --prepare заново")
    ann, warnings = load_annotations(path, m["files"])
    cur = live.load(path, m.get("head"))
    data = cur or m
    cfg = m.get("live")
    if cur:
        ann = live.onto(ann, m["files"], data["files"], live.interdiff(cfg, m["head"], data["head"]))
    data["analyzed"] = m.get("head")
    # Правила, по которым агент писал аннотацию, — разобранного снимка, а не живого
    data["rules"] = m.get("rules")
    data["ann"] = ann
    data["version"] = version
    # Переписка живёт в файлах каталога, а не на странице: после перезагрузки она снова на своих строках
    data["notes"] = [live.note_onto(n, cfg, data.get("head")) for n in read_jsonl(path, "feedback.jsonl")]
    data["replies"] = read_jsonl(path, "replies.jsonl")
    data["delivered"] = read_delivered(path)
    return data, warnings


def build_page(path):
    data, warnings = page_data(path)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    with open(PAGE) as f:
        template = f.read()
    with open(HUNKS) as f:
        hunks = f.read()
    # Логика встаёт раньше данных: дифф самой страницы несёт __HUNKS__ в тексте патча
    page = template.replace("__HUNKS__", hunks)
    return page.replace("__TITLE__", html.escape(data["title"])).replace("__DATA__", payload), warnings


def window_cmd(url):
    """Команда развёрнутого окна Chrome без вкладок и адресной строки, а без Chrome — браузера по умолчанию.

    Нет ни того, ни другого — печатает, что адрес открывать вручную, и возвращает None."""
    chrome = next((b for b in ("google-chrome", "chromium", "chromium-browser") if shutil.which(b)), None)
    if chrome:
        return [chrome, f"--user-data-dir={CHROME_PROFILE}", *CHROME_FLAGS, f"--app={url}"]
    cmd = ["xdg-open", url] if shutil.which("xdg-open") else None
    if cmd is None:
        print("нет ни Chrome, ни xdg-open — откройте адрес вручную")
    return cmd


def open_window(cmd):
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def render_page(path, open_browser, need_annotations=False):
    """Предупреждения печатает и возвращает: без аннотации страница собирается, но разметки агента в ней нет."""
    page_html, warnings = build_page(path)
    if need_annotations and not os.path.exists(os.path.join(path, "annotations.json")):
        warnings.append("нет annotations.json — запиши аннотацию")
    page = os.path.join(path, "index.html")
    with open(page, "w") as f:
        f.write(page_html)
    for w in warnings:
        print(f"!!! {w}")
    print(f"страница: {page}")
    cmd = window_cmd(f"file://{os.path.abspath(page)}") if open_browser else None
    if cmd:
        open_window(cmd)
    return warnings
