// Логика Переписки страницы без DOM: бандлится в page.js, а тесты node импортируют этот модуль напрямую.
// Источник — список тредов страницы (D.discussions): модуль сам добавляет в него
// свежие сообщения и ответы агента, и из его списка рисуются и панель, и треды под строками.
import type {
  AnalysisFile,
  DiscussionKind,
  DiscussionReply,
  DiscussionStatus,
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
}

export interface SelectInput {
  file?: number;
  path?: string | null;
  side?: Side | null;
  start?: number | null;
  end?: number | null;
  code?: string;
}

export interface SelectedSpan extends Selection {
  file: number;
}

export interface SendInput {
  path: string | null;
  side?: Side | null;
  start?: number | null;
  end?: number | null;
  code?: string;
  text: string;
  thread?: string | number | null;
  // Вид обращения: «feedback» — претензия или пожелание владельцу скилла, а не замечание к диффу
  kind?: DiscussionKind;
  [extra: string]: unknown;
}

export interface MessagePayload extends Selection {
  text: string;
  thread: string | number | null;
  client_id: string;
  kind?: DiscussionKind;
}

export interface SendResult {
  key: number;
  rootKey: number;
  client_id: string;
  payload: MessagePayload;
}

export type ThreadItem =
  // slot — адрес сообщения агента для непрочитанного: тред, сообщение человека-адресата и индекс ответа
  | {type: 'agent'; text: string; slot: string}
  | {type: 'sent'; state: ReplyState; id: number | undefined; text: string; err: string | undefined}
  | {type: 'wait'};

// Непрочитанное сообщение агента: где оно стоит в треде, чтобы страница вела к нему экран
export interface UnreadMessage {
  slot: string;
  thread: number;
  index: number;
  text: string;
}

export interface Thread {
  key: number;
  discussion: string | undefined;
  id: string | number | undefined;
  author: 'human' | 'agent';
  origin: string;
  // Вид обращения человека: «feedback» — претензия или пожелание владельцу скилла
  kind: DiscussionKind | undefined;
  group: number | null;
  file: number;
  path: string | null;
  side: Side | null | undefined;
  start: number | null | undefined;
  end: number | null | undefined;
  code: string | undefined;
  lost: boolean;
  line: number | null | undefined;
  canReply: boolean;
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
  replies?: Array<{id: number; text: string}>;
}

export interface TalkApi {
  select(src: SelectInput): SelectedSpan;
  send(message: SendInput): SendResult;
  sent(key: number, res: {id: number; delivered: boolean}): number | null;
  fail(key: number, err: string): number | null;
  // Отмена и правка сообщения, которое агент ещё не получил: полученное меняет уже агент в чате
  cancel(message: number): number | null;
  edit(message: number, text: string): number | null;
  // Текст сообщения в очереди — его страница показывает в поповере правки
  pendingText(message: number): string | null;
  deliver(delivered: number): number[];
  reply(answer: {id: number; text: string}, nextCursor?: number): number | null;
  setStatus(
    key: number,
    status: DiscussionStatus,
  ): {id: string; status: DiscussionStatus; was: DiscussionStatus} | null;
  place(data: TalkInitial): number[];
  thread(key: number): Thread | null;
  // Тред группы аннотации по номеру группы в D.ann.groups
  group(index: number): Thread | null;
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
  markRead(slot: string): boolean;
  hasLate(): boolean;
  cursor(): number;
  snapshot(): ServerDiscussion[];
}

interface SentReply {
  key: number;
  message: number | undefined;
  client_id: string | undefined;
  text: string;
  state: ReplyState;
  err: string | undefined;
}

interface InternalDiscussion {
  key: number;
  id: string | undefined;
  author: 'human' | 'agent';
  origin: string;
  kind: DiscussionKind | undefined;
  group: number | null;
  path: string | null;
  side: Side | null;
  start: number | null;
  end: number | null;
  lost: boolean;
  code: string | undefined;
  text: string;
  status: DiscussionStatus;
  entries: SentReply[];
}

export const pathOf = (f: Pick<AnalysisFile, 'old' | 'new'>, side: Side | null | undefined): string =>
  (side === 'old' ? f.old || f.new : f.new || f.old) || '';

