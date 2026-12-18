// Логика Переписки страницы без DOM: бандлится в page.js, а тесты node импортируют этот модуль напрямую.
// Источник — список тредов страницы (D.discussions) со сквозной нумерацией #N для всех сообщений.
import type {
  AnalysisFile,
  DiscussionAction,
  DiscussionKind,
  DiscussionReply,
  DiscussionStatus,
  ExternalThread,
  MessageImage,
  ReplyState,
  ServerDiscussion,
  Side,
} from './types.ts';

export interface Selection {
  path: string | null;
  side: Side | null | undefined;
  start: number | null | undefined;
  end: number | null | undefined;
  code: string | undefined;
  // Границы выделения в строках code: номер первого символа в первой строке и последнего — в последней
  // (1-based, конец включительно)
  start_col?: number | null;
  end_col?: number | null;
  // Выделенный текст: в треде и агенту вместо целых строк
  fragment?: string;
}

// Выделенный текст внутри строк code: начало — в первой строке, конец — в последней, конец включительный
export const fragmentOf = (code: string, startCol: number, endCol: number): string => {
  const lines = code.split('\n');
  if (lines.length === 1) return lines[0].slice(startCol - 1, endCol);
  return [lines[0].slice(startCol - 1), ...lines.slice(1, -1), lines[lines.length - 1].slice(0, endCol)].join('\n');
};

export interface SelectInput {
  file?: number;
  path?: string | null;
  side?: Side | null;
  start?: number | null;
  end?: number | null;
  code?: string;
  start_col?: number | null;
  end_col?: number | null;
  fragment?: string;
}

export interface SelectedSpan extends Selection {
  file: number;
}

// Выделение для ответа в существующем треде: код автора треда не шлётся — его контекст и так в треде
export interface ReplySelection extends SelectedSpan {
  // Корень локального треда; undefined — ответ создаёт его сам
  thread?: number;
  // Первое локальное сообщение в импортированном треде PR/MR
  external_id?: string;
  // Слово агента вместо кода: у треда агента свой контекст
  context?: string;
}

export interface SendInput {
  path: string | null;
  side?: Side | null;
  start?: number | null;
  end?: number | null;
  code?: string;
  start_col?: number | null;
  end_col?: number | null;
  fragment?: string;
  text: string;
  thread?: number | null;
  // Первое локальное сообщение в импортированном треде: привязка к внешнему обсуждению PR/MR
  external_id?: string;
  // Вид обращения: «feedback» — претензия или пожелание владельцу скилла, а не замечание к диффу
  kind?: DiscussionKind;
  // Что человек просит кнопкой: publish — итог треда в PR/MR, create_issue — issue, write_draft — черновик
  action?: DiscussionAction;
  images?: MessageImage[];
  [extra: string]: unknown;
}

export interface MessagePayload extends Selection {
  text: string;
  thread: number | null;
  external_id?: string;
  client_id: string;
  kind?: DiscussionKind;
  action?: DiscussionAction;
  images?: MessageImage[];
}

export interface SendResult {
  key: number;
  rootKey: number;
  client_id: string;
  payload: MessagePayload;
}

// Ответ сервера на отправленное сообщение: выданный номер и успел ли агент его получить
export interface SentResult {
  id: number;
  delivered: boolean;
}

// Что сдвинула отметка доставки: треды, где late стало ok, и сама просьба о разборе заново
export interface Delivered {
  threads: number[];
  reask: boolean;
}

// Повторный анализ: состояние просьбы о разборе заново — от отправки до новой аннотации
export interface ReaskState {
  state: ReplyState;
  analyzed: string | undefined;
  id?: number;
  err?: string;
}

export type ThreadItem =
  | {
      type: 'agent';
      id: number;
      text: string;
      images?: MessageImage[];
      // Мягко удалённое сообщение агента: страница показывает его серым с пометкой «удалено»
      deleted?: boolean;
    }
  | {
      type: 'sent';
      state: ReplyState;
      id: number | undefined;
      text: string;
      err: string | undefined;
      images?: MessageImage[];
    }
  | {type: 'wait'};

// Непрочитанное сообщение агента: сквозной номер #id и место в треде, чтобы страница вела к нему экран
export interface UnreadMessage {
  id: number;
  thread: number;
  index: number;
  text: string;
}

export interface Thread {
  key: number;
  // Целый номер локального треда или внешний id импортированного
  id: number | string | undefined;
  author: 'human' | 'agent';
  origin: string;
  // Корень треда мягко удалён агентом: серый в треде с живым ответом
  deleted: boolean;
  // Импортированный тред PR/MR: верхняя ветка сообщений и независимый локальный статус
  external: ExternalThread | undefined;
  // Номер локального корня в импортированном треде: ответы в него идут обычным thread
  localId: number | undefined;
  // Вид обращения человека: «feedback» — претензия или пожелание владельцу скилла
  kind: DiscussionKind | undefined;
  group: number | null;
  file: number;
  path: string | null;
  side: Side | null | undefined;
  start: number | null | undefined;
  end: number | null | undefined;
  code: string | undefined;
  start_col?: number | null;
  end_col?: number | null;
  fragment?: string;
  lost: boolean;
  outdated: boolean;
  line: number | null | undefined;
  canReply: boolean;
  // Пока ход у агента — «думает…» или сообщение в очереди, — тред не решают: последнее слово не за человеком
  awaitingAgent: boolean;
  canResolve: boolean;
  // Публикация итога в PR/MR: у треда есть строка в диффе или внешняя ветка
  canToReview: boolean;
  // Создание issue из черновика фидбека
  canToIssue: boolean;
  resolved: boolean;
  text: string;
  replies: number;
  last: 'agent' | 'human';
  waiting: boolean;
  failed: boolean;
  items: ThreadItem[];
}

