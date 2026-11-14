"""Страница MR: аннотация агента, привязанная к диффу, в шаблоне assets/page.html."""

import html
import json
import os
import re
import shutil
import subprocess
import sys

import catalog
import discussions
import live
from analysis import file_key
from patch import side_lines, trim

PAGE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "assets", "page.html")
# Код страницы лежит отдельными файлами, чтобы его видели линтеры, и встаёт в шаблон вместо заглушки
EMBEDDED = {
    name: os.path.join(os.path.dirname(PAGE), file)
    for name, file in (
        ("HUNKS", "hunks.js"),
        ("TALK", "talk.js"),
        ("MARKUP", "markup.js"),
        ("TOC", "toc.js"),
        ("PAGE_JS", "page.js"),
        ("PAGE_CSS", "page.css"),
    )
}
# Свой профиль — свой процесс Chrome: окно уже запущенного Chrome флаги размера пропускает
CHROME_PROFILE = os.path.join(
    os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "agent-diff", "chrome"
)
# Окну страницы из Chrome нужен только показ страницы и микрофон, которого флаги не касаются.
# Новый профиль без этих флагов встречает приветствием, вопросом о браузере по умолчанию и паролем
# связки ключей и выбором поисковика, предлагает перевод, после закрытия убийством процесса — восстановить
# страницы, а в фоне ставит расширения и ходит в сеть
CHROME_FLAGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--password-store=basic",
    "--disable-search-engine-choice-screen",
    "--hide-crash-restore-bubble",
    "--disable-features=Translate,MediaRouter,OptimizationHints",
    "--disable-extensions",
    "--disable-default-apps",
    "--disable-sync",
    "--disable-component-update",
    "--disable-background-networking",
    "--disable-client-side-phishing-detection",
    "--no-pings",
    "--start-maximized",
]


def check_annotations(path, ann):
    """Проверяет форму annotations.json; не та форма — ValueError с путём к файлу и номером записи."""
    name = catalog.annotations_file(path)
    hint = "исправьте аннотацию по шаблону"
    if not isinstance(ann, dict):
        raise ValueError(f"{name}: корень — не объект; {hint}")
    if not isinstance(ann.get("summary", ""), str):
        raise ValueError(f"{name}: summary — не строка; {hint}")
    groups = ann.get("groups", [])
    if not isinstance(groups, list):
        raise ValueError(f"{name}: groups — не список; {hint}")
    for i, g in enumerate(groups):
        if not isinstance(g, dict):
            raise ValueError(f"{name}: groups[{i}] (запись #{i + 1}) — не объект; {hint}")
        if not isinstance(g.get("theme", ""), str):
            raise ValueError(f"{name}: groups[{i}].theme (запись #{i + 1}) — не строка; {hint}")
        items = g.get("files", [])
        if not isinstance(items, list):
            raise ValueError(f"{name}: groups[{i}].files (запись #{i + 1}) — не список; {hint}")
        for j, item in enumerate(items):
            if not isinstance(item, dict) or not isinstance(item.get("path"), (str, type(None))):
                raise ValueError(f"{name}: groups[{i}].files[{j}] (запись #{j + 1}) — не объект файла; {hint}")
    comments = ann.get("comments", [])
    if not isinstance(comments, list):
        raise ValueError(f"{name}: comments — не список; {hint}")
    for i, c in enumerate(comments):
        if (
            not isinstance(c, dict)
            or not isinstance(c.get("path"), (str, type(None)))
            or not isinstance(c.get("line"), (int, type(None)))
            or isinstance(c.get("line"), bool)
        ):
            raise ValueError(f"{name}: comments[{i}] (запись #{i + 1}) — не объект комментария; {hint}")
        cid = c.get("id")
        # С ~ начинается запасной ключ комментария без id: явный id с ним совпал бы
        if cid is not None and (not isinstance(cid, str) or not cid or cid.startswith("~")):
            raise ValueError(f"{name}: comments[{i}].id (запись #{i + 1}) — не непустая строка без ~ в начале; {hint}")


