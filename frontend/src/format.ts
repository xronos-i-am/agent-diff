// Чистые функции форматирования и модели отображения данных страницы без DOM.
import type {ReaskState, Thread} from './talk.ts';
import * as fileToc from './toc.ts';
import type {AnalysisFile, AnnotationGroup, CategoryKey, MessageImage, MovePair, PageData, Side} from './types.ts';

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

const pluralize = (n: number, [one, few, many]: readonly [string, string, string]): string =>
  n % 10 === 1 && n % 100 !== 11 ? one : [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100) ? few : many;

export const plural = (n: number): string => pluralize(n, ['сообщение', 'сообщения', 'сообщений']);

// Склонение «изображение» для заглушки сообщения, у которого есть только вложения
export const imagePlural = (n: number): string => pluralize(n, ['изображение', 'изображения', 'изображений']);

// Пустой текст сообщения с картинками панель показывает числом вложений, а не пустой строкой
export const previewText = (text: string, images?: MessageImage[]): string =>
  text || (images?.length ? `${images.length} ${imagePlural(images.length)}` : '');

// Сколько ссылок на сообщения видно в панели: за началом треда ведёт главная строка, за ранними
// сообщениями — только «…», поэтому длинный тред не растягивает панель
export const MAX_MESSAGE_LINKS = 2;

export interface MessageLink {
  // Место сообщения среди items треда: по нему страница находит блок сообщения в треде
  index: number;
  author: 'human' | 'agent';
  id: number | undefined;
  // Провалившаяся отправка: в треде она помечена ✗, и в панели её нельзя выдавать за ожидающую доставки
  failed: boolean;
  text: string;
}

// Ссылки на последние сообщения любого автора под главной строкой треда: у решённого треда сообщения свёрнуты
export function messageLinks(t: Pick<Thread, 'resolved' | 'items'>): {links: MessageLink[]; hidden: number} {
  if (t.resolved) return {links: [], hidden: 0};
  const all: MessageLink[] = [];
  t.items.forEach((item, index) => {
    if (index === 0 || item.type === 'wait') return;
    if (item.type === 'sent') {
      all.push({
        index,
        author: 'human',
        id: item.id,
        failed: item.state === 'fail',
        text: previewText(item.text, item.images),
      });
    } else {
      all.push({index, author: 'agent', id: item.id, failed: false, text: previewText(item.text, item.images)});
    }
  });
  return {links: all.slice(-MAX_MESSAGE_LINKS), hidden: Math.max(all.length - MAX_MESSAGE_LINKS, 0)};
}

// Якорь без строк — файл целиком: сторон в подписи нет, остаётся путь
export function where(p: {
  path: string | null;
  side?: Side | null;
  start?: number | null;
  end?: number | null;
}): string {
  if (p.path === null || p.path === undefined) return 'без строки';
  if (p.start === null || p.start === undefined) return p.path;
  return `${p.path} ${p.side}:${p.start}${p.end !== p.start ? `–${p.end}` : ''}`;
}

// Вычитка: страница показывает документы целиком, а не правки
export const docMode = (d: Pick<PageData, 'live'>): boolean => d.live?.doc != null;

// Режим разбора для бейджа в тулбаре: рабочее дерево (local) или фиксированная ревизия (remote)
export type PageMode = 'local' | 'remote';
export const pageMode = (d: Pick<PageData, 'live'>): PageMode => (d.live ? 'local' : 'remote');

// Доля левой колонки диффа по положению указателя: 15–85% с шагом 0.1%, за полосой — ближний предел
export function clampSplit(clientX: number, rectLeft: number, rectWidth: number): number {
  if (!(rectWidth > 0)) return 50;
  const pct = ((clientX - rectLeft) / rectWidth) * 100;
  return Math.round(Math.min(85, Math.max(15, pct)) * 10) / 10;
}

// Вычитка: файл markdown, а не правка
export const isDoc = (f: AnalysisFile, d: Pick<PageData, 'live'>): boolean =>
  docMode(d) && /\.(md|markdown)$/i.test(f.new || '') && (f.lines?.length ?? 0) > 0;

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

// Ключ карточки файла и состояния открытости: стабилен по пути файла, чтобы правка содержимого не размонтировала карточку
export const fileOpenKey = (f: Pick<AnalysisFile, 'old' | 'new'>, fallbackIdx: number): string =>
  fileToc.filePath(f) || `:${fallbackIdx}`;

export function computeInitialOpen(data: PageData, categories: Record<CategoryKey, string>): Map<string, boolean> {
  const openByKey = new Map<string, boolean>();
  const placed = new Set<number>();

  for (const g of data.ann.groups) {
    for (const x of g.files || []) {
      placed.add(x.file);
      const f = data.files[x.file];
      if (!f) continue;
      const open = f.open !== undefined ? f.open : x.role !== 'same';
      openByKey.set(fileOpenKey(f, x.file), open);
    }
  }
  data.files.forEach((f, i) => {
    if (placed.has(i) || !((f.category || '') in categories)) return;
    const open = f.open !== undefined ? f.open : false;
    openByKey.set(fileOpenKey(f, i), open);
  });
  return openByKey;
}

// Перенос состояния открытости при пересборке (rebuild): ручное сворачивание и раскрытие сохраняются даже при смене patch
export function mergeOpenState(
  prevOpen: Map<string, boolean>,
  nextData: PageData,
  categories: Record<CategoryKey, string>,
): Map<string, boolean> {
  const defaults = computeInitialOpen(nextData, categories);
  const nextOpen = new Map<string, boolean>();
  nextData.files.forEach((f, i) => {
    const k = fileOpenKey(f, i);
    if (prevOpen.has(k)) nextOpen.set(k, prevOpen.get(k) as boolean);
    else nextOpen.set(k, defaults.get(k) ?? (f.open !== undefined ? f.open : true));
  });
  return nextOpen;
}

export interface DisplayGroupsOptions {
  view: boolean;
  agentOff: string | null;
  reanalyzing: boolean;
}

export const PLACEHOLDER_THINKING = 'Агент думает';
export const PLACEHOLDER_IDLE = 'Ещё не описаны агентом';

export function displayGroups(groups: AnnotationGroup[], opts: DisplayGroupsOptions): AnnotationGroup[] {
  const {view, agentOff, reanalyzing} = opts;
  const nonEmpty = groups.filter(g => (g.files?.length ?? 0) > 0);
  const agentGroups = nonEmpty.filter(g => !g.placeholder);
  const placeholderFiles = nonEmpty.filter(g => g.placeholder).flatMap(g => g.files ?? []);
  const shown = [...agentGroups];
  if (placeholderFiles.length) {
    const thinking = !view && !agentOff && (reanalyzing || agentGroups.length === 0);
    shown.push({
      title: thinking ? PLACEHOLDER_THINKING : PLACEHOLDER_IDLE,
      description: '',
      theme: '',
      placeholder: true,
      files: placeholderFiles,
    });
  }
  return shown;
}

export function isReanalyzeBlocked(reask: ReaskState | null, agentOff: string | null): boolean {
  return reask !== null && reask.state !== 'fail' && agentOff === null;
}
