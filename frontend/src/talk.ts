// Логика Переписки страницы без DOM: бандлится в page.js, а тесты node импортируют этот модуль напрямую.
// Источник — список обсуждений страницы (D.discussions, схема в docs/discussions.md): модуль сам добавляет в него
// свежие фрагменты и ответы агента, и из его списка рисуются и панель, и обсуждения под строками.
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

export interface NotePayload extends Selection {
  text: string;
  thread: string | number | null;
  client_id: string;
  kind?: DiscussionKind;
}

export interface SendResult {
  key: number;
  rootKey: number;
  client_id: string;
  payload: NotePayload;
}

export type ThreadItem =
  | {type: 'agent'; text: string}
  | {type: 'sent'; state: ReplyState; id: number | undefined; text: string; err: string | undefined}
  | {type: 'wait'};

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
  send(note: SendInput): SendResult;
  sent(key: number, res: {id: number; delivered: boolean}): number | null;
  fail(key: number, err: string): number | null;
  // Отмена и правка фрагмента, которого агент ещё не получил: полученный меняет уже агент в чате
  cancel(note: number): number | null;
  edit(note: number, text: string): number | null;
  // Текст фрагмента в очереди — его страница показывает в поповере правки
  pendingText(note: number): string | null;
  deliver(delivered: number): number[];
  reply(answer: {id: number; text: string}, nextCursor?: number): number | null;
  setStatus(
    key: number,
    status: DiscussionStatus,
  ): {id: string; status: DiscussionStatus; was: DiscussionStatus} | null;
  place(data: TalkInitial): number[];
  thread(key: number): Thread | null;
  // Ветка группы аннотации по номеру группы в D.ann.groups
  group(index: number): Thread | null;
  fileThreads(file: number): Thread[];
  outOfDiff(): Thread[];
  general(): Thread[];
  listing(order: number[]): ListingGroup[];
  counts(): {total: number; waiting: number};
  thinking(): number[];
  hasLate(): boolean;
  cursor(): number;
  snapshot(): ServerDiscussion[];
}

