"""Фидбек владельцу скилла: куда ведут кнопки страницы и сколько влезает в адрес формы.

Репозиторий, шаблон и метка живут здесь: страница получает готовые адреса из данных, а сервер сверяет
с формой длину черновика. Вторая копия этих значений во фронтенде разошлась бы с формой молча."""

from urllib.parse import urlencode

REPO = "xronos-i-am/agent-diff"
TEMPLATE = "feedback.md"
LABEL = "feedback"
# Адрес New issue длиннее — GitHub отвечает ошибкой вместо формы
MAX_URL = 4096
# Заголовок едет в том же адресе, а черновик проверяется без него: 80 знаков кириллицей в закодированном виде
# занимают 480 байт, и запаса хватает им вместе с `&title=`
TITLE_RESERVE = 512


def _url(**params):
    query = urlencode({"template": TEMPLATE, "labels": LABEL, **params})
    return f"https://github.com/{REPO}/issues/new?{query}"


def repo_url():
    """Репозиторий скилла: на него ведёт кнопка рядом с фидбеком."""
    return f"https://github.com/{REPO}"


def template_url():
    """Пустая форма фидбека: её открывает кнопка сохранённой страницы, тело человек пишет сам."""
    return _url()


def issue_url(title, body):
    """Адрес заполненной формы: по нему агент сверяет длину черновика, а человек открывает форму при отказе."""
    return _url(title=title, body=body)


def _n(value):
    """Байты в отказе — с пробелами между разрядами: цифры агент читает глазами и переносит в чат."""
    return f"{value:,}".replace(",", " ")


def check(body):
    """Отказ по длине адреса для черновика body или None: место под заголовок оставляет TITLE_RESERVE байт."""
    size = len(issue_url("", body).encode()) + TITLE_RESERVE
    if size <= MAX_URL:
        return None
    return f"ссылка {_n(size)} из {_n(MAX_URL)} байт — сократи на {_n(size - MAX_URL)}"
