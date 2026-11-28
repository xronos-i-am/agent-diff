"""Страница MR: аннотация агента из журнала, привязанная к диффу, в шаблоне assets/page.html."""

import html
import json
import os
import re
import shutil
import subprocess
import sys

import catalog
import discussions
import feedback
import live
from analysis import file_key
from patch import trim

PAGE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "assets", "page.html")
# Карта CDN собирается из frontend/ и встаёт в шаблон: импорты — в import map, стили — в <link>
CDN_MAP = os.path.join(os.path.dirname(PAGE), "importmap.json")
# Код страницы собирается из frontend/ и встаёт в шаблон вместо заглушки
EMBEDDED = {
    name: os.path.join(os.path.dirname(PAGE), file)
    for name, file in (
        ("PAGE_JS", "page.js"),
        ("PAGE_CSS", "page.css"),
    )
}
# Названия разделов тредов на странице: их отдаёт сервер, а не держит в коде страница
SECTION_TITLES = {"general": "Общие", "group": "Группы", "out": "Вне диффа"}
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


def load_groups(journal, files):
    """Привязывает снимок групп из журнала к файлам разбора; нераспределённые файлы «читать» уходят в «Без группы»."""
    by_path = {}
    for i, f in enumerate(files):
        for p in (f["old"], f["new"]):
            if p:
                by_path.setdefault(p, i)

    reading = [i for i, f in enumerate(files) if f["category"] == "read"]
    if journal.groups is None:
        return [
            {
                "title": "Читать",
                "description": "",
                "theme": "",
                "placeholder": False,
                "files": [{"file": i, "role": "read", "note": ""} for i in reading],
            }
        ]

    seen, groups = set(), []
    for g in journal.groups:
        entries_ = []
        for item in g.get("files", []):
            i = by_path.get(item.get("path"))
            if i is not None and i not in seen:
                seen.add(i)
                entries_.append({"file": i, "role": item.get("role", "read"), "note": item.get("note", "")})
        did = g.get("description_id")
        desc = ""
        if did is not None and not journal.is_deleted(did):
            desc = journal.messages[did]["text"]
        else:
            did = None
        group_entry = {
            "title": g.get("title", ""),
            "description": desc,
            "theme": g.get("theme") or "",
            "placeholder": False,
            "files": entries_,
        }
        if did is not None:
            group_entry["description_id"] = did
        groups.append(group_entry)

    lost = [i for i in reading if i not in seen]
    if lost:
        groups.append(
            {
                "title": "Без группы",
                "description": "Агент не отнёс эти файлы ни к одной группе.",
                "theme": "",
                "placeholder": True,
                "files": [{"file": i, "role": "read", "note": ""} for i in lost],
            }
        )
    return groups


# Патч файла категории generated — lock-файл на сто тысяч строк — страница не рисует целиком: сверх предела
# ханки уходят, а строки файла для раскрытия контекста не отдаются. Замер: make bench
GENERATED_PATCH_LINES = 2000


def limit_generated(data):
    """Урезает патчи generated-файлов. Ханки с якорями тредов остаются: комментарий не теряет строку."""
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


def page_data(path, journal=None):
    """Данные страницы: карта, аннотация и переписка из единого журнала.

    Рабочее дерево правили после разбора — карта и строки нового снимка."""
    version = catalog.data_version(path)
    m = catalog.read_analysis(path)
    if any("key" not in f for f in m["files"]):
        raise ValueError("каталог разметки старой версии — запустите --prepare заново")
    j = journal if journal is not None else catalog.load_journal(path)
    groups = load_groups(j, m["files"])
    cur = live.load(path, m.get("head"))
    data = cur or m
    # Корень репозитория нужен серверу для gh/glab, а странице и сохранённой копии — нет
    data.pop("root", None)
    carried_groups = live.carry_groups(groups, m, cur)
    summary = j.active_summary()
    data["ann"] = {"summary": summary["text"] if summary else "", "groups": carried_groups}
    anchored = [
        msg
        for msg in j.active_messages()
        if msg.get("origin") in ("annotation", "agent_question", "human_question") and msg.get("path") is not None
    ]
    carried = {c["id"]: c for c in live.carry_messages(anchored, m, cur)}
    data["analyzed"] = m.get("head")
    # Правила, по которым агент писал аннотацию, — разобранного снимка, а не живого; человеку — путь с `~`
    data["rules"] = (m.get("rules") or {}).get("display")
    data["titles"] = SECTION_TITLES
    # Адрес формы фидбека отдаёт сервер: во фронтенде своей копии репозитория и шаблона нет
    data["feedback"] = feedback.template_url()
    data["version"] = version
    data["discussions"] = discussions.collect(
        j, carried_groups, catalog.read_resolved(path), carried, catalog.read_threads(path)
    )
    data["delivered"] = j.delivered
    limit_generated(data)
    return data


def cdn_parts():
    """Импорты для import map и теги стилей: обе части берутся из одной карты CDN."""
    with open(CDN_MAP) as f:
        cdn = json.load(f)
    styles = "".join(
        '<link rel="stylesheet" href="{}"{}>'.format(
            html.escape(item["href"]),
            f' media="{html.escape(item["media"])}"' if item.get("media") else "",
        )
        for item in cdn.get("styles", [])
    )
    return {
        "IMPORT_MAP": json.dumps({"imports": cdn["imports"]}, ensure_ascii=False),
        "CDN_STYLES": styles,
    }


def build_page(path, journal=None):
    data = page_data(path, journal=journal)
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    with open(PAGE) as f:
        template = f.read()
    parts = {"TITLE": html.escape(data["title"]), "DATA": payload, **cdn_parts()}
    for name, file in EMBEDDED.items():
        with open(file) as f:
            parts[name] = f.read()
    # Один проход по шаблону: дифф самой страницы и заголовок MR несут заглушки в тексте, и вставленное
    # повторно не разбирается
    return re.sub(r"__([A-Z_]+?)__", lambda m: parts.get(m.group(1), m.group(0)), template)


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


def open_window(cmd, log=None):
    err = sys.stderr if log is None else log
    return subprocess.Popen(cmd, stdout=err, stderr=err, start_new_session=True)
