"""Запуск git: пути без кавычек в выводе, дифф без внешних программ, ошибка — выход с сообщением."""

import subprocess
import sys

GIT = ["git", "-c", "core.quotepath=false"]
DIFF = ["diff", "--no-ext-diff", "--no-textconv"]


def git(*args, check=True, text=True):
    r = subprocess.run(GIT + list(args), capture_output=True, text=text)
    if check and r.returncode != 0:
        err = r.stderr if text else r.stderr.decode(errors="replace")
        sys.exit(f"agent-diff: git {' '.join(args)}\n{err.strip()}")
    return r


def out(*args):
    return git(*args).stdout.strip()
