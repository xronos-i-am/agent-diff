"""Запуск git в каталоге root: пути без кавычек в выводе, дифф без внешних программ и с префиксами a/ и b/
при любых настройках человека, ошибка — исключение GitError."""

import subprocess

GIT = ["git", "-c", "core.quotepath=false"]
DIFF = ["diff", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/"]


class GitError(Exception):
    """Git не выполнил команду или цель разбора не разрешается в ревизии: текст — для человека, без
    префикса agent-diff. Выход с сообщением — в main, а сервер страницы пишет его в лог и работает дальше."""


def decode(data):
    """Вывод git как текст. Файл не обязан быть в UTF-8, а одиночный \\r — часть строки: перевод его в \\n
    разорвал бы строку ханка и сбил счётчики заголовка @@."""
    return data.decode(errors="replace").replace("\r\n", "\n")


def git(root, *args, check=True, text=True, env=None):
    r = subprocess.run([*GIT, "-C", root, *args], capture_output=True, env=env)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)}\n{decode(r.stderr).strip()}")
    if text:
        r.stdout, r.stderr = decode(r.stdout), decode(r.stderr)
    return r


def out(root, *args):
    return git(root, *args).stdout.strip()
