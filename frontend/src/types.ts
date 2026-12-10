export type Side = 'old' | 'new';

export type CategoryKey = 'renamed' | 'nocontent' | 'deleted' | 'binary' | 'generated' | 'read';

export type DiscussionStatus = 'open' | 'resolved';

// Вид обращения человека в треде: пока только фидбек владельцу скилла
export type DiscussionKind = 'feedback';

// Действие кнопки: publish — итог треда в PR/MR, create_issue — issue из черновика, write_draft — черновик на просмотр
export type DiscussionAction = 'publish' | 'create_issue' | 'write_draft';

export type ReplyState = 'sending' | 'late' | 'ok' | 'fail';

// Вложение сообщения: url — data URI у вставленной картинки до отправки и относительный images/<имя> у сохранённой
export interface MessageImage {
  url: string;
  mime: string;
  name: string;
}

export interface AnalysisFile {
  status?: string;
  old: string | null;
  new: string | null;
  category?: CategoryKey | string;
  add?: number;
  del?: number;
  moved_add?: number;
  moved_del?: number;
  moved_old?: number[];
  moved_new?: number[];
  sim?: number;
  detail?: string;
  binary?: boolean;
  patch?: string;
  view?: string;
  lines?: string[];
  key?: string;
  open?: boolean;
  truncated?: {
    hunks: number;
    lines: number;
  };
}

export interface GroupFile {
  file: number;
  role?: string;
  note?: string;
}

export interface AnnotationGroup {
  title?: string;
  description?: string;
  description_id?: number;
  theme?: string;
  // Синтетическая группа страницы («Без группы»): треда у неё нет
  placeholder?: boolean;
  files?: GroupFile[];
}

export interface AnnotationData {
  summary: string;
  groups: AnnotationGroup[];
}

export interface MovePair {
  from: string;
  from_start: number;
  from_end: number;
  to: string;
  to_start: number;
  to_end: number;
}

export interface Anchor {
  path: string | null;
  side: Side | null;
  start: number | null;
  end: number | null;
  lost?: boolean;
  // Строки якоря изменились или удалены в новом снимке: тред показывает бейдж «устарело» и цитату прежних строк
  outdated?: boolean;
}

// Открытый inline-тред PR/MR, импортированный сервером: его сообщения не входят в сквозную нумерацию #N
export interface ExternalMessage {
  id: string;
  author: string;
  body: string;
  created_at?: string;
  url?: string;
}

export interface ExternalThread {
  // gh:<id> или gl:<id>: этим же ключом живёт локальный статус «решено»
  id: string;
  source: 'github' | 'gitlab';
  url?: string;
  // Строки треда в актуальном диффе нет: карточка стоит в шапке файла
  outdated: boolean;
  // Тред зарезолвили в PR/MR после импорта: локальная копия остаётся, статус не меняется
  resolved_externally: boolean;
  messages: ExternalMessage[];
}

export interface DiscussionReply {
  id?: number;
  author: 'human' | 'agent';
  text: string;
  reply_to?: number;
  client_id?: string;
  state?: ReplyState;
  images?: MessageImage[];
  // Мягко удалённое сообщение агента: видно на странице серым, но не участвует в работе
  deleted?: boolean;
}

export interface ServerDiscussion {
  // Целый номер корневого сообщения или внешний id импортированного треда
  id?: number | string;
  author: 'human' | 'agent';
  origin: string;
  // Импортированный из PR/MR тред: верхняя секция карточки и независимый локальный статус
  external?: ExternalThread;
  // Номер корня локальной переписки в импортированном треде
  local_id?: number;
  // Номер группы аннотации у треда с origin «annotation_group»
  group?: number;
  anchor?: Anchor;
  code?: string;
  // Границы выделения в строках code: номер первого символа в первой строке и последнего — в последней
  // (1-based, конец включительно)
  start_col?: number | null;
  end_col?: number | null;
  // Выделенный текст фрагмента: в треде и агенту вместо целых строк
  fragment?: string;
  text?: string;
  client_id?: string;
  state?: ReplyState;
  status?: DiscussionStatus;
  // Вид обращения человека: «feedback» — претензия или пожелание владельцу скилла
  kind?: DiscussionKind;
  images?: MessageImage[];
  // Корень треда мягко удалён агентом: серый в треде с живым ответом
  deleted?: boolean;
  replies?: DiscussionReply[];
}

export interface PageData {
  title: string;
  repo: string;
  old: string;
  head: string;
  range?: string;
  // PR или MR, когда разбор по нему: кнопка «В PR/MR» и обновление обсуждений есть только здесь
  review?: {kind: 'pr' | 'mr'; number: number; host?: string; repo?: string} | null;
  analyzed?: string;
  rules?: string | null;
  // Названия разделов тредов: их отдаёт сервер, а страница только подставляет
  titles: {general: string; group: string; out: string};
  // Адрес формы фидбека: кнопка тулбара ведёт на него в сохранённой странице
  feedback?: string;
  // Репозиторий самого скилла, а не разбираемый: рядом с фидбеком стоит ссылка на него
  feedback_repo?: string;
  // Запущенная версия agent-diff: сервер читает её один раз при старте процесса
  app_version?: string;
  version: string;
  exported?: boolean;
  live?: {doc?: unknown} | null;
  delivered?: number;
  files: AnalysisFile[];
  ann: AnnotationData;
  pairs: MovePair[];
  discussions?: ServerDiscussion[];
  env?: Array<{problem: string; impact: string}>;
}
