// Оглавление файлов без DOM: бандлится в page.js, а тесты node импортируют этот модуль напрямую.
// Из файлов разбора и аннотации строит два списка для панели — порядок чтения и дерево; только пути и заголовки,
// а статусов, счётчиков и отметок в них нет: это отдельные задачи.
import type {AnalysisFile, AnnotationGroup} from './types.ts';

export interface OutlineItem {
  label: string;
  theme: string;
  top: number;
}

export type ReadingSection =
  | {
      kind: 'group';
      key: string;
      theme: string;
      nested: boolean;
      title: string;
      target: string;
      files: number[];
    }
  | {
      kind: 'category';
      key: string;
      target: string;
      files: number[];
    };

export type TreeNode =
  | {type: 'file'; file: number; name: string; label: string}
  | {type: 'dir'; name: string; path: string; children: TreeNode[]};

// Путь файла в оглавлении: новый, а у удалённого — старый
export const filePath = (f: Pick<AnalysisFile, 'old' | 'new'>): string => f.new || f.old || '';
const renamed = (f: Pick<AnalysisFile, 'old' | 'new'>): boolean => Boolean(f.old && f.new && f.old !== f.new);
const dirOf = (path: string): string => path.slice(0, path.lastIndexOf('/') + 1);
const baseOf = (path: string): string => path.slice(path.lastIndexOf('/') + 1);

// Нумерация групп: без темы — 1, 2; группы одной темы подряд — 1.1, 1.2 под номером темы. Тема, чьи группы
// прервала другая, начинается заново. theme стоит у первой группы темы: страница и панель рисуют по нему заголовок
export function outline(groups: AnnotationGroup[]): OutlineItem[] {
  let top = 0;
  let sub = 0;
  let last = '';
  return groups.map(g => {
    const theme = g.theme || '';
    const first = Boolean(theme) && theme !== last;
    if (!theme || first) {
      top += 1;
      sub = 0;
    }
    sub += 1;
    last = theme;
    return {label: theme ? `${top}.${sub}` : `${top}`, theme: first ? theme : '', top: first ? top : 0};
  });
}

// Порядок чтения: сначала группы аннотации с номером, как h2 страницы, потом категории механики по порядку страницы.
// Файл, который стоит в группе, в механике не повторяется; пустая категория не показывается.
// categories — ключи категорий в порядке страницы
export function reading(files: AnalysisFile[], groups: AnnotationGroup[], categories: string[]): ReadingSection[] {
  const placed = new Set(groups.flatMap(g => (g.files || []).map(x => x.file)));
  const numbers = outline(groups);
  const sections: ReadingSection[] = groups.map((g, k) => ({
    kind: 'group',
    key: `g${k}`,
    theme: numbers[k].theme ? `${numbers[k].top}. ${numbers[k].theme}` : '',
    nested: Boolean(g.theme),
    title: `${numbers[k].label}. ${g.title || ''}`,
    target: `g${k}`,
    files: (g.files || []).map(x => x.file),
  }));
  for (const key of categories) {
    const ids = files.map((_f, i) => i).filter(i => !placed.has(i) && files[i].category === key);
    if (ids.length) sections.push({kind: 'category', key, target: `mech-${key}`, files: ids});
  }
  return sections;
}

// Подпись файла в дереве: переименованный стоит один раз, по новому пути. В том же каталоге — `old.ts → new.ts`,
// из другого — полный старый путь и новое имя
function treeLabel(f: Pick<AnalysisFile, 'old' | 'new'>): string {
  const name = baseOf(filePath(f));
  if (!renamed(f)) return name;
  return dirOf(f.old || '') === dirOf(f.new || '') ? `${baseOf(f.old || '')} → ${name}` : `${f.old} → ${name}`;
}

// Без учёта регистра: «README» не уходит перед «a.ts»
const byName = (a: {name: string}, b: {name: string}): number =>
  a.name.toLowerCase().localeCompare(b.name.toLowerCase()) || (a.name < b.name ? -1 : 1);

interface MutableDir {
  name: string;
  path: string;
  dirs: Map<string, MutableDir>;
  files: Array<{type: 'file'; file: number; name: string; label: string}>;
}

// Дерево: сначала каталоги, потом файлы, по алфавиту; каталог с единственным потомком-каталогом склеен с ним
export function tree(files: AnalysisFile[]): TreeNode[] {
  const root: MutableDir = {name: '', path: '', dirs: new Map(), files: []};
  files.forEach((f, i) => {
    const parts = filePath(f).split('/');
    const name = parts.pop() || '';
    let node = root;
    let path = '';
    for (const part of parts) {
      path += `${part}/`;
      let next = node.dirs.get(part);
      if (!next) {
        next = {name: part, path, dirs: new Map(), files: []};
        node.dirs.set(part, next);
      }
      node = next;
    }
    node.files.push({type: 'file', file: i, name, label: treeLabel(f)});
  });
  const convert = (node: MutableDir): TreeNode[] => {
    const dirs = [...node.dirs.values()].map(d => {
      let cur = d;
      let name = d.name;
      while (cur.files.length === 0 && cur.dirs.size === 1) {
        cur = [...cur.dirs.values()][0];
        name += `/${cur.name}`;
      }
      return {type: 'dir' as const, name, path: cur.path, children: convert(cur)};
    });
    return [...dirs.sort(byName), ...node.files.sort(byName)];
  };
  return convert(root);
}
