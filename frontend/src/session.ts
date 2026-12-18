// Контроллер «страница ↔ сервер» без DOM: long-poll обновлений, heartbeat доставки и серверные операции
// Переписки поверх talk.ts. Транспорт и таймеры не его: post приходит снаружи (fetch в браузере, заглушка
// в тестах node), а изменения он называет подпиской, чтобы страница только перерисовала их.
import {
  createTalk,
  type ReaskState,
  type ReplySelection,
  type Selection,
  type SentResult,
  type TalkApi,
  type Thread,
} from './talk.ts';
import {filePath} from './toc.ts';
import type {DiscussionAction, DiscussionKind, DiscussionStatus, MessageImage, PageData} from './types.ts';

const AGENT_OFF = 'Агент сейчас не ждёт сообщений: написанное сохранится и дойдёт, когда он вернётся';
// Текст сообщения кнопки «В PR/MR»: действие несёт поле action, а текст остаётся сообщением для человека
const TO_REVIEW_TEXT = 'Отправить итог треда в PR/MR.';
// Текст сообщения кнопки «Создать issue» в треде фидбека: действие тоже в action
const TO_ISSUE_TEXT = 'Создать issue из черновика.';

// Живой режим: пока агент не ждёт или есть недоставленное — чаще, иначе раз в минуту
const HEARTBEAT_FAST_MS = 5000;
const HEARTBEAT_SLOW_MS = 60000;
const RETRY_MS = 5000;

export type Post = (action: string, body: unknown, extra?: RequestInit) => Promise<unknown>;

// Куда идёт сообщение: выделение страницы или ответ в тред; текст и вид добавляет операция
export type MessageDraft = Selection & Pick<ReplySelection, 'thread' | 'external_id' | 'context'>;

export interface SessionOptions {
  initialData: PageData;
  // Транспорт: в браузере postJson, в тестах — in-memory заглушка
  post: Post;
  // Открытая форма ввода: новые данные ждут её закрытия, иначе набранное исчезнет из-под человека
  isAskOpen: () => boolean;
  // Перед подменой данных: страница запоминает позицию чтения и пересчитывает раскрытые файлы
  onBeforeRebuild: (next: PageData) => void;
  onChange: () => void;
  onToast: (msg: string) => void;
  // Видна ли вкладка: тост о завершённом разборе ждёт возвращения скрытой вкладки
  isVisible?: () => boolean;
}

export interface SessionApi {
  readonly talk: TalkApi;
  // Последние применённые данные страницы
  readonly data: PageData;
  readonly agentOff: string | null;
  // Был ли уже ответ alive: до него состояние канала неизвестно, и бейдж не показывается
  readonly agentKnown: boolean;
  readonly refreshingThreads: boolean;
  readonly reask: ReaskState | null;
  // Живой режим: heartbeat и long-poll; DOM-события pagehide/pageshow зовут bye/resume из страницы
  start(): void;
  dispose(): void;
  bye(): void;
  resume(): void;
  // Новые данные страницы: при открытом поповере они ждут flushPending
  applyData(next: PageData, opts?: {defer?: boolean}): void;
  flushPending(): void;
  // Тост «Разбор обновлён», отложенный скрытой вкладкой: страница зовёт его при возвращении
  flushPendingToast(): void;
  scheduleHeartbeat(delayMs?: number): void;
  sendMessage(picked: MessageDraft, text: string, images: MessageImage[]): Promise<void>;
  // Корень нового треда фидбека — по нему страница открывает «Общие»; null — отправка не прошла
  sendFeedback(text: string, images: MessageImage[], action?: DiscussionAction): Promise<number | null>;
  editMessage(message: number, text: string): Promise<void>;
  cancelMessage(message: number): Promise<void>;
  setStatus(key: number, status: DiscussionStatus): Promise<void>;
  toReview(key: number): Promise<void>;
  toIssue(key: number): Promise<void>;
  reanalyze(): Promise<void>;
  refreshThreads(): Promise<void>;
}

