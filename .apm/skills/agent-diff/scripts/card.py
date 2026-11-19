"""Карта MR: механика по разделам и файлы, которые остаётся читать."""


def stat(e, moved):
    s = f"+{e.add} −{e.dele}"
    add, dele = moved.counts(e)
    if add or dele:
        s += f"  (перенесено +{add} −{dele})"
    return s


def card_text(target, items, moved, groups):
    rows = []
    total_add = sum(e.add for e in items)
    total_del = sum(e.dele for e in items)
    rows.append(target.title)
    rows.append(f"диапазон: {target.span}")
    rows.append(
        f"{target.old[:10]}..{target.head[:10]} — файлов {len(items)}, +{total_add} −{total_del}, "
        f"из них перенесено +{len(moved.news)} −{len(moved.olds)}"
    )

    def section(key, header, fmt):
        if groups[key]:
            rows.append(f"\n{header} ({len(groups[key])})")
            for e in groups[key]:
                rows.append(f"  {fmt(e)}")

    section("renamed", "ПЕРЕИМЕНОВАНЫ — смотреть не нужно", lambda e: e.label())
    section("nocontent", "БЕЗ СОДЕРЖИМОГО — смотреть не нужно", lambda e: f"{e.label()}  [{e.detail}]")

    section("binary", "БИНАРНЫЕ", lambda e: e.label())

    def generated(e):
        return f"{e.label()}  +{e.add} −{e.dele}" + (f"  [{e.detail}]" if e.detail else "")

    section("generated", "СГЕНЕРИРОВАННЫЕ — смотреть не нужно", generated)
    section("deleted", "УДАЛЕНЫ", lambda e: f"{e.label()}  {stat(e, moved)}")

    def read(e):
        mark = ""
        if e.status == "A":
            mark = "  [новый]"
        elif e.status == "R":
            mark = f"  [переименован, сходство {e.sim}%]"
        return f"{e.label()}  {stat(e, moved)}{mark}"

    section("read", "ОСТАЛЬНОЕ — читать", read)
    return "\n".join(rows) + "\n"