export interface ListingGroup {
  kind: 'general' | 'group' | 'file' | 'out';
  file?: number;
  threads: Thread[];
}

export interface TalkInitial {
  files?: AnalysisFile[];
  delivered?: number;
  discussions?: ServerDiscussion[];
  // Отпечаток разобранного дерева: меняется при prepare, а ожидание разбора ведёт серверный reanalyzing
  analyzed?: string;
  // Серверный признак активного повторного разбора из journal.jsonl
  reanalyzing?: boolean;
}

export interface TalkApi {
  select(src: SelectInput): SelectedSpan;
  // Якорь файла целиком: путь без строк, сторона — та, где у файла есть строки
  fileSelection(file: number): SelectedSpan | null;
  send(message: SendInput): SendResult;
  sent(key: number, res: SentResult): number | null;
  fail(key: number, err: string): number | null;
  // Отмена и правка сообщения, которое агент ещё не получил: полученное меняет уже агент в чате
  cancel(message: number): number | null;
  edit(message: number, text: string): number | null;
  // Текст сообщения в очереди — его страница показывает в поповере правки
  pendingText(message: number): string | null;
  // Вложения сообщения в очереди — в правке они только показываются, правка текста их не трогает
  pendingImages(message: number): MessageImage[] | null;
  deliver(delivered: number): Delivered;
  setStatus(
    key: number,
    status: DiscussionStatus,
  ): {id: number | string; status: DiscussionStatus; was: DiscussionStatus} | null;
  place(data: TalkInitial): number[];
  thread(key: number): Thread | null;
  // Выделение для ответа в тред: корень выбирается между локальным, внешним и id самого треда
  replySelection(key: number): ReplySelection | null;
  // Текущая просьба о повторном анализе, null — её нет или она уже отработала
  reask(): ReaskState | null;
  // Просьба отработала новой аннотацией: true отдаётся один раз, по нему страница показывает тост
  takeReaskDone(): boolean;
  reanalyzeStart(analyzed: string | undefined): ReaskState;
  // Сервер принял просьбу: страница очищает неотправленные черновики, а доставка двигает late → ok
  reanalyzeSent(res: SentResult): ReaskState | null;
  reanalyzeFail(err: string): ReaskState | null;
  // Тред группы аннотации по номеру группы в D.ann.groups
  group(index: number): Thread | null;
  // Все треды группы: активное описание и серые следы прежних, они стоят под одним заголовком
  groupAll(index: number): Thread[];
  fileThreads(file: number): Thread[];
  outOfDiff(): Thread[];
  general(): Thread[];
  listing(order: number[]): ListingGroup[];
  counts(): {total: number; waiting: number};
  thinking(): number[];
  // Где стоит сообщение человека по его номеру: тред и место среди items, по ним ведёт ссылка из тулбара
  messagePlace(message: number): {thread: number; index: number} | null;
  // Тексты агента, пришедшие при открытой странице и ещё не попавшие началом в кадр
  unread(): UnreadMessage[];
  // Сообщение попало в кадр: с него снимается отметка непрочитанного
  markRead(id: number): boolean;
  hasLate(): boolean;
  // Очистка страницы повторным анализом уносит и не дошедшие до сервера сообщения человека
  clearDrafts(): void;
  snapshot(): ServerDiscussion[];
}

interface HumanEntry {
  key: number;
  author: 'human';
  id: number | undefined;
  client_id: string | undefined;
  text: string;
  state: ReplyState;
  err: string | undefined;
  images: MessageImage[];
}

interface AgentEntry {
  key: number;
  author: 'agent';
  id: number;
  reply_to: number | undefined;
  text: string;
  images: MessageImage[];
  // Мягко удалённое сообщение агента: страница не прячет его, а сереет
  deleted: boolean;
}

type InternalEntry = HumanEntry | AgentEntry;

interface InternalDiscussion {
  key: number;
  id: number | string | undefined;
  author: 'human' | 'agent';
  origin: string;
  deleted: boolean;
  external: ExternalThread | undefined;
  localId: number | undefined;
  kind: DiscussionKind | undefined;
  group: number | null;
  path: string | null;
  side: Side | null;
  start: number | null;
  end: number | null;
  lost: boolean;
  outdated: boolean;
  code: string | undefined;
  start_col: number | null;
  end_col: number | null;
  fragment: string | undefined;
  status: DiscussionStatus;
  entries: InternalEntry[];
}

