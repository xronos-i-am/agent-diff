"""Карта MR: механика по разделам и файлы, которые остаётся читать."""


def stat(e, moved):
    s = f"+{e.add} −{e.dele}"
    add, dele = moved.counts(e)
    if add or dele:
        s += f"  (перенесено +{add} −{dele})"
    return s


def card_text(target, items, moved, pairs, groups, has_difft, min_lines):
    rows = []
    total_add = sum(e.add for e in items)
    total_del = sum(e.dele for e in items)
    rows.append(target.title)
    rows.append(
        f"{target.old[:10]}..{target.head[:10]} — файлов {len(items)}, +{total_add} −{total_del}, "
        f"из них перенесено +{len(moved.news)} −{len(moved.olds)}"
    )
    if not has_difft:
        rows.append("difft не найден — проверка «только форматирование» пропущена")

    def section(key, header, fmt):
        if groups[key]:
            rows.append(f"\n{header} ({len(groups[key])})")
            for e in groups[key]:
                rows.append(f"  {fmt(e)}")

    section("renamed", "ПЕРЕИМЕНОВАНЫ БЕЗ ПРАВОК — смотреть не нужно", lambda e: e.label())
    section("copied", "СКОПИРОВАНЫ БЕЗ ПРАВОК", lambda e: e.label())
    section("whitespace", "ТОЛЬКО ПРОБЕЛЫ И ПУСТЫЕ СТРОКИ", lambda e: f"{e.label()}  {stat(e, moved)}")
    section(
        "formatting",
        "ТОЛЬКО ФОРМАТИРОВАНИЕ — синтаксис не изменился (difftastic)",
        lambda e: f"{e.label()}  {stat(e, moved)}",
    )
    section(
        "moved", "ТОЛЬКО ПЕРЕНОС КОДА — все изменённые строки перенесены", lambda e: f"{e.label()}  {stat(e, moved)}"
    )

    if pairs:
        rows.append(f"\nПЕРЕНЕСЁННЫЕ БЛОКИ ({len(pairs)}), от {min_lines} строк, отступ не учитывается")
        for a, a1, a2, b, b1, b2, n in pairs:
            where = f"{b}:{b1}–{b2}" if b != a else f":{b1}–{b2}"
            rows.append(f"  {a}:{a1}–{a2} → {where}  ({n} стр.)")

    section("binary", "БИНАРНЫЕ", lambda e: e.label())
    section(
        "generated", "LOCK-ФАЙЛЫ И СГЕНЕРИРОВАННЫЕ — смотреть не нужно", lambda e: f"{e.label()}  +{e.add} −{e.dele}"
    )
    section("deleted", "УДАЛЕНЫ", lambda e: f"{e.label()}  {stat(e, moved)}")

    def read(e):
        mark = ""
        if e.status == "A":
            mark = "  [новый]"
        elif e.status in "RC":
            mark = f"  [{'переименован' if e.status == 'R' else 'скопирован'}, сходство {e.sim}%]"
        return f"{e.label()}  {stat(e, moved)}{mark}"

    section("read", "ОСТАЛЬНОЕ — читать", read)
    return "\n".join(rows) + "\n"
