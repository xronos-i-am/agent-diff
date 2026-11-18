// Чистые функции форматирования и модели отображения данных страницы без DOM.
import type {Thread} from './talk.ts';
import * as fileToc from './toc.ts';
import type {AnalysisFile, CategoryKey, MovePair, PageData, Side} from './types.ts';

export const ROLE_LABELS: Record<string, string> = {
  same: 'то же самое',
  differs: 'отличается',
};

export const TAB_LABELS = {
  talk: 'Треды',
  order: 'Порядок чтения',
  tree: 'Дерево',
} as const;

export type PanelTab = keyof typeof TAB_LABELS;

export const label = (f: Pick<AnalysisFile, 'old' | 'new'>): string =>
  f.old && f.new && f.old !== f.new ? `${f.old} → ${f.new}` : fileToc.filePath(f);

export function stat(f: AnalysisFile): string {
  let s = `+${f.add ?? 0} −${f.del ?? 0}`;
  if (f.moved_add || f.moved_del) s += ` · перенесено +${f.moved_add ?? 0} −${f.moved_del ?? 0}`;
  if (f.status === 'A') s += ' · новый';
  if (f.status === 'R' && f.old !== f.new) s += ` · переименован, сходство ${f.sim}%`;
  if (f.detail) s += ` · ${f.detail}`;
  return s;
}

export const plural = (n: number): string =>
  n % 10 === 1 && n % 100 !== 11
    ? 'сообщение'
    : [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100)
      ? 'сообщения'
      : 'сообщений';

// Ссылка на тред для панели: у треда человека — номер корневого сообщения, у треда агента — его id;
// у не дошедшего до сервера треда ссылки нет
export const threadRef = (t: Pick<Thread, 'id' | 'author'>): string =>
  t.id === undefined ? '' : t.author === 'agent' ? String(t.id) : `#${t.id}`;

// Сколько ссылок на сообщения видно в панели: за началом треда ведёт ссылка на тред, за ранними
// сообщениями — только «…», поэтому длинный тред не растягивает панель
export const MAX_MESSAGE_LINKS = 2;

export interface MessageLink {
  // Место сообщения среди items треда: по нему страница находит блок сообщения в треде
  index: number;
  id: number | undefined;
  // Провалившаяся отправка: в треде она помечена ✗, и в панели её нельзя выдавать за ожидающую доставки
  failed: boolean;
  text: string;
}

// Ссылки на сообщения под ссылкой на тред: все сообщения человека, кроме первого, — оно и есть ссылка на тред.
// У решённого треда сообщения не нарисованы, и вести к ним некуда
export function messageLinks(t: Pick<Thread, 'resolved' | 'items'>): {links: MessageLink[]; hidden: number} {
  if (t.resolved) return {links: [], hidden: 0};
  const all: MessageLink[] = [];
  t.items.forEach((item, index) => {
    if (index > 0 && item.type === 'sent') {
      all.push({index, id: item.id, failed: item.state === 'fail', text: item.text});
    }
  });
  return {links: all.slice(-MAX_MESSAGE_LINKS), hidden: Math.max(all.length - MAX_MESSAGE_LINKS, 0)};
}

// :12, :30–34, −:12 для стороны old, «шапка» у файла без строки; у общего треда места нет
export function lineLabel(t: Pick<Thread, 'path' | 'side' | 'start' | 'end'>): string {
  if (t.path === null) return '';
  if (t.start === null || t.start === undefined) return 'шапка';
  return `${t.side === 'old' ? '−' : ''}:${t.start}${t.end !== null && t.end !== undefined && t.end !== t.start ? `–${t.end}` : ''}`;
}

// У фрагмента удалённого файла строк нет: остаются путь и сторона
export function where(p: {
  path: string | null;
  side?: Side | null;
  start?: number | null;
  end?: number | null;
}): string {
  if (p.path === null || p.path === undefined) return 'без строки';
  return `${p.path} ${p.side}${p.start === null || p.start === undefined ? '' : `:${p.start}${p.end !== p.start ? `–${p.end}` : ''}`}`;
}

