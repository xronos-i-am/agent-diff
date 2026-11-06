"""Карта MR: механика по разделам и файлы, которые остаётся читать."""


def stat(e):
    s = f"+{e.add} −{e.dele}"
    if e.moved_add or e.moved_del:
        s += f"  (перенесено +{e.moved_add} −{e.moved_del})"
    return s


def card_text(title, old, head, items, olds, news, pairs, groups, has_difft, min_lines):
    rows = []
    total_add = sum(e.add for e in items)
    total_del = sum(e.dele for e in items)
    rows.append(title)
    rows.append(f"{old[:10]}..{head[:10]} — файлов {len(items)}, +{total_add} −{total_del}, "
                f"из них перенесено +{len(news)} −{len(olds)}")
    if not has_difft:
        rows.append("difft не найден — проверка «только форматирование» пропущена")

    def section(key, header, fmt):
        if groups[key]:
            rows.append(f"\n{header} ({len(groups[key])})")
            for e in groups[key]:
                rows.append(f"  {fmt(e)}")

    section("renamed", "ПЕРЕИМЕНОВАНЫ БЕЗ ПРАВОК — смотреть не нужно", lambda e: e.label())
    section("copied", "СКОПИРОВАНЫ БЕЗ ПРАВОК", lambda e: e.label())
    section("whitespace", "ТОЛЬКО ПРОБЕЛЫ И ПУСТЫЕ СТРОКИ", lambda e: f"{e.label()}  {stat(e)}")
    section("formatting", "ТОЛЬКО ФОРМАТИРОВАНИЕ — синтаксис не изменился (difftastic)",
            lambda e: f"{e.label()}  {stat(e)}")
    section("moved", "ТОЛЬКО ПЕРЕНОС КОДА — все изменённые строки перенесены",
            lambda e: f"{e.label()}  {stat(e)}")

    if pairs:
        rows.append(f"\nПЕРЕНЕСЁННЫЕ БЛОКИ ({len(pairs)}), от {min_lines} строк, отступ не учитывается")
        for a, a1, a2, b, b1, b2, n in pairs:
            where = f"{b}:{b1}–{b2}" if b != a else f":{b1}–{b2}"
            rows.append(f"  {a}:{a1}–{a2} → {where}  ({n} стр.)")

    section("binary", "БИНАРНЫЕ", lambda e: e.label())
    section("deleted", "УДАЛЕНЫ", lambda e: f"{e.label()}  {stat(e)}")

    def read(e):
        mark = ""
        if e.status == "A":
            mark = "  [новый]"
        elif e.status in "RC":
            mark = f"  [{'переименован' if e.status == 'R' else 'скопирован'}, сходство {e.sim}%]"
        return f"{e.label()}  {stat(e)}{mark}"

    section("read", "ОСТАЛЬНОЕ — читать", read)
    return "\n".join(rows) + "\n"