export function createSession(opts: SessionOptions): SessionApi {
  const {post, isAskOpen, onBeforeRebuild, onChange, onToast} = opts;
  const isVisible = opts.isVisible ?? (() => true);
  const talk = createTalk(opts.initialData);
  let data = opts.initialData;
  let agentOff: string | null = null;
  // Первый ответ alive только задаёт состояние: тост — про переход «слушал → перестал», не про загрузку
  let aliveAnswered = false;
  let refreshingThreads = false;
  let pendingData: PageData | null = null;
  // Тост о готовом повторном анализе, отложенный скрытой вкладкой до её возвращения
  let pendingReaskToast = false;
  let version = opts.initialData.version;
  const tabId = Math.random().toString(36).slice(2);
  let heartbeatTimer: ReturnType<typeof setTimeout> | undefined;
  let started = false;
  let disposed = false;
  // Поколение живого режима: повисший в post('events') старый цикл не оживает после нового start()
  let generation = 0;

  const notify = () => onChange();
  const setAgentOff = (next: string | null) => {
    const wasOff = agentOff;
    const first = !aliveAnswered;
    aliveAnswered = true;
    if (next === wasOff) {
      // Первый ответ делает канал известным, даже когда состояние не изменилось
      if (first) notify();
      return;
    }
    agentOff = next;
    notify();
    // Страница была зелёной и канал пропал: человеку нужен тост, на старте его нет
    if (!first && next !== null && wasOff === null) onToast(next);
  };

  // Слияние файлов по key и path + patch: прежний объект хранит раскрытые строки view, а при смене key
  // без смены patch раскрытый контекст переносится на новый файл
  const mergeFiles = (next: PageData) => {
    const knownByKey = new Map(data.files.map(f => [f.key, f]));
    const knownByPath = new Map(data.files.map(f => [filePath(f), f]));
    next.files = next.files.map(f => {
      const sameKey = f.key ? knownByKey.get(f.key) : undefined;
      if (sameKey) return sameKey;
      const samePath = knownByPath.get(filePath(f));
      if (samePath?.view && samePath.patch === f.patch) return {...f, view: samePath.view};
      return f;
    });
  };

  // Тост «Разбор обновлён»: сразу на видимой вкладке или при её возвращении со скрытой
  function toastReanalysis() {
    if (isVisible()) onToast('Разбор обновлён');
    else pendingReaskToast = true;
  }

  function flushPendingToast() {
    if (!pendingReaskToast || !isVisible()) return;
    pendingReaskToast = false;
    onToast('Разбор обновлён');
  }

  function applyData(next: PageData, o: {defer?: boolean} = {}) {
    // Версия двигается по полученным данным и в отложенной ветке: иначе long-poll просит тот же version
    // и сервер снова и снова отдаёт те же данные, пока поповер открыт
    version = next.version;
    if (o.defer || isAskOpen()) {
      pendingData = next;
      return;
    }
    pendingData = null;
    // Сначала сливаем сокращённые {key}-заглушки с прежними файлами, чтобы onBeforeRebuild (mergeOpenState)
    // видел полные пути и категории, а не пустые ключи
    mergeFiles(next);
    onBeforeRebuild(next);
    talk.place(next);
    // Повторный анализ отработал: тост один раз, а на скрытой вкладке — после возвращения
    if (talk.takeReaskDone()) toastReanalysis();
    data = next;
    notify();
  }

  function flushPending() {
    if (pendingData) applyData(pendingData);
  }

  function scheduleHeartbeat(delayMs?: number) {
    clearTimeout(heartbeatTimer);
    if (disposed) return;
    const gen = generation;
    if (delayMs !== undefined) {
      heartbeatTimer = setTimeout(() => void runHeartbeat(gen), delayMs);
      return;
    }
    void runHeartbeat(gen);
  }

  async function runHeartbeat(gen: number) {
    clearTimeout(heartbeatTimer);
    let nextAgentOff: string | null = null;
    let failed = false;
    try {
      const st = (await post('alive', {tab: tabId})) as {listening: boolean; delivered: number};
      if (gen !== generation || disposed) return;
      nextAgentOff = st.listening ? null : AGENT_OFF;
      const delivered = talk.deliver(st.delivered);
      if (delivered.threads.length || delivered.reask) notify();
    } catch {
      // Сбой сети не меняет состояние канала: отдельного SERVER_OFF больше нет, таймер просто повторит запрос
      failed = true;
    }
    if (gen !== generation || disposed) return;
    if (!failed) setAgentOff(nextAgentOff);
    heartbeatTimer = setTimeout(
      () => void runHeartbeat(gen),
      agentOff || failed || talk.hasLate() ? HEARTBEAT_FAST_MS : HEARTBEAT_SLOW_MS,
    );
  }

  async function listenLoop(gen: number) {
    while (gen === generation && !disposed) {
      try {
        const ev = (await post('events', {version, keys: data.files.map(f => f.key)})) as {data?: PageData};
        if (gen !== generation || disposed) return;
        if (ev.data) applyData(ev.data);
      } catch {
        if (gen !== generation || disposed) return;
        await new Promise(resolve => setTimeout(resolve, RETRY_MS));
      }
    }
  }

  // Отправка сообщения: локальная запись, POST серверу и отметка доставки — общая у вопроса, фидбека и просьб
  async function postMessage(
    picked: MessageDraft,
    text: string,
    kind?: DiscussionKind,
    images: MessageImage[] = [],
    action?: DiscussionAction,
  ): Promise<{rootKey: number; res: SentResult}> {
    const {key, rootKey, payload} = talk.send({
      ...picked,
      text,
      ...(kind ? {kind} : {}),
      ...(action ? {action} : {}),
      ...(images.length ? {images} : {}),
    });
    notify();
    try {
      const res = (await post('message', {...payload, snapshot: data.head})) as SentResult;
      talk.sent(key, res);
      notify();
      if (!res.delivered) scheduleHeartbeat(HEARTBEAT_FAST_MS);
      return {rootKey, res};
    } catch (err) {
      talk.fail(key, (err as Error).message);
      notify();
      throw err;
    }
  }

  async function sendMessage(picked: MessageDraft, text: string, images: MessageImage[]) {
    if (!text && !images.length) return;
    await sendChecked(picked, text, images);
  }

  // Отправка с тостом о сбое: общая у сообщения страницы и у фиксированной просьбы в тред
  async function sendChecked(picked: MessageDraft, text: string, images: MessageImage[], action?: DiscussionAction) {
    try {
      await postMessage(picked, text, undefined, images, action);
    } catch (err) {
      onToast(`Комментарий не отправлен: ${(err as Error).message}`);
    }
  }

  // Черновик фидбека уходит и без слушающего агента: сообщение ждёт в очереди, а человек получает ссылку на форму
  async function sendFeedback(text: string, images: MessageImage[], action?: DiscussionAction): Promise<number | null> {
    const picked = talk.select({path: null});
    try {
      const {rootKey, res} = await postMessage(picked, text, 'feedback', images, action);
      if (!res.delivered) onToast(`Агент сейчас не ждёт — ${data.feedback ?? AGENT_OFF}`);
      return rootKey;
    } catch (err) {
      onToast(`Фидбек не отправлен: ${(err as Error).message}`);
      return null;
    }
  }

  // Правка и отмена — только у сообщения, которое агент ещё не получил: сервер откажет, если уже получил
  async function editMessage(message: number, text: string) {
    try {
      await post('edit', {id: message, text});
      if (talk.edit(message, text) !== null) notify();
    } catch (err) {
      onToast(`Сообщение не изменено: ${(err as Error).message}`);
    }
  }

  async function cancelMessage(message: number) {
    try {
      await post('cancel', {id: message});
      if (talk.cancel(message) !== null) notify();
    } catch (err) {
      onToast(`Сообщение не отменено: ${(err as Error).message}`);
    }
  }

  async function setStatus(key: number, status: DiscussionStatus) {
    const res = talk.setStatus(key, status);
    if (!res) return;
    notify();
    try {
      await post('resolve', {id: res.id, status});
    } catch (err) {
      talk.setStatus(key, res.was || 'open');
      notify();
      onToast(`Статус не сохранён: ${(err as Error).message}`);
    }
  }

  // Фиксированная просьба в тред: что просят, называет action, а подходит ли тред — проверка страницы
  async function sendFixed(key: number, text: string, action: DiscussionAction, fits: (t: Thread) => boolean) {
    const t = talk.thread(key);
    if (!t || !fits(t)) return;
    const picked = talk.replySelection(key);
    if (picked) await sendChecked(picked, text, [], action);
  }

  // Кнопка «В PR/MR»: ответ агента придёт в тот же тред, а action просит опубликовать итог переписки
  const toReview = (key: number) => sendFixed(key, TO_REVIEW_TEXT, 'publish', t => t.canToReview);
  // Кнопка «Создать issue»: черновик — последнее сообщение агента, а action выпускает его в issue
  const toIssue = (key: number) => sendFixed(key, TO_ISSUE_TEXT, 'create_issue', t => t.canToIssue);

  async function reanalyze() {
    if (talk.reask()?.state === 'sending') {
      onToast('Повторный анализ уже отправлен');
      return;
    }
    talk.reanalyzeStart(data.analyzed);
    notify();
    try {
      const res = (await post('message', {kind: 'reanalyze', snapshot: data.head})) as SentResult;
      talk.reanalyzeSent(res);
      if (talk.takeReaskDone()) toastReanalysis();
      notify();
      if (!res.delivered) scheduleHeartbeat(HEARTBEAT_FAST_MS);
    } catch (err) {
      talk.reanalyzeFail((err as Error).message);
      onToast(`Повторный анализ не отправлен: ${(err as Error).message}`);
      notify();
    }
  }

  // Обновление обсуждений PR/MR идёт напрямую через сервер: gh или glab зовёт он, агент не участвует
  async function refreshThreads() {
    refreshingThreads = true;
    notify();
    try {
      const res = (await post('refresh-threads', {})) as {
        warning?: string;
        total?: number;
        added?: number;
        resolved?: number;
      };
      if (res.warning) {
        onToast(`Обсуждения не обновлены: ${res.warning}`);
      } else {
        onToast(
          `Обсуждения обновлены: всего ${res.total ?? 0}, новых ${res.added ?? 0}, решено в PR/MR ${res.resolved ?? 0}`,
        );
      }
    } catch (err) {
      onToast(`Обсуждения не обновлены: ${(err as Error).message}`);
    } finally {
      refreshingThreads = false;
      notify();
    }
  }

  function start() {
    if (started) return;
    started = true;
    disposed = false;
    aliveAnswered = false;
    generation++;
    scheduleHeartbeat();
    void listenLoop(generation);
  }

  function dispose() {
    disposed = true;
    started = false;
    generation++;
    clearTimeout(heartbeatTimer);
    heartbeatTimer = undefined;
  }

  // Вкладка закрылась: сервер сокращает свой срок жизни, ответ не читается
  function bye() {
    post('bye', {tab: tabId}, {keepalive: true}).catch(() => {});
  }

  // Вкладка вернулась из bfcache: heartbeat снова нужен — прежний таймер мог не пережить заморозку
  function resume() {
    if (disposed) return;
    scheduleHeartbeat();
  }

  return {
    talk,
    get data() {
      return data;
    },
    get agentOff() {
      return agentOff;
    },
    get agentKnown() {
      return aliveAnswered;
    },
    get refreshingThreads() {
      return refreshingThreads;
    },
    get reask() {
      return talk.reask();
    },
    start,
    dispose,
    bye,
    resume,
    applyData,
    flushPending,
    flushPendingToast,
    scheduleHeartbeat,
    sendMessage,
    sendFeedback,
    editMessage,
    cancelMessage,
    setStatus,
    toReview,
    toIssue,
    reanalyze,
    refreshThreads,
  };
}
