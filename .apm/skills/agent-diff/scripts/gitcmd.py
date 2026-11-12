"""Запуск git в каталоге root: пути без кавычек в выводе, дифф без внешних программ и с префиксами a/ и b/
при любых настройках человека, ошибка — исключение GitError."""

import subprocess

GIT = ["git", "-c", "core.quotepath=false"]
DIFF = ["diff", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/", "--submodule=short"]
# Коды выхода команды: 0 — успех, 1 — изменений нет / предупреждения --render,
# 2 — ошибка аргументов, 3 — ошибка окружения или инструмента, 4 — ошибка git или данных
OK, NOTHING, USAGE, ENV, DATA = 0, 1, 2, 3, 4


class GitError(Exception):
    """Git не выполнил команду или цель разбора не разрешается в ревизии: текст — для человека, без
    префикса agent-diff. Выход с сообщением — в main, а сервер страницы пишет его в лог и работает дальше."""

    def __init__(self, message, code=DATA):
        super().__init__(message)
        self.code = code


def decode(data):
    """Вывод git как текст. Файл не обязан быть в UTF-8, а одиночный \\r — часть строки: перевод его в \\n
    разорвал бы строку ханка и сбил счётчики заголовка @@."""
    return data.decode(errors="replace").replace("\r\n", "\n")


def git(root, *args, check=True, text=True, env=None):
    r = subprocess.run([*GIT, "-C", root, *args], capture_output=True, env=env, check=False)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)}\n{decode(r.stderr).strip()}")
    if text:
        r.stdout, r.stderr = decode(r.stdout), decode(r.stderr)
    return r


def out(root, *args):
    return git(root, *args).stdout.strip()


def repo_root(path="."):
    r = git(path, "rev-parse", "--show-toplevel", check=False)
    if r.returncode != 0:
        raise GitError("не git-репозиторий; запустите внутри репозитория")
    return r.stdout.strip()