export const pathOf = (f: Pick<AnalysisFile, 'old' | 'new'>, side: Side | null | undefined): string =>
  (side === 'old' ? f.old || f.new : f.new || f.old) || '';

// Выделение фрагмента: где он стоит, какой код захвачен и что именно выделено; остальное (текст, тред,
// состояние) к выделению не относится
export const selectionOf = (src: Partial<Selection>): Selection => ({
  path: src.path ?? null,
  side: src.side,
  start: src.start,
  end: src.end,
  code: src.code,
  ...(src.start_col !== undefined && src.start_col !== null ? {start_col: src.start_col} : {}),
  ...(src.end_col !== undefined && src.end_col !== null ? {end_col: src.end_col} : {}),
  ...(src.fragment !== undefined ? {fragment: src.fragment} : {}),
});

// Состояния сообщения, при которых человек ждёт ответа: fail ответа не ждёт
const WAITING: ReplyState[] = ['sending', 'late', 'ok'];
const orNull = <T>(value: T | null | undefined): T | null => (value === undefined ? null : value);

// Сообщения аннотации на странице: первая пачка после «Заново» приходит прочитанной
const ANNOTATION_ORIGINS = new Set(['annotation', 'annotation_summary', 'annotation_group']);
// Наибольший номер записи в данных страницы: по нему видно, что журнал новее просьбы разбора
const maxDiscussionId = (data: TalkInitial): number => {
  let max = 0;
  for (const disc of data.discussions ?? []) {
    if (typeof disc.id === 'number' && disc.id > max) max = disc.id;
    for (const reply of disc.replies ?? []) {
      if (typeof reply.id === 'number' && reply.id > max) max = reply.id;
    }
  }
  return max;
};