// Выделение фрагмента: где он стоит и какой код захвачен; остальное (текст, тред, состояние) к выделению не относится
export const selectionOf = (src: Partial<Selection>): Selection => ({
  path: src.path ?? null,
  side: src.side,
  start: src.start,
  end: src.end,
  code: src.code,
});

// Состояния сообщения, при которых человек ждёт ответа: fail ответа не ждёт
const WAITING: ReplyState[] = ['sending', 'late', 'ok'];
const orNull = <T>(value: T | null | undefined): T | null => (value === undefined ? null : value);

export function createTalk(initial?: TalkInitial): TalkApi {
  let files: AnalysisFile[] = [];
  // Тред: {key, id, author, origin, path, side, start, end, lost, code, text, status, entries}.
  // status — open или resolved, на стороне сервера он хранится по id треда.
  // text — слово агента, с которого начат комментарий аннотации; entries — сообщения человека по порядку
  // ({key, message, client_id, text, state, err}), у вопроса человека первая из них — сам вопрос.
  // Сначала идут треды с сервера, за ними — отправленные здесь и ещё не вернувшиеся с него
  let discs: InternalDiscussion[] = [];
  // Ответы агента по номеру сообщения, на которое он ответил: ответ приходит раньше номера и раньше новых данных
  const answers: Record<number, string[]> = {};
  // Непрочитанные в порядке прихода: слот -> никуда, место в треде ищется по текущим данным
  let unreadSlots: string[] = [];
  let cur = 0;
  let nextKey = 1;

  const fileOfSelection = (sel: {path: string | null; side?: Side | null}) =>
    files.findIndex(f => pathOf(f, sel.side) === sel.path);
  const fileFor = (disc: InternalDiscussion) => (disc.path === null ? -1 : fileOfSelection(disc));
  const byKey = (key: number) => discs.find(disc => disc.key === key);
  const byId = (id: string) => discs.find(disc => disc.id === id);
  const rootMessage = (disc: InternalDiscussion) =>
    disc.author === 'agent' || !disc.entries.length ? undefined : disc.entries[0].message;
  // Ссылка на тред в запросе сервера: id треда агента (комментарий `a:…` или вопрос `q:…`) или номер корневого сообщения человека
  const refOf = (disc: InternalDiscussion) => (disc.author === 'agent' ? disc.id : rootMessage(disc));
  const byRef = (ref: string | number) =>
    typeof ref === 'string' ? byId(ref) : discs.find(disc => rootMessage(disc) === ref);
  const entryBy = (match: (entry: SentReply) => boolean): {disc: InternalDiscussion; entry: SentReply} | null => {
    for (const disc of discs) {
      const entry = disc.entries.find(match);
      if (entry) return {disc, entry};
    }
    return null;
  };
  const entryByKey = (key: number) => entryBy(entry => entry.key === key);
  const entryByMessage = (message: number) => entryBy(entry => entry.message === message);
  // Сообщение, которого агент ещё не получил: только его человек правит и отменяет
  const pendingOf = (message: number) => {
    const found = entryByMessage(message);
    return found?.entry.state === 'late' ? found : null;
  };
  const discOfMessage = (message: number | undefined) =>
    message === undefined ? undefined : entryByMessage(message)?.disc;

  // Слот непрочитанного: «тред + сообщение человека-адресат + индекс ответа», у слова агента в начале треда —
  // «a<ключ>». Номер сообщения человека однозначно задаёт тред, поэтому второй раз его в слот не пишем. Сквозной
  // нумерации сообщений ещё нет, и слот держит адрес без неё; формат знают только эти две функции
  const startSlot = (key: number) => `a${key}`;
  const answerSlot = (message: number, at: number) => `m${message}:${at}`;
  const noteUnread = (slot: string) => {
    if (!unreadSlots.includes(slot)) unreadSlots.push(slot);
  };
  // Где сейчас стоит сообщение: тред и место среди items, по ним страница ведёт экран. Ищется одним обходом
  // по предикату: им пользуются ответ агента по слоту и сообщение человека по номеру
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
  const slotAt = (slot: string): {thread: number; index: number; text: string} | null => {
    const found = findItem(item => item.type === 'agent' && item.slot === slot);
    if (found?.item.type !== 'agent') return null;
    return {thread: found.thread, index: found.index, text: found.item.text};
  };

  function thread(key: number): Thread | null {
    const disc = byKey(key);
    if (!disc) return null;
    const items: ThreadItem[] = [];
    if (disc.author === 'agent') items.push({type: 'agent', text: disc.text, slot: startSlot(disc.key)});
    for (const entry of disc.entries) {
      items.push({type: 'sent', state: entry.state, id: entry.message, text: entry.text, err: entry.err});
      if (entry.message === undefined) continue;
      const said = answers[entry.message];
      for (const [at, text] of (said || []).entries())
        items.push({type: 'agent', text, slot: answerSlot(entry.message, at)});
      if (entry.state === 'ok' && !said) items.push({type: 'wait'});
    }
    const last = items[items.length - 1];
    const spoken = items.filter((item): item is Exclude<ThreadItem, {type: 'wait'}> => item.type !== 'wait');
    const lastSpoken = spoken[spoken.length - 1];
    return {
      key: disc.key,
      discussion: disc.id,
      id: refOf(disc),
      author: disc.author,
      origin: disc.origin,
      kind: disc.kind,
      group: disc.group,
      file: fileFor(disc),
      ...selectionOf(disc),
      lost: disc.lost,
      line: disc.end,
      // Продолжать разговор не на что, пока агент не ответил; на слово агента без сообщений человека ответить можно сразу
      canReply: items.length > 0 && last.type === 'agent' && disc.status !== 'resolved',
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

  function send(message: SendInput): SendResult {
    const key = nextKey++;
    const client_id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${key}`;
    const entry: SentReply = {
      key,
      message: undefined,
      client_id,
      text: message.text,
      state: 'sending',
      err: undefined,
    };
    let disc = message.thread ? byRef(message.thread) : undefined;
    if (!disc) {
      disc = {
        key: nextKey++,
        id: undefined,
        author: 'human',
        origin: 'human_question',
        kind: message.kind,
        group: null,
        path: message.path,
        side: orNull(message.side),
        start: orNull(message.start),
        end: orNull(message.end),
        code: message.code,
        text: '',
        status: 'open',
        lost: false,
        entries: [],
      };
      discs.push(disc);
    }
    disc.entries.push(entry);
    // Новое сообщение человека снова открывает решённый тред: сервер делает то же при записи сообщения
    disc.status = 'open';
    // payload — то, что страница отправляет серверу: форму записи сообщения знает только модуль
    const payload: MessagePayload = {
      ...selectionOf(message),
      text: message.text,
      thread: message.thread || null,
      client_id,
    };
    if (message.kind) payload.kind = message.kind;
    return {key, rootKey: disc.key, client_id, payload};
  }

  function sent(key: number, res: {id: number; delivered: boolean}): number | null {
    const found = entryByKey(key);
    if (!found) return null;
    found.entry.message = res.id;
    found.entry.state = res.delivered ? 'ok' : 'late';
    if (found.disc.id === undefined && found.disc.entries[0] === found.entry) found.disc.id = `h:${res.id}`;
    return found.disc.key;
  }

  function fail(key: number, err: string): number | null {
    const found = entryByKey(key);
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

  function deliver(delivered: number): number[] {
    const changed: number[] = [];
    for (const disc of discs) {
      for (const entry of disc.entries) {
        if (entry.state === 'late' && entry.message !== undefined && entry.message <= delivered) {
          entry.state = 'ok';
          if (!changed.includes(disc.key)) changed.push(disc.key);
        }
      }
    }
    return changed;
  }

  function reply(answer: {id: number; text: string}, nextCursor?: number): number | null {
    answers[answer.id] = answers[answer.id] || [];
    answers[answer.id].push(answer.text);
    noteUnread(answerSlot(answer.id, answers[answer.id].length - 1));
    if (nextCursor !== undefined) cur = nextCursor;
    else cur++;
    const disc = discOfMessage(answer.id);
    // Ответ агента, как и сообщение человека, снова открывает решённый тред
    if (disc) disc.status = 'open';
    return disc ? disc.key : null;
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

  interface IncomingEntry {
    message: number | undefined;
    client_id: string | undefined;
    text: string;
    state: ReplyState | undefined;
  }

  // Сообщения человека в треде с сервера и ответы агента на них: ответ стоит после сообщения, на которое он дан
  function incomingEntries(inc: ServerDiscussion): {entries: IncomingEntry[]; said: Record<number, string[]>} {
    const entries: IncomingEntry[] = [];
    const said: Record<number, string[]> = {};
    let last: number | null | undefined = null;
    if (inc.author !== 'agent') {
      const raw = inc.id ? +String(inc.id).slice(2) : Number.NaN;
      last = Number.isNaN(raw) ? undefined : raw;
      entries.push({message: last, client_id: inc.client_id, text: inc.text || '', state: inc.state});
    }
    for (const item of inc.replies || []) {
      if (item.author === 'human') {
        last = item.message;
        entries.push({message: item.message, client_id: item.client_id, text: item.text, state: item.state});
      } else if (last !== null && last !== undefined) {
        said[last] = said[last] || [];
        said[last].push(item.text);
      }
    }
    return {entries, said};
  }

  function place(data: TalkInitial): number[] {
    files = data.files || [];
    const fromServer: InternalDiscussion[] = [];
    // Треды, у которых статус пришёл другой: страница перерисует их, ключ блока файла от статуса не зависит
    const statusChanged: number[] = [];
    for (const inc of data.discussions || []) {
      const first = inc.client_id;
      const known =
        (inc.id ? byId(inc.id) : undefined) ||
        (first ? discs.find(item => item.id === undefined && item.entries[0]?.client_id === first) : undefined);
      const disc: InternalDiscussion = known || {
        key: nextKey++,
        id: undefined,
        author: inc.author,
        origin: inc.origin,
        kind: undefined,
        group: null,
        path: null,
        side: null,
        start: null,
        end: null,
        lost: false,
        code: undefined,
        text: '',
        status: 'open',
        entries: [],
      };
      const anchor = inc.anchor;
      Object.assign(disc, {
        id: inc.id,
        author: inc.author,
        origin: inc.origin,
        kind: inc.kind,
        group: inc.group ?? null,
        path: orNull(anchor?.path),
        side: orNull(anchor?.side),
        start: orNull(anchor?.start),
        end: orNull(anchor?.end),
        lost: Boolean(anchor?.lost),
      });
      // Новый комментарий или описание группы: его слово агента ещё никто не видел
      if (!known && inc.author === 'agent') noteUnread(startSlot(disc.key));
      if (inc.code !== undefined) disc.code = inc.code;
      if (inc.author === 'agent') disc.text = inc.text || '';
      if ((disc.status || 'open') !== (inc.status || 'open')) statusChanged.push(disc.key);
      disc.status = inc.status || 'open';
      const {entries, said} = incomingEntries(inc);
      const merged: SentReply[] = entries.map(item => {
        // Номер или client_id: сообщение, отправленное отсюда, узнаётся и до того, как POST message вернул номер
        const known = disc.entries.find(
          old =>
            (old.message !== undefined && old.message === item.message) ||
            (Boolean(item.client_id) && old.client_id === item.client_id),
        );
        if (known) {
          known.message = item.message;
          return known;
        }
        return {
          key: nextKey++,
          message: item.message,
          client_id: item.client_id,
          text: item.text,
          state: item.state || (item.message !== undefined ? 'late' : 'sending'),
          err: undefined,
        };
      });
      disc.entries = [...merged, ...disc.entries.filter(old => !merged.includes(old))];
      // Ответы только дописываются: событие могло принести ответ позже, чем собраны эти данные
      for (const [message, texts] of Object.entries(said)) {
        const messageId = Number(message);
        const had = answers[messageId] || [];
        if (had.length < texts.length) {
          answers[messageId] = texts;
          for (let at = had.length; at < texts.length; at += 1) noteUnread(answerSlot(messageId, at));
        }
      }
      fromServer.push(disc);
    }
    // Комментарий агента, которого нет в новых данных, ушёл после повторного анализа; треды человека не уходят
    discs = [...fromServer, ...discs.filter(disc => !fromServer.includes(disc) && disc.origin === 'human_question')];
    const changed = deliver(data.delivered || 0);
    return [...changed, ...statusChanged.filter(key => !changed.includes(key))];
  }

  // Страница рисует треды с ответами и состоянием, а не внутренние записи
  const threadsOf = (list: InternalDiscussion[]) =>
    list.map(disc => thread(disc.key)).filter((t): t is Thread => t !== null);
  const fileThreads = (file: number) => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) === file));
  const outOfDiff = () => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) < 0));
  // Описание группы — тред под заголовком группы, а не общий тред
  const groupThreads = () =>
    threadsOf(discs.filter(disc => disc.origin === 'annotation_group')).sort((a, b) => (a.group ?? 0) - (b.group ?? 0));
  const group = (index: number) =>
    threadsOf(discs.filter(disc => disc.origin === 'annotation_group' && disc.group === index))[0] ?? null;
  const general = () => threadsOf(discs.filter(disc => disc.path === null && disc.origin !== 'annotation_group'));
  const thinking = () =>
    discs
      .flatMap(disc => disc.entries)
      .filter(
        (entry): entry is SentReply & {message: number} =>
          entry.message !== undefined && entry.state === 'ok' && !answers[entry.message],
      )
      .map(entry => entry.message);
  const messagePlace = (message: number): {thread: number; index: number} | null => {
    const found = findItem(item => item.type === 'sent' && item.id === message);
    return found ? {thread: found.thread, index: found.index} : null;
  };
  const hasLate = () => discs.some(disc => disc.entries.some(entry => entry.state === 'late'));
  const cursor = () => cur;

  // Непрочитанное в порядке прихода; ушедший из данных тред сюда не попадает
  const unread = (): UnreadMessage[] =>
    unreadSlots.flatMap(slot => {
      const at = slotAt(slot);
      return at ? [{slot, ...at}] : [];
    });
  const markRead = (slot: string) => {
    const at = unreadSlots.indexOf(slot);
    if (at < 0) return false;
    unreadSlots.splice(at, 1);
    return true;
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

  // Список панели: «Общие», файлы в заданном порядке чтения, «Вне диффа»; пустые группы не попадают.
  // order — номера файлов в порядке чтения, файлы вне него идут следом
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
    if (out.length) groups.push({kind: 'out', threads: lineOrder(out)});
    return groups;
  }

  // Счётчик тулбара: сколько тредов всего и сколько ждут ответа
  const counts = () => {
    const all = discs.map(disc => thread(disc.key)).filter((t): t is Thread => t !== null);
    return {total: all.length, waiting: all.filter(item => item.waiting).length};
  };

  // Снимок тредов в формате D.discussions: place читает его обратно
  function snapshot(): ServerDiscussion[] {
    const said = (entry: SentReply): DiscussionReply[] =>
      (entry.message !== undefined ? answers[entry.message] || [] : []).map(text => ({author: 'agent' as const, text}));
    return discs.map(disc => {
      const replies: DiscussionReply[] = disc.entries.flatMap(entry => [
        {
          author: 'human' as const,
          text: entry.text,
          message: entry.message,
          client_id: entry.client_id,
          state: entry.state,
        },
        ...said(entry),
      ]);
      const item: ServerDiscussion = {
        id: disc.id,
        author: disc.author,
        origin: disc.origin,
        group: disc.group ?? undefined,
        anchor: {path: disc.path, side: disc.side, start: disc.start, end: disc.end, lost: Boolean(disc.lost)},
        code: disc.code,
        status: disc.status || 'open',
      };
      if (disc.kind) item.kind = disc.kind;
      if (disc.author === 'agent') return {...item, text: disc.text, replies};
      // У вопроса человека первое сообщение — сам вопрос: оно идёт в text, а не в replies
      const [first, ...rest] = replies;
      return {...item, text: first?.text || '', client_id: first?.client_id, replies: rest};
    });
  }

  if (initial) {
    place(initial);
    cur = (initial.replies || []).length;
    // Начальная страница — не «пришло при открытой странице»: после перезагрузки всё прочитано
    unreadSlots = [];
  }

  return {
    select,
    send,
    sent,
    fail,
    cancel,
    edit,
    pendingText,
    deliver,
    reply,
    setStatus,
    place,
    thread,
    group,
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
    cursor,
    snapshot,
  };
}
