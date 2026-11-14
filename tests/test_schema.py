"""Схема annotations.json: шаблон и фикстуры проходят её, а свой валидатор на stdlib даёт тот же результат, что jsonschema."""

import copy
import json
import os
import re
import sys
import unittest

sys.dont_write_bytecode = True
SKILL = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff")
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import schema

try:
    import jsonschema
except ImportError as e:
    raise ImportError(
        "нужна библиотека jsonschema из dev-группы pyproject.toml: запускайте make test или uv run --only-group dev ..."
    ) from e


def template():
    """Шаблон скилла с числами вместо подсказок номеров строк: подсказка в угловых скобках — не JSON."""
    with open(os.path.join(SKILL, "assets", "annotations.json")) as f:
        return json.loads(re.sub(r'("line": )<[^>]*>', r"\g<1>1", f.read()))


GOOD = template()
FILE_LEVEL = copy.deepcopy(GOOD)
FILE_LEVEL["comments"][0]["line"] = None
NO_OPTIONAL = {"summary": "", "groups": [{"title": "g", "files": [{"path": "a"}]}]}


def broken(change):
    ann = copy.deepcopy(GOOD)
    change(ann)
    return ann


WHOLE_FLOAT = broken(lambda a: a["comments"][0].update(line=2.0))
BAD = {
    "root is a list": [],
    "summary is a number": broken(lambda a: a.update(summary=1)),
    "no groups": {"summary": ""},
    "groups is a string": broken(lambda a: a.update(groups="x")),
    "group is a number": broken(lambda a: a.update(groups=[1])),
    "group without title": broken(lambda a: a["groups"][0].pop("title")),
    "theme is a number": broken(lambda a: a["groups"][0].update(theme=5)),
    "role outside enum": broken(lambda a: a["groups"][0]["files"][0].update(role="other")),
    "file without path": broken(lambda a: a["groups"][0]["files"][0].pop("path")),
    "file is a number": broken(lambda a: a["groups"][0].update(files=[1])),
    "side outside enum": broken(lambda a: a["comments"][0].update(side="left")),
    "id starts with tilde": broken(lambda a: a["comments"][0].update(id="~abc")),
    "empty id": broken(lambda a: a["comments"][0].update(id="")),
    "line is a string": broken(lambda a: a["comments"][0].update(line="3")),
    "line is a fraction": broken(lambda a: a["comments"][0].update(line=2.5)),
    "line is a bool": broken(lambda a: a["comments"][0].update(line=True)),
    "line below one": broken(lambda a: a["comments"][0].update(line=0)),
    "comment without text": broken(lambda a: a["comments"][0].pop("text")),
    "unknown field": broken(lambda a: a.update(extra=1)),
    "unknown comment field": broken(lambda a: a["comments"][0].update(file=0)),
    "several at once": broken(lambda a: (a.update(summary=1), a["comments"][0].update(side="x", line=0))),
}


def mine(ann):
    return schema.errors(ann, schema.load_schema())


def library(ann):
    return jsonschema.Draft202012Validator(schema.load_schema()).iter_errors(ann)


class Agreement(unittest.TestCase):
    """Свой валидатор и jsonschema согласны: верна ли аннотация и где нарушения."""

    def agree(self, ann):
        ours = mine(ann)
        theirs = list(library(ann))
        self.assertEqual(bool(ours), bool(theirs), (ours, [e.message for e in theirs]))
        self.assertEqual({p for p, _ in ours}, {tuple(e.absolute_path) for e in theirs})

    def test_good_annotations(self):
        for ann in (GOOD, FILE_LEVEL, WHOLE_FLOAT, NO_OPTIONAL):
            self.assertEqual(mine(ann), [])
            self.agree(ann)

    def test_bad_annotations(self):
        for name, ann in BAD.items():
            with self.subTest(name):
                self.assertTrue(mine(ann))
                self.agree(ann)

    def test_schema_is_valid_schema(self):
        jsonschema.Draft202012Validator.check_schema(schema.load_schema())


class Messages(unittest.TestCase):
    def test_lines_are_place_and_reason(self):
        lines = schema.validate(BAD["several at once"])
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("summary: "), lines)
        self.assertTrue(any(line.startswith("comments[0].side: ") for line in lines), lines)
        self.assertTrue(any(line.startswith("comments[0].line: ") for line in lines), lines)

    def test_root_place(self):
        self.assertEqual(schema.validate([]), ["корень: ожидался object, а не array"])

    def test_unknown_keyword_in_schema_fails(self):
        with self.assertRaises(ValueError) as e:
            schema.errors({}, {"type": "object", "minProperties": 1})
        self.assertIn("minProperties", str(e.exception))


if __name__ == "__main__":
    unittest.main()