export function createTalk(initial?: TalkInitial): TalkApi {
  let files: AnalysisFile[] = [];
  let discs: InternalDiscussion[] = [];
  // Номера сообщений агента, которые страница уже видела: новое #id, которого здесь нет, становится непрочитанным
  const knownAgentIds = new Set<number>();
  // Непрочитанные #id в порядке прихода
  let unreadIds: number[] = [];
  let nextKey = 1;
  let reaskState: ReaskState | null = null;
  // Сервер уже присылал reanalyzing: true для текущего ожидания повторного разбора
  let reanalyzingSeen = false;
  // Последний применённый снимок данных: по нему reanalyzeSent узнаёт, успел ли разбор завершиться до ответа POST
  let lastReanalyzing = false;
  let lastDelivered = 0;
  let lastMessageId = 0;
  // Повторный разбор завершился снятием признака: session.ts забирает отметку и показывает тост один раз
  let reaskDone = false;

  const fileOfSelection = (sel: {path: string | null; side?: Side | null}) =>
    files.findIndex(f => pathOf(f, sel.side) === sel.path);
  const fileFor = (disc: InternalDiscussion) => (disc.path === null ? -1 : fileOfSelection(disc));
  const byKey = (key: number) => discs.find(disc => disc.key === key);
  // Внешний тред живёт под внешним id, а его локальная переписка — под номером корня в localId
  const byId = (id: number | string) => discs.find(disc => disc.id === id || disc.localId === id);
  const byExternal = (id: string) => discs.find(disc => disc.external?.id === id);

  const humanEntryBy = (
    match: (entry: HumanEntry) => boolean,
  ): {disc: InternalDiscussion; entry: HumanEntry} | null => {
    for (const disc of discs) {
      for (const entry of disc.entries) {
        if (entry.author === 'human' && match(entry)) return {disc, entry};
      }
    }
    return null;
  };
  const humanEntryByKey = (key: number) => humanEntryBy(entry => entry.key === key);
  const humanEntryById = (id: number) => humanEntryBy(entry => entry.id === id);
  // Сообщение, которого агент ещё не получил: только его человек правит и отменяет
  const pendingOf = (id: number) => {
    const found = humanEntryById(id);
    return found?.entry.state === 'late' ? found : null;
  };

  const noteUnread = (id: number) => {
    if (!unreadIds.includes(id)) unreadIds.push(id);
  };
  // Где сейчас стоит сообщение: тред и место среди items, по ним страница ведёт экран. Ищется одним обходом
  // по предикату: им пользуются сообщение агента по id и сообщение человека по номеру
  const findItem = (match: (item: ThreadItem) => boolean): {thread: number; index: number; item: ThreadItem} | null => {
    for (const disc of discs) {
      const t = thread(disc.key);
      if (!t) continue;
      const index = t.items.findIndex(match);
      if (index < 0) continue;
      return {thread: disc.key, index, item: t.items[index]};
    }
    return null;
  };
  const messageAt = (id: number): {thread: number; index: number; text: string} | null => {
    // Мягко удалённое сообщение агента не считается непрочитанным
    const found = findItem(item => item.type === 'agent' && item.id === id && !item.deleted);
    if (found?.item.type !== 'agent') return null;
    return {thread: found.thread, index: found.index, text: found.item.text};
  };

  function answeredIn(disc: InternalDiscussion): Set<number> {
    const out = new Set<number>();
    for (const entry of disc.entries) {
      if (entry.author === 'agent' && entry.reply_to !== undefined) out.add(entry.reply_to);
    }
    return out;
  }

  function thread(key: number): Thread | null {
    const disc = byKey(key);
    if (!disc) return null;
    const answered = answeredIn(disc);
    const items: ThreadItem[] = [];
    for (const entry of disc.entries) {
      if (entry.author === 'agent') {
        items.push({
          type: 'agent',
          id: entry.id,
          text: entry.text,
          ...(entry.images.length ? {images: entry.images} : {}),
          ...(entry.deleted ? {deleted: true} : {}),
        });
      } else {
        items.push({
          type: 'sent',
          state: entry.state,
          id: entry.id,
          text: entry.text,
          err: entry.err,
          ...(entry.images.length ? {images: entry.images} : {}),
        });
        if (entry.state === 'ok' && entry.id !== undefined && !answered.has(entry.id)) items.push({type: 'wait'});
      }
    }
    const last = items[items.length - 1];
    const spoken = items.filter((item): item is Exclude<ThreadItem, {type: 'wait'}> => item.type !== 'wait');
    const lastSpoken = spoken[spoken.length - 1];
    const file = fileFor(disc);
    // Продолжать разговор не на что, пока агент не ответил; на слово агента без сообщений человека ответить
    // можно сразу, а в импортированном треде можно начать локальное обсуждение и без сообщений
    const canReply =
      disc.status !== 'resolved' &&
      (disc.external !== undefined
        ? items.length === 0 || last.type === 'agent'
        : items.length > 0 && last.type === 'agent');
    // Пока ход у агента — «думает…» или сообщение в очереди, — решать нечего: решённый тред свернулся бы,
    // и ответ агента с кнопками «изменить/отменить» пропал бы из виду
    const awaitingAgent = last?.type === 'wait' || (last?.type === 'sent' && last.state !== 'fail');
    return {
      key: disc.key,
      id: disc.id,
      author: disc.author,
      origin: disc.origin,
      deleted: disc.deleted,
      external: disc.external,
      localId: disc.localId,
      kind: disc.kind,
      group: disc.group,
      file,
      ...selectionOf(disc),
      lost: disc.lost,
      outdated: disc.outdated,
      line: disc.end,
      canReply,
      awaitingAgent,
      // Решение — только у треда, который сервер уже знает: у нового ещё нет id для статуса
      canResolve: disc.id !== undefined && disc.status !== 'resolved' && !awaitingAgent,
      // Публикация итога в PR/MR: у треда есть строка в диффе или внешняя ветка карточки
      canToReview: canReply && (disc.external !== undefined || (disc.start !== null && file >= 0)),
      // Тред фидбека строк в диффе не имеет: кнопка смотрит на его вид, а не на якорь
      canToIssue: canReply && disc.kind === 'feedback',
      resolved: disc.status === 'resolved',
      text: spoken.length ? spoken[0].text : '',
      replies: Math.max(spoken.length - 1, 0),
      last: lastSpoken && lastSpoken.type === 'agent' ? 'agent' : 'human',
      // Тред ждёт ответа, чьего бы то ни было: последнее слово за человеком, и он не получил ответа, или открытый
      // вопрос агента, где последнее слово за агентом; упавшая отправка — отдельный признак
      waiting:
        last !== undefined &&
        (last.type === 'wait' ||
          (last.type === 'sent' && WAITING.includes(last.state)) ||
          (disc.origin === 'agent_question' && disc.status !== 'resolved' && last.type === 'agent')),
      failed: last !== undefined && last.type === 'sent' && last.state === 'fail',
      items,
    };
  }

  // Выделение с путём: из страницы приходит индекс файла и сторона, из треда — уже путь
  function select(src: SelectInput): SelectedSpan {
    const file = src.file !== undefined ? src.file : fileOfSelection({path: src.path ?? null, side: src.side});
    const path = src.path !== undefined ? src.path : pathOf(files[file], src.side);
    return {file, ...selectionOf({...src, path})};
  }

  // Якорь файла целиком: у удалённого файла новой стороны нет, и якорь остаётся на старой
  function fileSelection(file: number): SelectedSpan | null {
    const f = files[file];
    if (!f) return null;
    return select({file, side: f.new ? 'new' : 'old', start: null, end: null});
  }

  // Ответ в существующий тред: своего фрагмента у ответа нет — он берёт выделение корня, а код автора треда
  // не шлётся, потому что контекст уже в треде
  function replySelection(key: number): ReplySelection | null {
    const t = thread(key);
    if (!t) return null;
    const picked: ReplySelection = {
      ...select(t),
      start_col: undefined,
      end_col: undefined,
      fragment: undefined,
      // В импортированном треде без локальной переписки ответ создаёт её корень с привязкой к внешнему id
      thread: t.localId ?? (t.external ? undefined : (t.id as number | undefined)),
      ...(t.external && t.localId === undefined ? {external_id: t.external.id} : {}),
    };
    if (t.author === 'agent') {
      picked.code = undefined;
      picked.context = t.text;
    }
    return picked;
  }

  function send(message: SendInput): SendResult {
    const key = nextKey++;
    const client_id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${key}`;
    const entry: HumanEntry = {
      key,
      author: 'human',
      id: undefined,
      client_id,
      text: message.text,
      state: 'sending',
      err: undefined,
      images: message.images ?? [],
    };
    let disc = message.thread
      ? byId(message.thread)
      : message.external_id
        ? byExternal(message.external_id)
        : undefined;
    if (!disc) {
      disc = {
        key: nextKey++,
        id: undefined,
        author: 'human',
        origin: 'human_question',
        deleted: false,
        external: undefined,
        localId: undefined,
        kind: message.kind,
        group: null,
        path: message.path,
        side: orNull(message.side),
        start: orNull(message.start),
        end: orNull(message.end),
        code: message.code,
        start_col: orNull(message.start_col),
        end_col: orNull(message.end_col),
        fragment: message.fragment,
        status: 'open',
        lost: false,
        outdated: false,
        entries: [],
      };
      discs.push(disc);
    }
    disc.entries.push(entry);
    // Новое сообщение человека снова открывает решённый тред: сервер делает то же при записи сообщения
    disc.status = 'open';
    const payload: MessagePayload = {
      ...selectionOf(message),
      text: message.text,
      thread: message.thread ?? null,
      client_id,
    };
    if (message.external_id) payload.external_id = message.external_id;
    if (message.kind) payload.kind = message.kind;
    if (message.action) payload.action = message.action;
    if (message.images?.length) payload.images = message.images;
    return {key, rootKey: disc.key, client_id, payload};
  }

  function sent(key: number, res: SentResult): number | null {
    const found = humanEntryByKey(key);
    if (!found) return null;
    found.entry.id = res.id;
    found.entry.state = res.delivered ? 'ok' : 'late';
    if (found.disc.entries[0] === found.entry) {
      if (found.disc.external) found.disc.localId = res.id;
      else if (found.disc.id === undefined) found.disc.id = res.id;
    }
    return found.disc.key;
  }

  function fail(key: number, err: string): number | null {
    const found = humanEntryByKey(key);
    if (!found) return null;
    found.entry.state = 'fail';
    found.entry.err = err;
    return found.disc.key;
  }

  // Менять можно только сообщение, которое агент ещё не получил: «late» и есть ожидание в очереди
  function cancel(message: number): number | null {
    const found = pendingOf(message);
    if (!found) return null;
    const {disc, entry} = found;
    disc.entries = disc.entries.filter(item => item !== entry);
    // Тред человека без сообщений исчезает целиком; у треда агента остаётся его слово
    if (!disc.entries.length && disc.author === 'human') discs = discs.filter(item => item !== disc);
    return disc.key;
  }

  function edit(message: number, text: string): number | null {
    const found = pendingOf(message);
    if (!found) return null;
    found.entry.text = text;
    return found.disc.key;
  }

  const pendingText = (message: number) => pendingOf(message)?.entry.text ?? null;
  const pendingImages = (message: number) => pendingOf(message)?.entry.images ?? null;

  function deliver(delivered: number): Delivered {
    const changed: number[] = [];
    let reaskChanged = false;
    for (const disc of discs) {
      for (const entry of disc.entries) {
        if (entry.author === 'human' && entry.state === 'late' && entry.id !== undefined && entry.id <= delivered) {
          entry.state = 'ok';
          if (!changed.includes(disc.key)) changed.push(disc.key);
        }
      }
    }
    // Повторный анализ ждёт доставки так же, как сообщение: сдвиг delivered переводит его late → ok
    if (reaskState?.state === 'late' && reaskState.id !== undefined && reaskState.id <= delivered) {
      reaskState = {...reaskState, state: 'ok'};
      reaskChanged = true;
    }
    return {threads: changed, reask: reaskChanged};
  }

  // Статус треда: меняется здесь сразу, а страница шлёт серверу {id, status} из ответа.
  // Тред без id сервер ещё не знает: статус ему не ставится — null
  function setStatus(key: number, status: DiscussionStatus) {
    const disc = byKey(key);
    if (!disc || disc.id === undefined) return null;
    const was = disc.status;
    disc.status = status;
    return {id: disc.id, status, was};
  }

  function incomingEntries(inc: ServerDiscussion): DiscussionReply[] {
    const out: DiscussionReply[] = [
      {
        // Внешний id живёт у карточки, а не у локального сообщения #N
        id: typeof inc.id === 'number' ? inc.id : undefined,
        author: inc.author,
        text: inc.text || '',
        client_id: inc.client_id,
        state: inc.state,
        images: inc.images,
        ...(inc.deleted ? {deleted: true} : {}),
      },
    ];
    for (const item of inc.replies || []) out.push(item);
    return out;
  }

  // Серверный признак повторного разбора ведёт жизнь ожидания: true держит его (и подавляет непрочитанные
  // записи первой пачки аннотации), снятие завершает ожидание только по данным новее просьбы
  function syncReask(data: TalkInitial): void {
    if (data.reanalyzing === true) {
      reanalyzingSeen = true;
      if (!reaskState || reaskState.state === 'fail') {
        reaskState = {state: 'ok', analyzed: data.analyzed};
      }
      return;
    }
    if (!reaskState || reaskState.state === 'fail') {
      reanalyzingSeen = false;
      return;
    }
    if (reaskState.state === 'sending') {
      if (reanalyzingSeen) {
        reaskState = null;
        reanalyzingSeen = false;
        reaskDone = true;
      }
      return;
    }
    const requestId = reaskState.id;
    const acknowledged =
      reanalyzingSeen ||
      (requestId !== undefined && ((data.delivered ?? 0) >= requestId || maxDiscussionId(data) > requestId));
    if (acknowledged) {
      reaskState = null;
      reanalyzingSeen = false;
      reaskDone = true;
    }
  }

  function place(data: TalkInitial): number[] {
    files = data.files || [];
    const reaskActive = reaskState !== null && reaskState.state !== 'fail';
    const suppressUnread = data.reanalyzing === true || reaskActive;
    const fromServer: InternalDiscussion[] = [];
    const statusChanged: number[] = [];
    for (const inc of data.discussions || []) {
      const first = inc.client_id;
      const known =
        (inc.id !== undefined ? byId(inc.id) : undefined) ||
        (first
          ? discs.find(
              item =>
                item.id === undefined && item.entries[0]?.author === 'human' && item.entries[0].client_id === first,
            )
          : undefined);
      const disc: InternalDiscussion = known || {
        key: nextKey++,
        id: undefined,
        author: inc.author,
        origin: inc.origin,
        deleted: false,
        external: undefined,
        localId: undefined,
        kind: undefined,
        group: null,
        path: null,
        side: null,
        start: null,
        end: null,
        lost: false,
        outdated: false,
        code: undefined,
        start_col: null,
        end_col: null,
        fragment: undefined,
        status: 'open',
        entries: [],
      };
      const anchor = inc.anchor;
      Object.assign(disc, {
        id: inc.id,
        author: inc.author,
        origin: inc.origin,
        deleted: Boolean(inc.deleted),
        external: inc.external,
        localId: inc.local_id,
        kind: inc.kind,
        group: inc.group ?? null,
        path: orNull(anchor?.path),
        side: orNull(anchor?.side),
        start: orNull(anchor?.start),
        end: orNull(anchor?.end),
        lost: Boolean(anchor?.lost),
        outdated: Boolean(anchor?.outdated),
      });
      if (inc.code !== undefined) disc.code = inc.code;
      if (inc.start_col !== undefined) disc.start_col = inc.start_col;
      if (inc.end_col !== undefined) disc.end_col = inc.end_col;
      if (inc.fragment !== undefined) disc.fragment = inc.fragment;
      if ((disc.status || 'open') !== (inc.status || 'open')) statusChanged.push(disc.key);
      disc.status = inc.status || 'open';

      // В импортированном треде внешний корень — не сообщение #N: локальная переписка начинается с local_id
      const serverEntries: DiscussionReply[] = inc.external
        ? [
            ...(inc.local_id !== undefined
              ? [
                  {
                    id: inc.local_id,
                    author: 'human' as const,
                    text: inc.text || '',
                    client_id: inc.client_id,
                    state: 'ok' as const,
                    images: inc.images,
                  },
                ]
              : []),
            ...(inc.replies || []),
          ]
        : incomingEntries(inc);
      const merged: InternalEntry[] = serverEntries.map(item => {
        if (item.author === 'agent') {
          const id = item.id ?? 0;
          if (id > 0 && !knownAgentIds.has(id)) {
            knownAgentIds.add(id);
            // Первая пачка аннотации закрывает просьбу о разборе заново: её записи читаются с нуля, а тосты и счётчик
            // человека не отвлекают. Ответ в треде — не запись аннотации, он уведомляет как обычное сообщение.
            // Следующая пачка идёт обычным путём — признак снимается на завершении разбора
            const firstAnnotation =
              suppressUnread && item.reply_to === undefined && ANNOTATION_ORIGINS.has(disc.origin);
            if (!firstAnnotation && !item.deleted) noteUnread(id);
          }
          const existing = disc.entries.find(old => old.author === 'agent' && old.id === id) as AgentEntry | undefined;
          if (existing) {
            existing.text = item.text;
            existing.reply_to = item.reply_to;
            existing.images = item.images ?? [];
            existing.deleted = Boolean(item.deleted);
            return existing;
          }
          return {
            key: nextKey++,
            author: 'agent',
            id,
            reply_to: item.reply_to,
            text: item.text,
            images: item.images ?? [],
            deleted: Boolean(item.deleted),
          };
        }
        const existing = disc.entries.find(
          old =>
            old.author === 'human' &&
            ((old.id !== undefined && old.id === item.id) ||
              (Boolean(item.client_id) && old.client_id === item.client_id)),
        ) as HumanEntry | undefined;
        if (existing) {
          existing.id = item.id;
          existing.text = item.text;
          existing.images = item.images ?? [];
          return existing;
        }
        return {
          key: nextKey++,
          author: 'human',
          id: item.id,
          client_id: item.client_id,
          text: item.text,
          state: item.state || (item.id !== undefined ? 'late' : 'sending'),
          err: undefined,
          images: item.images ?? [],
        };
      });
      // Сохраняем локальные ещё не подтверждённые сервером (sending / fail) сообщения человека
      const localPending = disc.entries.filter(
        old => !merged.includes(old) && old.author === 'human' && (old.state === 'sending' || old.state === 'fail'),
      );
      disc.entries = [...merged, ...localPending];
      fromServer.push(disc);
    }
    // Оставляем локальные ещё не дошедшие до сервера треды человека; удалённые/отменённые на сервере исчезают
    discs = [
      ...fromServer,
      ...discs.filter(disc => !fromServer.includes(disc) && disc.origin === 'human_question' && disc.id === undefined),
    ];
    // Очистка страницы повторным анализом уносит и непрочитанные сообщения: отметки исчезнувших #N не копятся,
    // и markRead по ним уже не срабатывает
    unreadIds = unreadIds.filter(id => messageAt(id) !== null);
    syncReask(data);
    lastReanalyzing = data.reanalyzing === true;
    lastDelivered = data.delivered ?? 0;
    lastMessageId = maxDiscussionId(data);
    const delivered = deliver(data.delivered || 0);
    return [...delivered.threads, ...statusChanged.filter(key => !delivered.threads.includes(key))];
  }

  // Страница рисует треды с ответами и состоянием, а не внутренние записи
  const threadsOf = (list: InternalDiscussion[]) =>
    list.map(disc => thread(disc.key)).filter((t): t is Thread => t !== null);
  // Порядок тредов в одном месте — по номеру корня: импортированные карточки без номера идут первыми,
  // ещё не отправленный тред — последним
  const threadOrder = (a: Thread, b: Thread): number => {
    const rank = (t: Thread) => (t.external !== undefined ? -1 : typeof t.id === 'number' ? 0 : 1);
    if (rank(a) !== rank(b)) return rank(a) - rank(b);
    return rank(a) === 0 ? (a.id as number) - (b.id as number) : 0;
  };
  const fileThreads = (file: number) =>
    threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) === file)).sort(threadOrder);
  const outOfDiff = () => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) < 0)).sort(threadOrder);
  // Описание группы — тред под заголовком группы, а не общий тред. Тред без группы — прежнее описание,
  // чья группа исчезла из снимка: он уходит в «Общие»
  const groupList = (index: number) =>
    threadsOf(discs.filter(disc => disc.origin === 'annotation_group' && disc.group === index)).sort(threadOrder);
  const groupThreads = () =>
    threadsOf(discs.filter(disc => disc.origin === 'annotation_group' && disc.group !== null)).sort(
      (a, b) => (a.group ?? 0) - (b.group ?? 0) || threadOrder(a, b),
    );
  const group = (index: number) => groupList(index)[0] ?? null;
  const groupAll = (index: number) => groupList(index);
  const general = () =>
    threadsOf(
      discs.filter(
        disc =>
          (disc.path === null && disc.origin !== 'annotation_group') ||
          (disc.origin === 'annotation_group' && disc.group === null),
      ),
    ).sort(threadOrder);
  const thinking = () =>
    discs.flatMap(disc => {
      const answered = answeredIn(disc);
      return disc.entries
        .filter(
          (entry): entry is HumanEntry & {id: number} =>
            entry.author === 'human' && entry.id !== undefined && entry.state === 'ok' && !answered.has(entry.id),
        )
        .map(entry => entry.id);
    });
  const messagePlace = (message: number): {thread: number; index: number} | null => {
    const found = findItem(item => item.type === 'sent' && item.id === message);
    return found ? {thread: found.thread, index: found.index} : null;
  };
  const hasLate = () =>
    reaskState?.state === 'late' ||
    discs.some(disc => disc.entries.some(entry => entry.author === 'human' && entry.state === 'late'));

  // Непрочитанное в порядке прихода; ушедшее/удалённое сообщение сюда не попадает
  const unread = (): UnreadMessage[] =>
    unreadIds.flatMap(id => {
      const at = messageAt(id);
      return at ? [{id, ...at}] : [];
    });
  const markRead = (id: number) => {
    const at = unreadIds.indexOf(id);
    if (at < 0) return false;
    unreadIds.splice(at, 1);
    return true;
  };

  // Повторный анализ очищает журнал на сервере; здесь исчезают сообщения, которых сервер ещё не знает,
  // иначе неудачная отправка пережила бы «чистую» страницу
  const clearDrafts = () => {
    for (const disc of discs) {
      disc.entries = disc.entries.filter(entry => entry.author !== 'human' || entry.id !== undefined);
    }
    discs = discs.filter(disc => disc.entries.length > 0);
    unreadIds = unreadIds.filter(id => messageAt(id) !== null);
  };

  // Просьба о разборе заново: свой конечный автомат отправки, отдельный от сообщений человека
  const reask = () => reaskState;
  const takeReaskDone = () => {
    const done = reaskDone;
    reaskDone = false;
    return done;
  };
  const reanalyzeStart = (analyzed: string | undefined): ReaskState => {
    reaskState = {state: 'sending', analyzed};
    reanalyzingSeen = false;
    return reaskState;
  };
  const reanalyzeSent = (res: SentResult): ReaskState | null => {
    // Сервер уже очистил журнал: неотправленные черновики страницы убираем здесь, иначе они переживут очистку
    clearDrafts();
    if (!reaskState) return null;
    reaskState = {...reaskState, id: res.id, state: res.delivered ? 'ok' : 'late'};
    // Ответ POST мог прийти уже после того, как события сервера показали завершение разбора
    if (!lastReanalyzing && (reanalyzingSeen || lastDelivered >= res.id || lastMessageId > res.id)) {
      reaskState = null;
      reanalyzingSeen = false;
      reaskDone = true;
      return null;
    }
    return reaskState;
  };
  const reanalyzeFail = (err: string): ReaskState | null => {
    if (!reaskState) return null;
    reanalyzingSeen = false;
    reaskState = {...reaskState, state: 'fail', err};
    return reaskState;
  };

  // Шапка файла и потерявшие строку — раньше остальных, остальные — по номеру строки; равные номера — как пришли
  const lineOrder = (list: Thread[]) =>
    list
      .map((item, at) => [item, at] as const)
      .sort(
        ([a, i], [b, j]) =>
          (a.start === null || a.start === undefined ? -Infinity : a.start) -
            (b.start === null || b.start === undefined ? -Infinity : b.start) || i - j,
      )
      .map(([item]) => item);

  // Список панели: «Общие», «Группы», файлы в заданном порядке чтения, «Вне диффа»; пустые группы не попадают.
  function listing(order: number[]): ListingGroup[] {
    const all = [...order, ...files.map((_, i) => i)].filter((file, at, list) => list.indexOf(file) === at);
    const groups: ListingGroup[] = [];
    const common = general();
    if (common.length) groups.push({kind: 'general', threads: lineOrder(common)});
    const byGroup = groupThreads();
    if (byGroup.length) groups.push({kind: 'group', threads: byGroup});
    for (const file of all) {
      const threads = fileThreads(file);
      if (threads.length) groups.push({kind: 'file', file, threads: lineOrder(threads)});
    }
    const out = outOfDiff();
    if (out.length) groups.push({kind: 'out', threads: out});
    return groups;
  }

  // Счётчик тулбара: сколько тредов всего и сколько ждут ответа
  const counts = () => {
    const all = discs.map(disc => thread(disc.key)).filter((t): t is Thread => t !== null);
    return {total: all.length, waiting: all.filter(item => item.waiting).length};
  };

  // Снимок тредов в формате D.discussions: place читает его обратно
  function snapshot(): ServerDiscussion[] {
    return discs.map(disc => {
      const [first, ...rest] = disc.entries;
      const replies: DiscussionReply[] = rest.map(entry => {
        const reply =
          entry.author === 'agent'
            ? {
                id: entry.id,
                author: 'agent' as const,
                text: entry.text,
                reply_to: entry.reply_to,
                ...(entry.deleted ? {deleted: true} : {}),
              }
            : {
                id: entry.id,
                author: 'human' as const,
                text: entry.text,
                client_id: entry.client_id,
                state: entry.state,
              };
        return entry.images.length ? {...reply, images: entry.images} : reply;
      });
      const item: ServerDiscussion = {
        id: disc.id,
        author: disc.author,
        origin: disc.origin,
        group: disc.group ?? undefined,
        anchor: {
          path: disc.path,
          side: disc.side,
          start: disc.start,
          end: disc.end,
          lost: Boolean(disc.lost),
          outdated: Boolean(disc.outdated),
        },
        code: disc.code,
        text: first?.text || '',
        client_id: first?.author === 'human' ? first.client_id : undefined,
        state: first?.author === 'human' ? first.state : undefined,
        status: disc.status || 'open',
        replies,
      };
      if (first?.images?.length) item.images = first.images;
      if (disc.deleted) item.deleted = true;
      if (disc.external) {
        item.external = disc.external;
        if (first?.author === 'human' && first.id !== undefined) item.local_id = first.id;
      }
      if (disc.kind) item.kind = disc.kind;
      if (disc.start_col !== null && disc.start_col !== undefined) item.start_col = disc.start_col;
      if (disc.end_col !== null && disc.end_col !== undefined) item.end_col = disc.end_col;
      if (disc.fragment !== undefined) item.fragment = disc.fragment;
      return item;
    });
  }

  if (initial) {
    place(initial);
    // Начальная страница — не «пришло при открытой странице»: после перезагрузки всё прочитано
    unreadIds = [];
  }

  return {
    select,
    fileSelection,
    send,
    sent,
    fail,
    cancel,
    edit,
    pendingText,
    pendingImages,
    deliver,
    setStatus,
    place,
    thread,
    replySelection,
    reask,
    takeReaskDone,
    reanalyzeStart,
    reanalyzeSent,
    reanalyzeFail,
    group,
    groupAll,
    fileThreads,
    outOfDiff,
    general,
    listing,
    counts,
    thinking,
    messagePlace,
    unread,
    markRead,
    hasLate,
    clearDrafts,
    snapshot,
  };
}
