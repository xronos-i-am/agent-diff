"""Ядро операций разбора: состояние вкладок и ожидания, действия страницы и CLI, подсчёт событий страницы.

Модуль не знает ни HTTP, ни процессов ОС: сервер страницы — тонкий адаптер поверх ReviewSession,
а тайминги и часы приходят параметрами, поэтому тесты гоняют все действия в том же процессе."""

import contextlib
import dataclasses
import os
import threading
import time

import annotate
import catalog
import discussions
import external
import feedback
import live
from page import page_data

# Множитель всех пауз опроса ниже: тесты ставят 0 и не ждут интервалов, у человека переменной нет, и паузы как есть
POLL_SCALE = float(os.environ.get("AGENT_DIFF_POLL_SCALE", "1"))
# Срок жизни сервера после закрытия страницы: тесты ставят меньше, у человека минута
WINDOW_IDLE = float(os.environ.get("AGENT_DIFF_WINDOW_IDLE", "60"))

# Все действия сервера: страница зовёт page-, CLI — остальные; dispatch по имени в правой колонке
ACTIONS = frozenset(
    {
        "message",
        "cancel",
        "edit",
        "alive",
        "bye",
        "events",
        "open",
        "stop",
        "resolve",
        "annotate",
        "delete",
        "ask",
        "withdraw",
        "reply",
        "deliver",
        "refresh-threads",
    }
)

# Состояние страницы: подключена, была и закрылась, ещё не было
PAGE_OPEN = "open"
PAGE_CLOSED = "closed"
PAGE_NONE = "none"


@dataclasses.dataclass(frozen=True)
class Timings:
    """Интервалы разбора: значения по умолчанию учитывают AGENT_DIFF_POLL_SCALE, тесты передают свои."""

    # Вкладка шлёт alive раз в минуту: молчит три — закрыта, даже если bye не дошёл
    tab_ttl: float = 180
    # next трогает agent.alive всё время, пока ждёт сообщений, и ещё раз на выходе: замок agent.lock держится
    # всё ожидание, а пауза перезапуска 30 с сглаживает промежуток между вызовами next в синхронном режиме
    listen_grace: float = 30.0
    # Сколько POST message ждёт, пока next напечатает сообщение агенту: агент, который ждёт, получает его сразу,
    # а занятый ответом — следующим вызовом, и страница ставит сообщение в очередь
    deliver_wait: float = 10 if POLL_SCALE else 0.3
    # Без вкладок и без агента сервер ждёт меньше: комментарии со страницы всё равно некому получить
    no_agent_idle: float = 5 * 60
    # Окно, которое открыл сервер, закрыто: заново его открывает serve --reopen, а не ссылка из чата, так что ждать
    # полчаса незачем; минуты хватает на перезагрузку и на serve --reopen вслед за случайным закрытием
    window_idle: float = WINDOW_IDLE
    # Открытое сервером окно без alive считалось страницей: столько ждём загрузку, прежде чем разрешить serve --reopen
    page_connect_wait: float = 60
    # После закрытия страницы next ждёт столько, не вернулась ли она перезагрузкой: перезагрузка — не закрытие
    page_close_wait: float = 3.0 if POLL_SCALE else 0.3
    # Сколько POST events ждёт изменений, прежде чем ответить пусто:
    # висящий запрос держит поток сервера, а страница переподключается сразу, так что ждать дольше незачем
    events_wait: float = 25
    # Как часто POST events просыпается для проверки живых правок рабочего дерева (записи через сервер будят сразу)
    events_poll: float = 0.3 * POLL_SCALE
    # Сколько ждём сразу после запуска окна браузера: падение из-за прав, отсутствия дисплея или битого профиля
    # случается за доли секунды, а живое окно остаётся висеть; при POLL_SCALE=0 ждём немного на быстрый выход
    window_launch_wait: float = 1.0 if POLL_SCALE else 0.2
    # next трогает agent.alive раз в 0,5 с: чаще проверять незачем
    listen_poll: float = 0.5 * POLL_SCALE
    # Без --wait у next нет срока, когда проверить смерть сервера: is_gone спрашивают раз в столько секунд
    server_check: float = 5.0 * POLL_SCALE
    # Как часто сервер снимает рабочее дерево, пока страница ждёт событий: снимок стоит сотые доли секунды,
    # а правка агента появляется на странице с такой задержкой
    refresh_every: float = 1.5
    # Снимок большого репозитория стоит секунды CPU: пауза между снимками — не меньше REFRESH_DUTY его длительностей,
    # и сервер в простое занимает не больше 1/REFRESH_DUTY процессора
    refresh_duty: float = 20
    # Потолок паузы: один долгий снимок на холодном кэше не прячет правки рабочего дерева на минуты
    refresh_max: float = 15
    # Множитель паузы между снимками: тесты ставят 0, и events не переснимает дерево без записи через сервер
    refresh_scale: float = POLL_SCALE
    # Как часто stop смотрит, убрал ли сервер server.url
    stop_poll: float = 0.1 * POLL_SCALE
    # Как часто serve_forever смотрит, не просят ли его погаснуть: столько ждёт shutdown после stop
    shutdown_poll: float = 0.5 * POLL_SCALE