interface SentReply {
  key: number;
  note: number | undefined;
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

// Выделение Фрагмента: где он стоит и какой код захвачен; остальное (текст, ветка, состояние) к выделению не относится
export const selectionOf = (src: Partial<Selection>): Selection => ({
  path: src.path ?? null,
  side: src.side,
  start: src.start,
  end: src.end,
  code: src.code,
});

// Состояния фрагмента, при которых человек ждёт ответа: fail ответа не ждёт
const WAITING: ReplyState[] = ['sending', 'late', 'ok'];
const orNull = <T>(value: T | null | undefined): T | null => (value === undefined ? null : value);

export function createTalk(initial?: TalkInitial): TalkApi {
  let files: AnalysisFile[] = [];
  // Обсуждение: {key, id, author, origin, path, side, start, end, lost, code, text, status, entries}.
  // status — open или resolved, на стороне сервера он хранится по id обсуждения.
  // text — слово агента, с которого начат комментарий аннотации; entries — реплики человека по порядку
  // ({key, note, client_id, text, state, err}), у вопроса человека первая из них — сам вопрос.
  // Сначала идут обсуждения с сервера, за ними — отправленные здесь и ещё не вернувшиеся с него
  let discs: InternalDiscussion[] = [];
  // Ответы агента по номеру фрагмента, на который он ответил: ответ приходит раньше номера и раньше новых данных
  const answers: Record<number, string[]> = {};
  let cur = 0;
  let nextKey = 1;

  const fileOfSelection = (sel: {path: string | null; side?: Side | null}) =>
    files.findIndex(f => pathOf(f, sel.side) === sel.path);
  const fileFor = (disc: InternalDiscussion) => (disc.path === null ? -1 : fileOfSelection(disc));
  const byKey = (key: number) => discs.find(disc => disc.key === key);
  const byId = (id: string) => discs.find(disc => disc.id === id);
  const rootNote = (disc: InternalDiscussion) =>
    disc.author === 'agent' || !disc.entries.length ? undefined : disc.entries[0].note;
  // Ссылка на ветку в запросе сервера: id обсуждения агента (комментарий `a:…` или вопрос `q:…`) или номер корневого фрагмента человека
  const refOf = (disc: InternalDiscussion) => (disc.author === 'agent' ? disc.id : rootNote(disc));
  const byRef = (ref: string | number) =>
    typeof ref === 'string' ? byId(ref) : discs.find(disc => rootNote(disc) === ref);
  const entryBy = (match: (entry: SentReply) => boolean): {disc: InternalDiscussion; entry: SentReply} | null => {
    for (const disc of discs) {
      const entry = disc.entries.find(match);
      if (entry) return {disc, entry};
    }
    return null;
  };
  const entryByKey = (key: number) => entryBy(entry => entry.key === key);
  const entryByNote = (note: number) => entryBy(entry => entry.note === note);
  // Фрагмент, которого агент ещё не получил: только его человек правит и отменяет
  const pendingOf = (note: number) => {
    const found = entryByNote(note);
    return found?.entry.state === 'late' ? found : null;
  };
  const discOfNote = (note: number | undefined) => (note === undefined ? undefined : entryByNote(note)?.disc);

  function thread(key: number): Thread | null {
    const disc = byKey(key);
    if (!disc) return null;
    const items: ThreadItem[] = [];
    if (disc.author === 'agent') items.push({type: 'agent', text: disc.text});
    for (const entry of disc.entries) {
      items.push({type: 'sent', state: entry.state, id: entry.note, text: entry.text, err: entry.err});
      const said = entry.note === undefined ? undefined : answers[entry.note];
      for (const text of said || []) items.push({type: 'agent', text});
      if (entry.note !== undefined && entry.state === 'ok' && !said) items.push({type: 'wait'});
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
      // Продолжать разговор не на что, пока агент не ответил; на слово агента без реплик человека ответить можно сразу
      canReply: items.length > 0 && last.type === 'agent' && disc.status !== 'resolved',
      resolved: disc.status === 'resolved',
      text: spoken.length ? spoken[0].text : '',
      replies: Math.max(spoken.length - 1, 0),
      last: lastSpoken && lastSpoken.type === 'agent' ? 'agent' : 'human',
      // Ветка ждёт ответа, чьего бы то ни было: последнее слово за человеком, и он не получил ответа, или открытый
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

  // Выделение с путём: из страницы приходит индекс файла и сторона, из ветки — уже путь
  function select(src: SelectInput): SelectedSpan {
    const file = src.file !== undefined ? src.file : fileOfSelection({path: src.path ?? null, side: src.side});
    const path = src.path !== undefined ? src.path : pathOf(files[file], src.side);
    return {file, ...selectionOf({...src, path})};
  }

  function send(note: SendInput): SendResult {
    const key = nextKey++;
    const client_id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${key}`;
    const entry: SentReply = {
      key,
      note: undefined,
      client_id,
      text: note.text,
      state: 'sending',
      err: undefined,
    };
    let disc = note.thread ? byRef(note.thread) : undefined;
    if (!disc) {
      disc = {
        key: nextKey++,
        id: undefined,
        author: 'human',
        origin: 'human_question',
        kind: note.kind,
        group: null,
        path: note.path,
        side: orNull(note.side),
        start: orNull(note.start),
        end: orNull(note.end),
        code: note.code,
        text: '',
        status: 'open',
        lost: false,
        entries: [],
      };
      discs.push(disc);
    }
    disc.entries.push(entry);
    // Новая реплика человека возвращает решённое обсуждение в открытые: сервер делает то же при записи фрагмента
    disc.status = 'open';
    // payload — то, что страница отправляет серверу: форму записи фрагмента знает только модуль
    const payload: NotePayload = {
      ...selectionOf(note),
      text: note.text,
      thread: note.thread || null,
      client_id,
    };
    if (note.kind) payload.kind = note.kind;
    return {key, rootKey: disc.key, client_id, payload};
  }

  function sent(key: number, res: {id: number; delivered: boolean}): number | null {
    const found = entryByKey(key);
    if (!found) return null;
    found.entry.note = res.id;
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

  // Менять можно только фрагмент, которого агент ещё не получил: «late» и есть ожидание в очереди
  function cancel(note: number): number | null {
    const found = pendingOf(note);
    if (!found) return null;
    const {disc, entry} = found;
    disc.entries = disc.entries.filter(item => item !== entry);
    // Обсуждение человека без реплик исчезает целиком; у обсуждения агента остаётся его слово
    if (!disc.entries.length && disc.author === 'human') discs = discs.filter(item => item !== disc);
    return disc.key;
  }

  function edit(note: number, text: string): number | null {
    const found = pendingOf(note);
    if (!found) return null;
    found.entry.text = text;
    return found.disc.key;
  }

  const pendingText = (note: number) => pendingOf(note)?.entry.text ?? null;

  function deliver(delivered: number): number[] {
    const changed: number[] = [];
    for (const disc of discs) {
      for (const entry of disc.entries) {
        if (entry.state === 'late' && entry.note !== undefined && entry.note <= delivered) {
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
    if (nextCursor !== undefined) cur = nextCursor;
    else cur++;
    const disc = discOfNote(answer.id);
    // Ответ агента, как и реплика человека, возвращает решённое обсуждение в открытые
    if (disc) disc.status = 'open';
    return disc ? disc.key : null;
  }

  // Статус обсуждения: меняется здесь сразу, а страница шлёт серверу {id, status} из ответа.
  // Обсуждение без id сервер ещё не знает: статус ему не ставится — null
  function setStatus(key: number, status: DiscussionStatus) {
    const disc = byKey(key);
    if (!disc || disc.id === undefined) return null;
    const was = disc.status;
    disc.status = status;
    return {id: disc.id, status, was};
  }

  interface IncomingEntry {
    note: number | undefined;
    client_id: string | undefined;
    text: string;
    state: ReplyState | undefined;
  }

  // Реплики человека обсуждения с сервера и ответы агента на них: ответ стоит после реплики, на которую он дан
  function incomingEntries(inc: ServerDiscussion): {entries: IncomingEntry[]; said: Record<number, string[]>} {
    const entries: IncomingEntry[] = [];
    const said: Record<number, string[]> = {};
    let last: number | null | undefined = null;
    if (inc.author !== 'agent') {
      const raw = inc.id ? +String(inc.id).slice(2) : Number.NaN;
      last = Number.isNaN(raw) ? undefined : raw;
      entries.push({note: last, client_id: inc.client_id, text: inc.text || '', state: inc.state});
    }
    for (const item of inc.replies || []) {
      if (item.author === 'human') {
        last = item.note;
        entries.push({note: item.note, client_id: item.client_id, text: item.text, state: item.state});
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
    // Обсуждения, у которых статус пришёл другой: страница перерисует их ветки, ключ блока файла от статуса не зависит
    const statusChanged: number[] = [];
    for (const inc of data.discussions || []) {
      const first = inc.client_id;
      const disc: InternalDiscussion = (inc.id ? byId(inc.id) : undefined) ||
        (first ? discs.find(item => item.id === undefined && item.entries[0]?.client_id === first) : undefined) || {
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
      if (inc.code !== undefined) disc.code = inc.code;
      if (inc.author === 'agent') disc.text = inc.text || '';
      if ((disc.status || 'open') !== (inc.status || 'open')) statusChanged.push(disc.key);
      disc.status = inc.status || 'open';
      const {entries, said} = incomingEntries(inc);
      const merged: SentReply[] = entries.map(item => {
        // Номер или client_id: фрагмент, отправленный отсюда, узнаётся и до того, как POST note вернул номер
        const known = disc.entries.find(
          old =>
            (old.note !== undefined && old.note === item.note) ||
            (Boolean(item.client_id) && old.client_id === item.client_id),
        );
        if (known) {
          known.note = item.note;
          return known;
        }
        return {
          key: nextKey++,
          note: item.note,
          client_id: item.client_id,
          text: item.text,
          state: item.state || (item.note !== undefined ? 'late' : 'sending'),
          err: undefined,
        };
      });
      disc.entries = [...merged, ...disc.entries.filter(old => !merged.includes(old))];
      // Ответы только дописываются: событие могло принести ответ позже, чем собраны эти данные
      for (const [note, texts] of Object.entries(said)) {
        const noteId = Number(note);
        if (!answers[noteId] || answers[noteId].length < texts.length) answers[noteId] = texts;
      }
      fromServer.push(disc);
    }
    // Комментарий агента, которого нет в новых данных, ушёл после повторного анализа; ветки человека не уходят
    discs = [...fromServer, ...discs.filter(disc => !fromServer.includes(disc) && disc.origin === 'human_question')];
    const changed = deliver(data.delivered || 0);
    return [...changed, ...statusChanged.filter(key => !changed.includes(key))];
  }

  // Страница рисует ветки — обсуждения с ответами и состоянием, а не внутренние записи
  const threadsOf = (list: InternalDiscussion[]) =>
    list.map(disc => thread(disc.key)).filter((t): t is Thread => t !== null);
  const fileThreads = (file: number) => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) === file));
  const outOfDiff = () => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) < 0));
  // Описание группы — ветка под заголовком группы, а не общее обсуждение
  const groupThreads = () =>
    threadsOf(discs.filter(disc => disc.origin === 'annotation_group')).sort((a, b) => (a.group ?? 0) - (b.group ?? 0));
  const group = (index: number) =>
    threadsOf(discs.filter(disc => disc.origin === 'annotation_group' && disc.group === index))[0] ?? null;
  const general = () => threadsOf(discs.filter(disc => disc.path === null && disc.origin !== 'annotation_group'));
  const thinking = () =>
    discs
      .flatMap(disc => disc.entries)
      .filter(
        (entry): entry is SentReply & {note: number} =>
          entry.note !== undefined && entry.state === 'ok' && !answers[entry.note],
      )
      .map(entry => entry.note);
  const hasLate = () => discs.some(disc => disc.entries.some(entry => entry.state === 'late'));
  const cursor = () => cur;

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

  // Счётчик тулбара: сколько обсуждений всего и сколько ветвей ждут ответа
  const counts = () => {
    const all = discs.map(disc => thread(disc.key)).filter((t): t is Thread => t !== null);
    return {total: all.length, waiting: all.filter(item => item.waiting).length};
  };

  // Снимок обсуждений в формате D.discussions: place читает его обратно
  function snapshot(): ServerDiscussion[] {
    const said = (entry: SentReply): DiscussionReply[] =>
      (entry.note !== undefined ? answers[entry.note] || [] : []).map(text => ({author: 'agent' as const, text}));
    return discs.map(disc => {
      const replies: DiscussionReply[] = disc.entries.flatMap(entry => [
        {author: 'human' as const, text: entry.text, note: entry.note, client_id: entry.client_id, state: entry.state},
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
      // У вопроса человека первая реплика — сам вопрос: она идёт в text, а не в replies
      const [first, ...rest] = replies;
      return {...item, text: first?.text || '', client_id: first?.client_id, replies: rest};
    });
  }

  if (initial) {
    place(initial);
    cur = (initial.replies || []).length;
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
    hasLate,
    cursor,
    snapshot,
  };
}
