"""Запуск git: пути без кавычек в выводе, дифф без внешних программ и с префиксами a/ и b/ при любых
настройках человека, ошибка — выход с сообщением."""

import subprocess
import sys

GIT = ["git", "-c", "core.quotepath=false"]
DIFF = ["diff", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/"]


def git(*args, check=True, text=True, env=None):
    r = subprocess.run(GIT + list(args), capture_output=True, text=text, env=env)
    if check and r.returncode != 0:
        err = r.stderr if text else r.stderr.decode(errors="replace")
        sys.exit(f"agent-diff: git {' '.join(args)}\n{err.strip()}")
    return r


def out(*args):
    return git(*args).stdout.strip()