def scattered_themes(groups):
    """Предупреждения о темах, группы которых идут не подряд: страница считает их разными темами."""
    done, last, warnings = set(), "", []
    for g in groups:
        theme = g["theme"]
        if theme and theme != last and theme in done:
            warnings.append(f"группы темы «{theme}» идут не подряд: сгруппируйте их рядом")
            done.discard(theme)
        if theme:
            done.add(theme)
        last = theme
    return warnings


def load_annotations(path, files):
    """Привязывает комментарии агента к файлам и строкам диффа; что не привязалось — в предупреждения."""
    ann = None
    warnings = []
    # Пока агент пишет новую аннотацию, страница показывает разбор без неё
    if catalog.annotations_stale(path):
        warnings.append("annotations.json от прошлого разбора — запиши аннотацию заново")
    else:
        ann = catalog.read_annotations(path)
        if ann is not None:
            check_annotations(path, ann)
    by_path = {}
    for i, f in enumerate(files):
        for p in (f["old"], f["new"]):
            if p:
                by_path.setdefault(p, i)

    reading = [i for i, f in enumerate(files) if f["category"] == "read"]
    if ann is None:
        return {
            "summary": "",
            "comments": [],
            "groups": [
                {
                    "title": "Читать",
                    "description": "",
                    "theme": "",
                    "files": [{"file": i, "role": "read", "note": ""} for i in reading],
                }
            ],
        }, warnings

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
        groups.append(
            {
                "title": g.get("title", ""),
                "description": g.get("description", ""),
                "theme": g.get("theme") or "",
                "files": entries_,
            }
        )
    warnings += scattered_themes(groups)
    lost = [i for i in reading if i not in seen]
    if lost:
        warnings.append(
            f"файлы «читать» без группы ({len(lost)}): " + ", ".join(files[i]["new"] or files[i]["old"] for i in lost)
        )
        groups.append(
            {
                "title": "Без группы",
                "description": "Агент не отнёс эти файлы ни к одной группе.",
                "theme": "",
                "files": [{"file": i, "role": "read", "note": ""} for i in lost],
            }
        )

    lines = {}
    comments = []
    ids = set()
    for c in ann.get("comments", []):
        p = c.get("path")
        i = by_path.get(p)
        if i is None:
            warnings.append(f"комментарий к файлу, которого нет в MR: {p}:{c.get('line')}")
            continue
        side = "old" if c.get("side") == "old" else "new"
        if i not in lines:
            lines[i] = side_lines(files[i]["patch"])
        line, lost = c.get("line"), False
        if line is not None and line not in lines[i][side]:
            warnings.append(f"{p}:{line} ({side}) нет в диффе — комментарий ушёл в шапку файла")
            line, lost = None, True
        cid = discussions.comment_id(c)
        if cid in ids and c.get("id") is not None:
            warnings.append(f"два комментария с id {cid} — дай каждому свой id")
        # Одинаковые комментарии старой аннотации без id различает номер повтора: предупреждать о них не о чем
        base, n = cid, 1
        while cid in ids:
            n += 1
            cid = f"{base}-{n}"
        ids.add(cid)
        comments.append({"id": cid, "file": i, "side": side, "line": line, "lost": lost, "text": c.get("text", "")})

    return {"summary": ann.get("summary", ""), "groups": groups, "comments": comments}, warnings


# Патч файла категории generated — lock-файл на сто тысяч строк — страница не рисует целиком: сверх предела
# ханки уходят, а строки файла для раскрытия контекста не отдаются. Замер: make bench
GENERATED_PATCH_LINES = 2000


