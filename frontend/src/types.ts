export type Side = 'old' | 'new';

export type CategoryKey = 'renamed' | 'nocontent' | 'deleted' | 'binary' | 'generated' | 'read';

export type DiscussionStatus = 'open' | 'resolved';

// Вид обращения человека в обсуждении: пока только фидбек владельцу скилла
export type DiscussionKind = 'feedback';

export type ReplyState = 'sending' | 'late' | 'ok' | 'fail';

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
  fresh?: number[];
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
  id?: string;
  title?: string;
  description?: string;
  theme?: string;
  // Синтетическая группа страницы («Без группы»): ветки обсуждения у неё нет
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
}

export interface DiscussionReply {
  author: 'human' | 'agent';
  text: string;
  note?: number;
  client_id?: string;
  state?: ReplyState;
}

export interface ServerDiscussion {
  id?: string;
  author: 'human' | 'agent';
  origin: string;
  // Номер группы аннотации у обсуждения с origin «annotation_group»
  group?: number;
  anchor?: Anchor;
  code?: string;
  text?: string;
  client_id?: string;
  state?: ReplyState;
  status?: DiscussionStatus;
  // Вид обращения человека: «feedback» — претензия или пожелание владельцу скилла
  kind?: DiscussionKind;
  replies?: DiscussionReply[];
}

export interface PageData {
  title: string;
  repo: string;
  old: string;
  head: string;
  range?: string;
  // PR или MR, когда разбор по нему: кнопка «В PR/MR» в ветках есть только здесь
  review?: {kind: 'pr' | 'mr'; number: number} | null;
  analyzed?: string;
  rules?: string | null;
  // Названия разделов обсуждений: их отдаёт сервер, а страница только подставляет
  titles: {general: string; group: string; out: string};
  // Адрес формы фидбека: кнопка тулбара ведёт на него в сохранённой странице
  feedback?: string;
  version: number;
  exported?: boolean;
  live?: {doc?: unknown} | null;
  delivered?: number;
  files: AnalysisFile[];
  ann: AnnotationData;
  pairs: MovePair[];
  discussions?: ServerDiscussion[];
  replies?: Array<{id: number; text: string}>;
  env?: Array<{problem: string; impact: string}>;
}