def pending_events(path, version, keys=(), journal=None):
    """Новые данные страницы, если её версия ушла от version; файл с ключом из keys идёт одним ключом."""
    if catalog.data_version(path) == version:
        return {}
    with contextlib.suppress(ValueError):
        data = page_data(path, journal=journal)
        known = set(keys)
        data["files"] = [{"key": f["key"]} if f["key"] in known else f for f in data["files"]]
        return {"data": data}
    return {}


def listening(now, alive_mtime, timings, *, active=False, pending_work=False):
    """Слушает ли агент: держит замок ожидания, ещё не завершил доставленную работу или отметился не раньше паузы.

    `active` — запущено ожидание next/serve: оно не протухает по времени. `pending_work` — в переписке
    есть доставленная работа человека: сообщение или просьба повторного разбора, которую агент ещё не
    завершил; агент «в работе», пока не ответит или не придут новые группы. Иначе действует пауза перезапуска
    listen_grace: короткий промежуток между вызовами next в синхронном режиме не делает агента «не ждёт»."""
    if active or pending_work:
        return True
    return alive_mtime is not None and now - alive_mtime <= timings.listen_grace


def should_stop(now, started, tabs, bye_at, agent, idle_limit, timings, window_closed=False, page_closed_at=0.0):
    """Пора гаснуть: вкладок нет дольше idle_limit, без агента — дольше no_agent_idle,
    а когда закрыты все окна или страница, которую открыл сервер, — дольше window_idle.

    started — когда сервер запущен или последний раз открыл окно, tabs — когда каждая вкладка последний раз
    слала alive, bye_at — когда последняя попрощалась, page_closed_at — когда страница стала закрытой."""
    present = max([started, bye_at, page_closed_at] + [t + timings.tab_ttl for t in tabs.values()])
    limit = idle_limit if agent else min(idle_limit, timings.no_agent_idle)
    closed = window_closed or page_closed_at > 0
    return now - present > (min(limit, timings.window_idle) if closed else limit)