def limit_generated(data):
    """Урезает патчи generated-файлов. Ханки с якорями обсуждений остаются: комментарий не теряет строку."""
    anchors = {}
    for d in data["discussions"]:
        a = d["anchor"]
        if a.get("path") is None or not a.get("start"):
            continue
        for n in range(a["start"], (a["end"] or a["start"]) + 1):
            anchors.setdefault(a["path"], []).append((a["side"], n))
    for f in data["files"]:
        if f["category"] != "generated":
            continue
        f["lines"] = []
        mine = [x for p in (f["old"], f["new"]) for x in anchors.get(p, ())]
        f["patch"], hunks, lines = trim(f["patch"], GENERATED_PATCH_LINES, mine)
        if hunks:
            f["truncated"] = {"hunks": hunks, "lines": lines}
        # Ключ — по тому, что получит страница: новый комментарий к отброшенному ханку возвращает его в патч,
        # и страница с прежним ключом оставила бы урезанный
        f["key"] = file_key({k: v for k, v in f.items() if k != "key"})


def page_data(path):
    """Данные страницы: карта, аннотация и переписка — фрагменты человека и ответы агента на них.

    Рабочее дерево правили после разбора — карта и строки нового снимка."""
    version = catalog.data_version(path)
    m = catalog.read_analysis(path)
    if any("key" not in f for f in m["files"]):
        raise ValueError("каталог разметки старой версии — запустите --prepare заново")
    ann, warnings = load_annotations(path, m["files"])
    cur = live.load(path, m.get("head"))
    data = cur or m
    # Переписка живёт в файлах каталога, а не на странице: после перезагрузки она снова на своих строках
    data["ann"], data["notes"] = live.carry(ann, catalog.read_notes(path), m, cur)
    data["analyzed"] = m.get("head")
    # Правила, по которым агент писал аннотацию, — разобранного снимка, а не живого
    data["rules"] = m.get("rules")
    data["version"] = version
    data["replies"] = catalog.read_replies(path)
    questions = live.carry_notes(catalog.read_questions(path), m, cur)
    data["discussions"] = discussions.collect(
        data["ann"], data["files"], data["notes"], data["replies"], catalog.read_resolved(path), questions
    )
    data["delivered"] = catalog.read_delivered(path)
    limit_generated(data)
    return data, warnings


def build_page(path):
    data, warnings = page_data(path)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    with open(PAGE) as f:
        template = f.read()
    parts = {"TITLE": html.escape(data["title"]), "DATA": payload}
    for name, file in EMBEDDED.items():
        with open(file) as f:
            parts[name] = f.read()
    # Один проход по шаблону: дифф самой страницы и заголовок MR несут заглушки в тексте, и вставленное
    # повторно не разбирается
    return re.sub(r"__([A-Z_]+?)__", lambda m: parts.get(m.group(1), m.group(0)), template), warnings


# Chrome на macOS не лежит в PATH: его бинарники — внутри приложений
MAC_CHROMES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)
# Команды, которые выходят, как только передали адрес браузеру: их выход не значит, что страницу закрыли
LAUNCHERS = ("xdg-open", "open")


def window_cmd(url):
    """Команда развёрнутого окна Chrome без вкладок и адресной строки, а без Chrome — браузера по умолчанию.

    Нет ни того, ни другого — печатает, что адрес открывать вручную, и возвращает None."""
    mac = sys.platform == "darwin"
    names = ("google-chrome", "chromium", "chromium-browser", *(MAC_CHROMES if mac else ()))
    chrome = next((b for b in names if shutil.which(b)), None)
    if chrome:
        return [chrome, f"--user-data-dir={CHROME_PROFILE}", *CHROME_FLAGS, f"--app={url}"]
    opener = "open" if mac else "xdg-open"
    if not shutil.which(opener):
        print(f"нет ни Chrome, ни {opener} — откройте адрес вручную")
        return None
    return [opener, url]


def open_window(cmd):
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def render_page(path, need_annotations=False):
    """Собирает страницу в памяти, печатает и возвращает предупреждения: проверка аннотации, файлов не пишет."""
    _, warnings = build_page(path)
    if need_annotations and not catalog.has_annotations(path):
        warnings.append("нет annotations.json — запиши аннотацию")
    for w in warnings:
        print(f"!!! {w}")
    return warnings
