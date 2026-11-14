"""Проверка JSON по схеме на stdlib: только ключевые слова, которые есть в assets/annotations.schema.json.

Незнакомое ключевое слово схемы — ValueError: схема с новым правилом без кода проверки молча ничего бы не проверяла.
tests/test_schema.py сверяет этот код с библиотекой jsonschema."""

import json
import os
import re

SCHEMA = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "assets", "annotations.schema.json")

# Ключевые слова, которые проверяются, и те, что только описывают
CHECKED = {"type", "properties", "required", "additionalProperties", "items", "enum", "pattern", "minimum"}
DESCRIBING = {"$schema", "title", "description"}

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "null": type(None),
}


def load_schema():
    with open(SCHEMA) as f:
        return json.load(f)


def kind(value):
    return {dict: "object", list: "array", str: "string", bool: "boolean", int: "integer", float: "number"}.get(
        type(value), "null" if value is None else type(value).__name__
    )


def is_type(value, name):
    # bool — подкласс int, но не число JSON
    if name == "null":
        return value is None
    # Как у JSON Schema: 2.0 — целое
    if name == "integer" and isinstance(value, float):
        return value.is_integer()
    return isinstance(value, TYPES[name]) and not (name == "integer" and isinstance(value, bool))


def errors(value, schema, path=()):
    """Нарушения value: список (путь, сообщение); путь — ключи и индексы от корня."""
    unknown = set(schema) - CHECKED - DESCRIBING
    if unknown:
        raise ValueError(f"схема: нет проверки для ключевых слов {sorted(unknown)}; добавьте её в schema.py")
    found = []
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(is_type(value, n) for n in names):
            return [(path, f"ожидался {' или '.join(names)}, а не {kind(value)}")]
    if "enum" in schema and value not in schema["enum"]:
        shown = ", ".join(json.dumps(v, ensure_ascii=False) for v in schema["enum"])
        found.append((path, f"{json.dumps(value, ensure_ascii=False)} — не из допустимых: {shown}"))
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        found.append((path, f"{json.dumps(value, ensure_ascii=False)} не подходит под шаблон {schema['pattern']}"))
    if "minimum" in schema and isinstance(value, int) and not isinstance(value, bool) and value < schema["minimum"]:
        found.append((path, f"{value} меньше {schema['minimum']}"))
    if isinstance(value, dict):
        props = schema.get("properties", {})
        found += [(path, f"нет поля {name}") for name in schema.get("required", []) if name not in value]
        if schema.get("additionalProperties") is False:
            found += [(path, f"лишнее поле {name}") for name in value if name not in props]
        for name, sub in props.items():
            if name in value:
                found += errors(value[name], sub, (*path, name))
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            found += errors(item, schema["items"], (*path, i))
    return found


def place(path):
    """Место нарушения как в аннотации: groups[0].files[1].path; корень — «корень»."""
    out = ""
    for key in path:
        out += f"[{key}]" if isinstance(key, int) else f"{'.' if out else ''}{key}"
    return out or "корень"


def validate(value):
    """Нарушения формы аннотации строками «<место>: <что не так>»."""
    return [f"{place(p)}: {msg}" for p, msg in errors(value, load_schema())]
