"""Команда agent-diff из пакета: колесо кладёт скрипты скилла и assets рядом с этим файлом с той же
раскладкой, что в скилле, поэтому скрипт запускается как есть и сам находит модули и шаблон."""

import os
import runpy
import sys

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")


def main():
    # Модули скрипта — page, patch, live — не ставятся верхним уровнем site-packages, а видны только ему
    sys.path.insert(0, SCRIPTS)
    sys.argv[0] = "agent-diff"
    runpy.run_path(os.path.join(SCRIPTS, "agent-diff"), run_name="__main__")