// Вычитка: файл markdown, а не правка
export const isDoc = (f: AnalysisFile, d: Pick<PageData, 'live'>): boolean =>
  d.live?.doc != null && /\.(md|markdown)$/i.test(f.new || '') && (f.lines?.length ?? 0) > 0;

export const pairSide = (p: MovePair, side: Side): [string, number, number] =>
  side === 'old' ? [p.from, p.from_start, p.from_end] : [p.to, p.to_start, p.to_end];

export const sidePath = (f: Pick<AnalysisFile, 'old' | 'new'>, side: Side): string | null =>
  side === 'old' ? f.old : f.new;

export function movedTitle(pairs: MovePair[], side: Side, path: string | null, n: number): string {
  for (const p of pairs) {
    if (side === 'old' && p.from === path && p.from_start <= n && n <= p.from_end)
      return `перенесено в ${p.to}:${p.to_start}–${p.to_end}`;
    if (side === 'new' && p.to === path && p.to_start <= n && n <= p.to_end)
      return `перенесено из ${p.from}:${p.from_start}–${p.from_end}`;
  }
  return side === 'old' ? 'перенесено (строка ушла в другое место)' : 'перенесено (строка пришла из другого места)';
}

export interface ReadingListThemeGroup {
  kind: 'theme';
  title: string;
  items: Array<{index: number; title: string; count: number}>;
}

export interface ReadingListFlatGroup {
  kind: 'item';
  index: number;
  title: string;
  count: number;
}

export type ReadingListEntry = ReadingListThemeGroup | ReadingListFlatGroup;

export function buildReadingList(groups: PageData['ann']['groups']): ReadingListEntry[] {
  const numbers = fileToc.outline(groups);
  const out: ReadingListEntry[] = [];
  let k = 0;
  while (k < groups.length) {
    const theme = numbers[k].theme;
    if (!theme) {
      out.push({
        kind: 'item',
        index: k,
        title: groups[k].title || '',
        count: (groups[k].files || []).length,
      });
      k += 1;
      continue;
    }
    const items: Array<{index: number; title: string; count: number}> = [];
    do {
      items.push({
        index: k,
        title: groups[k].title || '',
        count: (groups[k].files || []).length,
      });
      k += 1;
    } while (k < groups.length && !numbers[k].theme && groups[k].theme);
    out.push({kind: 'theme', title: theme, items});
  }
  return out;
}

// Ключ хранения состояния открытости файла при пересборке (rebuild)
export const fileOpenKey = (f: Pick<AnalysisFile, 'old' | 'new' | 'key'>, fallbackIdx: number): string =>
  f.key || `${fileToc.filePath(f)}:${fallbackIdx}`;

export function computeInitialOpen(
  data: PageData,
  categories: Record<CategoryKey, string>,
): {openByKey: Map<string, boolean>; patchByPath: Map<string, {patch: string | undefined; open: boolean}>} {
  const openByKey = new Map<string, boolean>();
  const patchByPath = new Map<string, {patch: string | undefined; open: boolean}>();
  const placed = new Set<number>();

  for (const g of data.ann.groups) {
    for (const x of g.files || []) {
      placed.add(x.file);
      const f = data.files[x.file];
      if (!f) continue;
      const open = f.open !== undefined ? f.open : x.role !== 'same';
      openByKey.set(fileOpenKey(f, x.file), open);
      patchByPath.set(fileToc.filePath(f), {patch: f.patch, open});
    }
  }
  data.files.forEach((f, i) => {
    if (placed.has(i) || !((f.category || '') in categories)) return;
    const open = f.open !== undefined ? f.open : false;
    openByKey.set(fileOpenKey(f, i), open);
    patchByPath.set(fileToc.filePath(f), {patch: f.patch, open});
  });
  return {openByKey, patchByPath};
}