class ReviewSession:
    """Состояние одного разбора и все действия над ним: страница и CLI зовут их через dispatch.

    Доменные ошибки — ValueError (в том числе annotate.AnnotateError) и OSError: HTTP-коды ставит адаптер.
    refresh_fn снимает рабочее дерево, open_window_fn(url) открывает окно, on_stop гасит сервер."""

    def __init__(
        self,
        path,
        *,
        journal=None,
        timings=None,
        refresh_fn=None,
        open_window_fn=None,
        on_stop=None,
        clock=time.time,
        idle_limit=None,
        external_runner=None,
    ):
        self.path = path
        self.timings = timings if timings is not None else Timings()
        self.journal = journal if journal is not None else catalog.Journal(path)
        self.clock = clock
        self.idle_limit = idle_limit if idle_limit is not None else 30 * 60
        self.url = ""
        self._refresh_fn = refresh_fn if refresh_fn is not None else lambda: live.refresh(path)
        self._external_runner = external_runner
        self.open_window_fn = open_window_fn
        self._on_stop = on_stop
        self.cond = threading.Condition()
        # Вкладки, их последнее alive и замок вокруг состояния окна: сервер читает их фоновым потоком
        self.lock = threading.Lock()
        self.tabs = {}
        self.started = self.clock()
        self.opened_at = 0.0
        self.bye_at = 0.0
        # Страница была подключена, а потом закрылась: окно само не возвращается, сервер гаснет через window_idle
        self.page_seen = False
        self.page_open = False
        self.page_closed_at = 0.0
        self.refreshed = 0.0
        self.refresh_error = None
        self.refresh_cost = 0.0
        self.stopped = False
        self._refreshing = threading.Lock()

    def notify(self):
        with self.cond:
            self.cond.notify_all()

    def refresh(self, force=False):
        """Снимает рабочее дерево, если с прошлого раза прошло refresh_every: новый снимок — новые данные страницы."""
        if not force and self.clock() - self.refreshed < self.timings.refresh_scale * min(
            self.timings.refresh_max, max(self.timings.refresh_every, self.timings.refresh_duty * self.refresh_cost)
        ):
            return
        if not self._refreshing.acquire(blocking=force):
            return
        began = self.clock()
        try:
            changed = self._refresh_fn()
            self.refresh_error = None
            if changed:
                self.notify()
        except Exception as e:  # noqa: BLE001 — любой сбой обновления агент видит текстом, а сервер живёт дальше
            # Ошибка повторяется на каждом снимке: агенту хватает её первого раза
            if str(e) != self.refresh_error:
                self.refresh_error = str(e)
                print(f"agent-diff: правки рабочего дерева не показаны: {e}", flush=True)
        finally:
            self.refreshed = self.clock()
            self.refresh_cost = self.refreshed - began
            self._refreshing.release()

    def agent_listening(self):
        mtime = catalog.alive_at(self.path)
        # agent.alive от прошлого разбора в том же каталоге не значит, что этого сервера кто-то ждёт
        if mtime is not None and mtime < self.started:
            mtime = None
        return listening(
            self.clock(),
            mtime,
            self.timings,
            active=catalog.listener_active(self.path),
            pending_work=self.journal.has_pending_work(),
        )

    def _page_state_locked(self, now):
        if any(now - t <= self.timings.tab_ttl for t in self.tabs.values()):
            return PAGE_OPEN, 0.0
        # Окно только что открыто, а alive ещё не дошёл: это загрузка страницы, а не повод открыть второе окно
        if self.page_open and self.page_seen and not self.tabs:
            deadline = max(self.opened_at, self.started) + self.timings.page_connect_wait
            return (PAGE_OPEN, 0.0) if now <= deadline else (PAGE_CLOSED, deadline)
        if self.tabs and self.page_seen:
            return PAGE_CLOSED, max(self.page_closed_at, max(self.tabs.values()) + self.timings.tab_ttl)
        if self.page_seen:
            return PAGE_CLOSED, max(self.page_closed_at, self.bye_at)
        return PAGE_NONE, 0.0

    def page_state(self):
        """Состояние страницы и когда она закрылась: живые вкладки, тишина дольше tab_ttl или bye.

        Открытое сервером окно без alive считается загружающейся страницей page_connect_wait:
        повторное serve за это время второго окна не откроет. Падение браузера без bye видно
        по исчезнувшим сигналам вкладки."""
        now = self.clock()
        with self.lock:
            return self._page_state_locked(now)

    def should_stop(self, window_closed=False):
        """Пора гаснуть: считает по вкладкам, окну и агенту; сторожа процесса зовут это из idle.

        Закрытая страница пишет маркер page.closed, даже если процесс окна не удалось отследить."""
        now = self.clock()
        with self.lock:
            state, closed_at = self._page_state_locked(now)
            if state == PAGE_CLOSED and not catalog.page_closed(self.path):
                catalog.mark_page_closed(self.path)
            tabs = dict(self.tabs)
            started = max(self.started, self.opened_at)
            bye_at = self.bye_at
        return should_stop(
            now,
            started,
            tabs,
            bye_at,
            self.agent_listening(),
            self.idle_limit,
            self.timings,
            window_closed or state == PAGE_CLOSED,
            closed_at,
        )

    def _page_connected_locked(self, opened=False):
        if opened:
            self.opened_at = self.clock()
            # Вкладки прежнего окна уже молчат: новое окно и его alive начинают список заново
            self.tabs.clear()
        self.page_seen = True
        self.page_open = True
        self.page_closed_at = 0.0
        catalog.clear_page_closed(self.path)

    def page_connected(self, opened=False):
        """Страница подключилась: окно открыто или вкладка прислала alive; маркер закрытия снимается."""
        with self.lock:
            self._page_connected_locked(opened=opened)

    def mark_window_opened(self):
        self.page_connected(opened=True)

    def mark_stopped(self):
        self.stopped = True

    def dispatch(self, action, body):
        """Выполняет действие по имени: page- и CLI-запросы идут одной таблицей, а не обработчиком на действие."""
        if action not in ACTIONS:
            raise ValueError(f"нет такого действия: {action}")
        return getattr(self, action.replace("-", "_"))(body)

    def message_number(self, body):
        """Положительное целое из запроса; иначе ValueError."""
        message_id = body.get("id")
        if not discussions.is_pos_int(message_id):
            raise ValueError("нет номера сообщения")
        return message_id

    def thread_key(self, body):
        """id треда: целый номер корневого сообщения или внешний id импортированного треда."""
        return discussions.parse_thread_key(body.get("id"))

    def alive(self, body):
        with self.lock:
            self.tabs[str(body.get("tab"))] = self.clock()
            # Перезагрузка закрытой страницы — не закрытие: маркер снимается её первым alive под тем же замком
            self._page_connected_locked()
        return {"listening": self.agent_listening(), "delivered": self.journal.delivered}

    def events(self, body):
        """Long-poll: запись через сервер будит через Condition мгновенно; периодически проверяет живое дерево."""
        version = str(body.get("version"))
        keys = body.get("keys") or ()
        deadline = self.clock() + self.timings.events_wait
        while True:
            self.refresh()
            events = pending_events(self.path, version, keys, journal=self.journal)
            if events or self.clock() >= deadline:
                return events
            wait_for = min(max(0.05, self.timings.events_poll), max(0.0, deadline - self.clock()))
            with self.cond:
                if catalog.data_version(self.path) == version:
                    self.cond.wait(timeout=wait_for)

    def bye(self, body):
        with self.lock:
            tab = str(body.get("tab"))
            known = tab in self.tabs
            self.tabs.pop(tab, None)
            self.bye_at = self.clock()
            # Закрытие последней вкладки: bye неизвестной вкладки — старое окно, а не новое закрытие
            last = known and not self.tabs
            if last:
                self.page_seen = True
                self.page_open = False
                self.page_closed_at = self.bye_at
                # Последняя вкладка попрощалась: перезагрузка снимет маркер своим alive, а сервер погаснет через window_idle
                catalog.mark_page_closed(self.path)
        return {}

    def stop(self, body):
        """Помечает сессию погашенной; процесс останавливает сервер после ответа странице через shutdown()."""
        self.mark_stopped()
        return {}

    def shutdown(self):
        """Гасит сервер: подписчик on_stop останавливает процесс, а in-process клиент видит stopped."""
        if self._on_stop is not None:
            self._on_stop()

    def open(self, body):
        """Просит адаптер открыть окно страницы; браузера нет — opened=False без ошибки.

        Пока страница подключена, окно не открывается: повторный serve или serve --reopen возвращает already.
        Автоматический serve (auto=True) не переоткрывает уже закрытую страницу."""
        state = self.page_state()[0]
        if state == PAGE_OPEN:
            return {"opened": False, "already": True}
        if body.get("auto") and state == PAGE_CLOSED:
            return {"opened": False, "page_closed": True}
        if self.open_window_fn is None:
            return {"opened": False}
        ok, err = self.open_window_fn(self.url)
        if ok:
            self.mark_window_opened()
            return {"opened": True}
        if err is None:
            return {"opened": False}
        return {"opened": False, "error": err, "log": catalog.log_file(self.path)}

    def resolve(self, body):
        catalog.set_status(self.path, self.thread_key(body), body.get("status"))
        self.notify()
        return {}

    def refresh_threads(self, body):
        res = external.refresh_threads(self.path, runner=self._external_runner)
        self.notify()
        return res

    def message(self, body):
        record = self.journal.add_human_message(body)
        if body.get("kind") == discussions.REANALYZE:
            # «Заново» сразу снимает свежий снимок рабочего дерева, не дожидаясь фонового интервала
            self.refresh(force=True)
        self.notify()
        # Ответ ждёт next: страница сразу видит, получил ли агент сообщение
        deadline = self.clock() + self.timings.deliver_wait
        with self.cond:
            while self.journal.delivered < record["id"]:
                left = deadline - self.clock()
                if left <= 0:
                    break
                self.cond.wait(timeout=left)
        return {"id": record["id"], "delivered": self.journal.delivered >= record["id"]}

    def cancel(self, body):
        self.journal.cancel_human_message(self.message_number(body))
        self.notify()
        return {}

    def edit(self, body):
        self.journal.edit_human_message(self.message_number(body), body.get("text"))
        self.notify()
        return {}

    def deliver(self, body):
        self.journal.mark_delivered(self.message_number(body))
        self.notify()
        return {"delivered": self.journal.delivered}

    def annotate(self, body):
        m = catalog.read_analysis(self.path)
        res = self.journal.transact(lambda journal: annotate.plan(journal, body.get("ops"), m["files"], m.get("head")))
        self.notify()
        return res

    def delete(self, body):
        mid = self.message_number(body)
        self.journal.delete_message(mid)
        self.notify()
        return {"deleted": mid}

    def ask(self, body):
        m = catalog.read_analysis(self.path)
        shown = live.load(self.path, m.get("head")) or m
        file = body.get("path")
        place = (
            None
            if file is None
            else annotate.ask_anchor(shown["files"], shown.get("head"), file, body.get("side"), body.get("line"))
        )
        record = self.journal.add_question(body.get("text"), place)
        self.notify()
        return {"id": record["id"], "text": record["text"]}

    def withdraw(self, body):
        mid = self.message_number(body)
        self.journal.withdraw_question(mid)
        self.notify()
        return {"question": mid}

    def reply(self, body):
        target_id = self.message_number(body)
        text = body.get("text")
        # Ответ в треде фидбека сначала проходит проверку текста: записывать его в журнал не нужно
        target = self.journal.message(target_id)
        if (
            target is not None
            and not self.journal.is_hidden(target_id)
            and discussions.feedback_root(target, self.journal.snapshot_messages())
        ):
            problem = feedback.check(text or "")
            if problem:
                raise ValueError(problem)
        record = self.journal.add_reply(target_id, text)
        # Ответ агента приходит вместе со свежим Снимком рабочего дерева: правка, сделанная агентом перед
        # ответом, не ждёт фонового интервала. Ответ уже в журнале, и сбой git его не теряет
        self.refresh(force=True)
        self.notify()
        return {"id": record["id"], "replied": target_id}
