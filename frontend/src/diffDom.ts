// Изолированная DOM-логика вокруг diff2html: отрисовка диффа, вычитка, перенесённые строки, расширение контекста и треды.
import {ColorSchemeType} from 'diff2html/lib-esm/types.js';
import {Diff2HtmlUI} from 'diff2html/lib-esm/ui/js/diff2html-ui-base.js';
import hljsCommon from 'highlight.js/lib/common';
import {h, render} from 'preact';
import {type ThreadActions, ThreadBox} from './components/ThreadView.tsx';
import {docMode, isDoc, movedTitle, pairSide} from './format.ts';
import {expand, expandable, gap, lineTargets, parsePatch} from './hunks.ts';
import {esc, type HljsLike} from './markup.ts';
import {markup} from './markupInstance.ts';
import {diagramTheme, renderDiagram} from './mermaid.ts';
import type {AnchorLookup} from './scrollAnchor.ts';
import type {Thread, ThreadItem} from './talk.ts';
import type {AnalysisFile, MovePair, PageData, Side} from './types.ts';

export const hljs = hljsCommon as unknown as HljsLike;

export const fileCardIndex = (el: HTMLElement): number => +(el.dataset.fileIndex || '0');

export const rowCodeText = (tr: Element): string => tr.querySelector('.d2h-code-line-ctn')?.textContent || '';

export function lineNum(tr: Element): number | null {
  if (tr.hasAttribute('data-cmt-row') || tr.querySelector('.d2h-info')) return null;
  const td = tr.querySelector('.d2h-code-side-linenumber');
  const n = td ? parseInt((td.textContent || '').trim(), 10) : Number.NaN;
  return Number.isNaN(n) ? null : n;
}

interface RowOptions {
  kind: 'thread' | 'mv-link';
  resolved?: boolean;
}

// Строка под строкой диффа; невидимая копия на другой стороне держит строки обеих таблиц на одной высоте
function addRow(
  tr: Element,
  other: Element,
  opts: RowOptions,
  before?: boolean,
): [HTMLTableRowElement, HTMLTableRowElement] {
  const isMvLink = opts.kind === 'mv-link';
  const make = (ghost: boolean) => {
    const r = document.createElement('tr');
    r.className = isMvLink ? '__ad-cmt-row __ad-mv-link' : '__ad-cmt-row';
    r.dataset.cmtRow = '1';
    r.dataset.cmtKind = opts.kind;
    if (opts.resolved) r.dataset.resolved = '1';
    if (isMvLink) r.dataset.mvLink = '1';
    if (ghost) r.dataset.ghost = '1';
    const td = document.createElement('td');
    td.colSpan = 2;
    const body = document.createElement('div');
    body.className = '__ad-cmt-body';
    body.dataset.cmtBody = '1';
    td.appendChild(body);
    r.appendChild(td);
    return r;
  };
  const rows: [HTMLTableRowElement, HTMLTableRowElement] = [make(false), make(true)];
  tr[before ? 'before' : 'after'](rows[0]);
  other[before ? 'before' : 'after'](rows[1]);
  return rows;
}

interface RenderedThreadMeta {
  sig: string;
  side: Side;
  line: number;
}

const renderedThreads = new WeakMap<Element, Map<number, RenderedThreadMeta>>();

export function threadSignature(t: Thread, view: boolean): string {
  const images = (item: ThreadItem): string =>
    item.type === 'wait' ? '' : (item.images ?? []).map(i => i.url).join(',');
  const external = t.external
    ? `e:${t.external.id}:${t.external.outdated}:${t.external.resolved_externally}:${t.external.url ?? ''}:${t.external.messages
        .map(m => `${m.id}:${m.author}:${m.body}`)
        .join(',')}`
    : '';
  return `${view ? 1 : 0}:${t.key}:${t.resolved}:${t.outdated}:${t.deleted ? 1 : 0}:${t.code ?? ''}:${t.canReply}:${t.id ?? ''}:${t.line}:${t.side}:${external}:${t.items
    .map(x =>
      x.type === 'sent'
        ? `s:${x.state}:${x.id ?? ''}:${x.text}:${x.err ?? ''}:${images(x)}`
        : x.type === 'agent'
          ? `a:${x.id}:${x.text}:${x.deleted ? 1 : 0}:${images(x)}`
          : 'w',
    )
    .join('|')}`;
}

function unmountAndRemoveRows(rows: NodeListOf<Element>) {
  for (const row of rows) {
    if (!row.hasAttribute('data-ghost')) {
      const body = row.querySelector('[data-cmt-body]');
      if (body) render(null, body);
    }
    row.remove();
  }
}

function removeThreadRows(el: Element, key: number) {
  unmountAndRemoveRows(el.querySelectorAll(`[data-cmt-row][data-sent="${key}"]`));
}

export function cleanupCommentRows(el: Element) {
  renderedThreads.delete(el);
  unmountAndRemoveRows(el.querySelectorAll('[data-cmt-row]:not([data-mv-link])'));
}

function drawThreadRows(
  t: Thread,
  tr: Element,
  other: Element,
  view: boolean,
  actions: ThreadActions,
): [HTMLTableRowElement, HTMLTableRowElement] {
  // Каждый тред — одна карточка <ThreadBox> в своей строке диффа, с пустой копией напротив
  const [realRow, ghostRow] = addRow(tr, other, {kind: 'thread', resolved: t.resolved});
  realRow.dataset.sent = String(t.key);
  if (t.external) realRow.dataset.external = '1';
  ghostRow.dataset.sent = String(t.key);
  ghostRow.setAttribute('aria-hidden', 'true');
  ghostRow.inert = true;
  const body = realRow.querySelector<HTMLElement>('[data-cmt-body]');
  if (body) render(h(ThreadBox, {thread: t, view, actions, inDiff: true}), body);
  return [realRow, ghostRow];
}

function alignRowPairs(pairs: Array<[HTMLTableRowElement, HTMLTableRowElement]>) {
  if (!pairs.length) return;
  // Высоты всех пар читаются до простановки: правка одной пары не должна влиять на замер следующей
  const heights = pairs.map(([a, b]) => [a.getBoundingClientRect().height, b.getBoundingClientRect().height]);
  pairs.forEach(([a, b], k) => {
    const [ha, hb] = heights[k];
    const ghostA = a.hasAttribute('data-ghost');
    if (ghostA || b.hasAttribute('data-ghost')) {
      // Строка-копия пуста: её высота — высота видимой строки, а не перенос её собственного текста
      if (ghostA) a.style.height = `${hb}px`;
      else b.style.height = `${ha}px`;
      return;
    }
    if (ha < hb) a.style.height = `${hb}px`;
    else if (hb < ha) b.style.height = `${ha}px`;
  });
}

export interface LostThread {
  thread: Thread;
  label: string;
}

export function syncThreadsInDiff(
  el: HTMLElement,
  threads: Thread[],
  view: boolean,
  actions: ThreadActions,
  align = true,
): LostThread[] {
  const sides = el.querySelectorAll('[data-diff-pane]');
  const lineThreads = threads.filter(t => t.line !== null && t.line !== undefined);
  if (sides.length < 2) {
    cleanupCommentRows(el);
    return lineThreads.map(t => ({thread: t, label: `${t.side}:${t.line}`}));
  }
  const L = [...sides[0].querySelectorAll('[data-diff-row]')];
  const R = [...sides[1].querySelectorAll('[data-diff-row]')];
  const prev = renderedThreads.get(el) ?? new Map<number, RenderedThreadMeta>();
  const next = new Map<number, RenderedThreadMeta>();
  const nextKeys = new Set(lineThreads.map(t => t.key));

  for (const key of prev.keys()) {
    if (!nextKeys.has(key)) removeThreadRows(el, key);
  }

  const lost: LostThread[] = [];
  const toAlign: Array<[HTMLTableRowElement, HTMLTableRowElement]> = [];
  // Курсор [lastL, lastR] на индекс строки диффа держит DOM-порядок тредов синхронным с threadOrder
  // на обеих половинах таблицы, не пересоздавая нетронутые треды
  const cursor = new Map<number, [Element, Element]>();

  for (const t of lineThreads) {
    const line = t.line as number;
    const side = t.side as Side;
    const sig = threadSignature(t, view);
    const oldMeta = prev.get(t.key);
    const rows = side === 'old' ? L : R;
    const idx = rows.findIndex(tr => lineNum(tr) === line);

    if (idx < 0) {
      if (oldMeta) removeThreadRows(el, t.key);
      lost.push({thread: t, label: `${side}:${line}`});
      continue;
    }

    const [lastL, lastR] = cursor.get(idx) ?? [L[idx], R[idx]];
    const afterReal = side === 'old' ? lastL : lastR;
    const afterGhost = side === 'old' ? lastR : lastL;

    if (oldMeta && oldMeta.sig === sig && oldMeta.side === side && oldMeta.line === line) {
      const existing = [...el.querySelectorAll<HTMLTableRowElement>(`[data-cmt-row][data-sent="${t.key}"]`)];
      const realRow = existing.find(r => !r.hasAttribute('data-ghost'));
      const ghostRow = existing.find(r => r.hasAttribute('data-ghost'));
      if (realRow && ghostRow) {
        if (afterReal.nextElementSibling !== realRow) afterReal.after(realRow);
        if (afterGhost.nextElementSibling !== ghostRow) afterGhost.after(ghostRow);
        cursor.set(idx, side === 'old' ? [realRow, ghostRow] : [ghostRow, realRow]);
        next.set(t.key, oldMeta);
        continue;
      }
    }

    if (oldMeta) removeThreadRows(el, t.key);

    const pair = drawThreadRows(t, afterReal, afterGhost, view, actions);
    toAlign.push(pair);
    cursor.set(idx, side === 'old' ? pair : [pair[1], pair[0]]);
    next.set(t.key, {sig, side, line});
  }

  renderedThreads.set(el, next);
  if (align) {
    // В вычитке тред мог встать внутрь диапазона блока (или уйти из него): rowspan пересобирается,
    // высоты строк пересчитываются и при вставке, и при удалении строк треда
    if (el.querySelector('[data-doc-row]')) alignRows(el);
    else if (toAlign.length) alignRowPairs(toAlign);
  }
  return lost;
}

// Блок вычитки тянется через все строки своего диапазона: у первой строки ячейка с rowspan, у остальных
// (data-doc-tail) ячейки нет. Пустая копия треда внутри диапазона (data-ghost) своей ячейки не имеет —
// rowspan проходит сквозь неё. Тред на последней строке диапазона разрезает блок: строки после него
// остаются пустыми, и rowspan не наезжает на строку треда
function normalizeDocSpans(rows: HTMLTableRowElement[]): void {
  const ghostComment = (row: HTMLTableRowElement): boolean => row.dataset.cmtRow === '1' && row.dataset.ghost === '1';
  for (let k = 0; k < rows.length; k += 1) {
    const tr = rows[k];
    if (tr.dataset.docRow !== '1') continue;
    const cell = tr.lastElementChild as HTMLTableCellElement | null;
    if (!cell) continue;
    let span = 1;
    while (k + span < rows.length) {
      const next = rows[k + span];
      if (next.dataset.docTail === '1') {
        span += 1;
        continue;
      }
      // Копии тредов строго внутри диапазона: за ними ещё идёт строка блока, а их пустые ячейки уступают
      // rowspan. Тред на последней строке диапазона так не проходит — блок разрезается перед ним
      if (ghostComment(next)) {
        let after = k + span + 1;
        while (after < rows.length && ghostComment(rows[after])) after += 1;
        if (rows[after]?.dataset.docTail === '1') {
          next.lastElementChild?.remove();
          span += 1;
          continue;
        }
      }
      break;
    }
    cell.rowSpan = span;
  }
}

// Высоты строк вычитки: у строки блока markdown высоту несёт не строка, а сам блок, и его высота делится на
// строки диапазона. Возвращает высоту каждой строки и индексы строк, занятых блоками
function docRowTargets(L: HTMLTableRowElement[], R: HTMLTableRowElement[]): {target: number[]; inBlock: Set<number>} {
  normalizeDocSpans(L);
  const blocks = L.flatMap((tr, k) => {
    const cell = tr.dataset.docRow === '1' ? (tr.lastElementChild as HTMLTableCellElement | null) : null;
    const content = cell?.querySelector<HTMLElement>('[data-doc-cell]');
    if (!cell || !content) return [];
    return [{start: k, span: Math.max(1, cell.rowSpan || 1), height: content.getBoundingClientRect().height}];
  });
  const inBlock = new Set<number>();
  for (const b of blocks) for (let j = 0; j < b.span; j += 1) inBlock.add(b.start + j);
  const target = L.map((tr, k) =>
    Math.max(inBlock.has(k) ? 0 : tr.getBoundingClientRect().height, R[k].getBoundingClientRect().height),
  );
  // Блок выше своего диапазона: разница делится на строки, чтобы его текст шёл рядом со своими строками
  // исходника, а не оставлял под собой пустое место до следующего блока
  for (const b of blocks) {
    let sum = 0;
    for (let j = 0; j < b.span; j += 1) sum += target[b.start + j];
    if (b.height <= sum) continue;
    const extra = (b.height - sum) / b.span;
    for (let j = 0; j < b.span; j += 1) target[b.start + j] += extra;
  }
  return {target, inBlock};
}

// Колонки — две таблицы, и перенесённая строка одной выше своей пары в другой: пара встаёт на высоту большей.
// У строки-копии (data-ghost) содержимого нет: ей задаётся высота видимой строки, иначе перенос текста в узкой
// колонке раздувал бы видимую строку на другой стороне. Временный minHeight держит высоту контейнера во время
// сброса высот строк, чтобы документ не сжимался и не обрезал scrollY
export function alignRows(el: Element) {
  const sides = el.querySelectorAll('[data-diff-tbody]');
  if (sides.length < 2) return;
  const [L, R] = [...sides].map(tb => [...(tb as HTMLTableSectionElement).rows]);
  if (L.length !== R.length) return;
  const box = el as HTMLElement;
  const prevHeight = box.offsetHeight;
  const prevMinHeight = box.style.minHeight;
  if (prevHeight > 0) box.style.minHeight = `${prevHeight}px`;
  for (const tr of [...L, ...R]) {
    if (tr.style.height) tr.style.height = '';
  }
  const {target, inBlock} = docRowTargets(L, R);
  L.forEach((tr, k) => {
    if (!inBlock.has(k)) return;
    tr.style.height = `${target[k]}px`;
    R[k].style.height = `${target[k]}px`;
  });
  // Высоты тредов и обычных строк — по общему правилу пары, включая пустую строку-копию
  alignRowPairs(
    L.flatMap((tr, k) => (inBlock.has(k) ? [] : [[tr, R[k]] as [HTMLTableRowElement, HTMLTableRowElement]])),
  );
  if (prevHeight > 0) box.style.minHeight = prevMinHeight;
}

// Первый видимый элемент в документном порядке, чей низ ниже barBottom: блоки и строки идут сверху вниз
function firstBelowBottom(elements: Element[], barBottom: number): Element | null {
  let lo = 0;
  let hi = elements.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const rect = elements[mid].getBoundingClientRect();
    if (rect.bottom > barBottom) {
      found = mid;
      hi = mid - 1;
    } else {
      lo = mid + 1;
    }
  }
  if (found < 0) return null;
  for (let i = found; i < elements.length; i += 1) {
    const rect = elements[i].getBoundingClientRect();
    if (rect.height > 0 && rect.bottom > barBottom) return elements[i];
  }
  return null;
}

// Верхний видимый блок документа в вычитке: в вычитке markdown переливается внутри одной высокой строки-
// документа, и строка диффа не держит позицию текста. Для составных блоков (списки, таблицы, цитаты)
// спускаемся к прямым пунктам/строкам, чтобы якорь держал середину длинного блока
export function firstVisibleReadingEl(cardEl: Element, barBottom: number): Element | null {
  const blocks = [...cardEl.querySelectorAll<HTMLElement>('[data-doc-cell] .__ad-md > *')];
  const block = firstBelowBottom(blocks, barBottom);
  if (!block) return null;
  const tag = block.tagName;
  const innerSel =
    tag === 'UL' || tag === 'OL'
      ? ':scope > li'
      : tag === 'TABLE'
        ? ':scope > thead > tr, :scope > tbody > tr'
        : tag === 'BLOCKQUOTE'
          ? ':scope > *'
          : null;
  if (innerSel) {
    const inner = firstBelowBottom([...block.querySelectorAll(innerSel)], barBottom);
    if (inner) return inner;
  }
  return block;
}

// Первая видимая строка диффа ниже barBottom внутри открытой отрисованной карточки файла
export function firstVisibleDiffRow(cardEl: Element, barBottom: number): Element | null {
  const pane = cardEl.querySelector('[data-diff-pane="new"]') ?? cardEl.querySelector('[data-diff-pane="old"]');
  if (!pane) return null;
  return firstBelowBottom([...pane.querySelectorAll('[data-diff-row]')], barBottom);
}

// Верхний видимый Тред карточки: его строка на любой стороне, но не пустая копия напротив
export function firstVisibleThread(cardEl: Element, barBottom: number): {threadKey: number; top: number} | null {
  const row = firstBelowBottom([...cardEl.querySelectorAll('[data-cmt-row][data-sent]:not([data-ghost])')], barBottom);
  const threadKey = row ? Number((row as HTMLElement).dataset.sent) : Number.NaN;
  return row && Number.isInteger(threadKey) ? {threadKey, top: row.getBoundingClientRect().top} : null;
}

// Первая видимая строка кода с номером: у пустой ячейки стороны напротив номера нет, и она пропускается.
// Новая сторона приоритетнее: номер строки нужен, чтобы найти её новое положение по Дельте
export function firstVisibleCodeLine(
  cardEl: Element,
  barBottom: number,
): {side: Side; line: number; top: number} | null {
  for (const side of ['new', 'old'] as Side[]) {
    const pane = cardEl.querySelector(`[data-diff-pane="${side}"]`);
    if (!pane) continue;
    for (const tr of pane.querySelectorAll('[data-diff-row]')) {
      const line = lineNum(tr);
      if (line === null) continue;
      const rect = tr.getBoundingClientRect();
      if (rect.height > 0 && rect.bottom > barBottom) return {side, line, top: rect.top};
    }
  }
  return null;
}

// Где якорь прокрутки после перерисовки: карточка файла ищется по пути, строка — по стороне и номеру
export function anchorLookup(cardOf: (path: string) => Element | null): AnchorLookup {
  return {
    threadTop: (path, threadKey) => {
      const row = cardOf(path)?.querySelector(`[data-cmt-row][data-sent="${threadKey}"]:not([data-ghost])`);
      return row ? row.getBoundingClientRect().top : null;
    },
    lineTop: (path, side, line) => {
      const pane = cardOf(path)?.querySelector(`[data-diff-pane="${side}"]`);
      const row = pane ? [...pane.querySelectorAll('[data-diff-row]')].find(tr => lineNum(tr) === line) : undefined;
      return row ? row.getBoundingClientRect().top : null;
    },
    cardTop: path => cardOf(path)?.getBoundingClientRect().top ?? null,
  };
}

function tagDiffStructure(el: Element) {
  el.querySelectorAll('.d2h-file-side-diff').forEach((pane, s) => {
    const side: Side = s === 0 ? 'old' : 'new';
    (pane as HTMLElement).dataset.diffPane = side;
    const tbody = pane.querySelector('tbody');
    if (tbody) (tbody as HTMLElement).dataset.diffTbody = side;
    for (const tr of pane.querySelectorAll('tbody tr')) {
      (tr as HTMLElement).dataset.diffRow = '1';
    }
  });
  // Разделитель между колонками тянется мышью; он один на обёртку файла
  el.querySelectorAll('.d2h-files-diff').forEach(group => {
    const panes = group.querySelectorAll(':scope > .d2h-file-side-diff');
    if (panes.length !== 2 || group.querySelector(':scope > [data-diff-splitter]')) return;
    const splitter = document.createElement('div');
    splitter.dataset.diffSplitter = '1';
    splitter.setAttribute('role', 'separator');
    splitter.setAttribute('aria-orientation', 'vertical');
    splitter.setAttribute('aria-label', 'ширина колонок');
    splitter.title = 'перетащите, чтобы изменить ширину колонок';
    panes[0].after(splitter);
  });
}

// Кнопка «💬» в колонке номеров для нумерованных строк кода; в вычитке левая колонка — рендер, не исходник
function attachLineAskButtons(el: Element, docView: boolean) {
  for (const pane of el.querySelectorAll<HTMLElement>('[data-diff-pane]')) {
    const side = pane.dataset.diffPane;
    if (docView && side === 'old') continue;
    for (const row of pane.querySelectorAll<HTMLElement>('[data-diff-row]')) {
      const n = lineNum(row);
      if (n === null) continue;
      row.dataset.lineRow = '1';
      const td = row.querySelector('.d2h-code-side-linenumber');
      if (!td) continue;
      // Значок рисует CSS ::before, чтобы textContent ячейки оставался чистым номером строки
      // и кнопка не попадала в выделение или копирование текста
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = '__ad-line-ask';
      btn.dataset.lineAsk = '1';
      btn.title = 'Сообщение к строке';
      btn.setAttribute('aria-label', `Сообщение к строке ${n}`);
      td.appendChild(btn);
    }
  }
}

export function lineAskTarget(target: Element | null): {row: HTMLTableRowElement; side: Side} | null {
  const btn = target?.closest?.('[data-line-ask]');
  if (!btn) return null;
  const row = btn.closest('[data-diff-row]') as HTMLTableRowElement | null;
  const side = row?.closest<HTMLElement>('[data-diff-pane]')?.dataset.diffPane;
  if (!row || (side !== 'old' && side !== 'new')) return null;
  return {row, side};
}

// Каждый блок markdown встаёт в левую колонку напротив первой строки своего исходника и занимает все строки
// диапазона: ячейка тянется через них rowspan, а высота блока делится на его строки в alignRows
function renderDoc(f: AnalysisFile, el: HTMLElement, onRendered: () => void) {
  const sides = el.querySelectorAll('[data-diff-pane]');
  if (sides.length < 2) return;
  const L = [...sides[0].querySelectorAll('[data-diff-row]')];
  const R = [...sides[1].querySelectorAll('[data-diff-row]')];
  if (L.length !== R.length) return;
  const rowOf = new Map<number, number>();
  R.forEach((tr, k) => {
    const n = lineNum(tr);
    if (n !== null) rowOf.set(n, k);
  });
  for (const b of markup.blocks((f.lines || []).join('\n'))) {
    const k = rowOf.get(b.start);
    if (k === undefined) continue;
    const tr = L[k] as HTMLTableRowElement;
    tr.dataset.docRow = '1';
    tr.dataset.from = String(b.start);
    tr.dataset.to = String(b.end);
    const cell = tr.lastElementChild as HTMLTableCellElement | null;
    if (!cell) continue;
    // Блок занимает все строки своего диапазона: ячейка тянется через них rowspan, а пустые ячейки
    // остальных строк убираются, иначе блок растягивал бы только первую строку, а диапазон оставался пустым
    const span = Math.min(b.end - b.start + 1, L.length - k);
    cell.rowSpan = span;
    cell.innerHTML = `<div class="__ad-doc-cell" data-doc-cell="1">${b.html}</div>`;
    for (let j = 1; j < span; j += 1) {
      const tail = L[k + j] as HTMLTableRowElement;
      tail.dataset.docTail = '1';
      tail.lastElementChild?.remove();
    }
  }
  markup.highlight(sides[0], hljs);
  // Схемы рисуются уже после подсветки: language-mermaid не известен hljs, и блок остаётся кодом до замены
  markup.diagrams(sides[0], renderDiagram, {theme: diagramTheme(), onRendered});
}

function decorateMoves(
  f: AnalysisFile,
  pairs: MovePair[],
  el: HTMLElement,
  onJump: (pairIndex: number, side: Side) => void,
) {
  const sides = el.querySelectorAll('[data-diff-pane]');
  if (sides.length < 2) return;
  const L = [...sides[0].querySelectorAll('[data-diff-row]')];
  const R = [...sides[1].querySelectorAll('[data-diff-row]')];
  const mo = new Set(f.moved_old || []);
  const mn = new Set(f.moved_new || []);
  for (const tr of L) {
    const n = lineNum(tr);
    if (n !== null && mo.has(n) && tr.querySelector('.d2h-del')) {
      (tr as HTMLElement).dataset.mv = '1';
      (tr as HTMLElement).title = movedTitle(pairs, 'old', f.old, n);
    }
  }
  for (const tr of R) {
    const n = lineNum(tr);
    if (n !== null && mn.has(n) && tr.querySelector('.d2h-ins')) {
      (tr as HTMLElement).dataset.mv = '1';
      (tr as HTMLElement).title = movedTitle(pairs, 'new', f.new, n);
    }
  }
  pairs.forEach((p, k) => {
    for (const side of ['old', 'new'] as const) {
      const [path, start, end] = pairSide(p, side);
      const sp = side === 'old' ? f.old : f.new;
      if (sp !== path) continue;
      const other: Side = side === 'old' ? 'new' : 'old';
      const [opath, ostart, oend] = pairSide(p, other);
      const [rows, others] = side === 'old' ? [L, R] : [R, L];
      const idx = rows.findIndex(tr => {
        const n = lineNum(tr);
        return n !== null && n >= start && n <= end && tr.hasAttribute('data-mv');
      });
      const lbl = `${side === 'old' ? '↳ в' : '↰ из'} ${opath}:${ostart}–${oend}`;
      if (idx >= 0) {
        const [realRow] = addRow(rows[idx], others[idx], {kind: 'mv-link'}, true);
        const linkHtml = `<a href="#" data-jump="${k}" data-side="${other}">${esc(lbl)}</a>`;
        const rb = realRow.querySelector('[data-cmt-body]');
        if (rb) {
          rb.innerHTML = linkHtml;
          rb.querySelector('[data-jump]')?.addEventListener('click', e => {
            e.preventDefault();
            onJump(k, other);
          });
        }
      }
    }
  });
}

const EXPAND_STEP = 20;

function expandControls(f: AnalysisFile, el: HTMLElement, onBeforeExpand: () => void, onRedraw: () => void) {
  const lines = f.lines || [];
  const p = parsePatch(f.view || '');
  if (!expandable({lines}, p)) return;
  const sides = [...el.querySelectorAll('[data-diff-tbody]')];
  const info = sides.map(tb => [...tb.querySelectorAll('[data-diff-row]')].filter(tr => tr.querySelector('.d2h-info')));
  if (info.some(rows => rows.length !== p.hunks.length)) return;
  const tail = gap(p, lines.length, p.hunks.length);
  if (tail[1] >= tail[0]) {
    sides.forEach((tb, s) => {
      tb.insertAdjacentHTML(
        'beforeend',
        '<tr data-diff-row="1"><td class="d2h-code-side-linenumber d2h-info"></td>' +
          '<td class="d2h-info"><div class="d2h-code-side-line"></div></td></tr>',
      );
      if (tb.lastElementChild) info[s].push(tb.lastElementChild as HTMLTableRowElement);
    });
  }
  info[0].forEach((_, k) => {
    const [from, to] = gap(p, lines.length, k);
    const left = to - from + 1;
    if (left <= 0) return;
    const btn = (dir: 'up' | 'down', size: number, icon: string, title: string) =>
      `<button data-expand-btn="1" data-dir="${dir}" data-size="${size}" title="${title}">${icon}</button>`;
    const all = btn(k ? 'down' : 'up', left, '↕', `все ${left} стр.`);
    const btns =
      left <= 2 * EXPAND_STEP
        ? [all]
        : [
            k ? btn('down', EXPAND_STEP, '↓', `${EXPAND_STEP} стр. ниже`) : '',
            all,
            k < p.hunks.length ? btn('up', EXPAND_STEP, '↑', `${EXPAND_STEP} стр. выше`) : '',
          ].filter(Boolean);
    for (const rows of info) {
      const tr = rows[k];
      const lineDiv = tr.querySelector<HTMLElement>('.d2h-code-side-line');
      if (lineDiv) lineDiv.style.minHeight = `${btns.length * 20}px`;
      const td = tr.querySelector<HTMLElement>('.d2h-code-side-linenumber');
      if (!td) continue;
      td.className = `${td.className} __ad-expand`;
      td.innerHTML = btns.join('');
      td.addEventListener('click', e => {
        const b = (e.target as Element | null)?.closest('[data-expand-btn]') as HTMLButtonElement | null;
        if (!b) return;
        onBeforeExpand();
        f.view = f.view || '';
        const target = {view: f.view, lines};
        expand(target, k, b.dataset.dir as 'up' | 'down', +(b.dataset.size || '0'));
        f.view = target.view;
        onRedraw();
      });
    }
  });
}

const FILE_CMTS_CLS = '__ad-file-cmts px-2.5 py-1.5 text-sm text-base-content/60';

export function drawDiff(
  file: AnalysisFile,
  data: Pick<PageData, 'pairs' | 'live'>,
  el: HTMLElement,
  threads: Thread[],
  view: boolean,
  actions: ThreadActions,
  onBeforeExpand: () => void,
  onRedraw: () => void,
  onJump: (pairIndex: number, side: Side) => void,
): LostThread[] {
  if (!file.patch?.includes('@@')) {
    cleanupCommentRows(el);
    el.innerHTML = `<div class="${FILE_CMTS_CLS}">${file.binary ? 'бинарный файл' : 'текст не изменился'}</div>`;
    return [];
  }
  // Строим новый дифф вне DOM и атомарно подменяем содержимое el за один кадр без промежуточного пустого состояния
  const staging = document.createElement('div');
  file.view = file.view || file.patch;
  const ui = new Diff2HtmlUI(
    staging,
    file.view.replaceAll('\r', '␍'),
    {
      outputFormat: 'side-by-side',
      drawFileList: false,
      matching: 'lines',
      diffStyle: 'word',
      highlight: true,
      colorScheme: ColorSchemeType.AUTO,
      fileContentToggle: false,
      stickyFileHeaders: false,
    },
    hljsCommon,
  );
  ui.draw();
  ui.highlightCode();
  tagDiffStructure(staging);
  if (!view) attachLineAskButtons(staging, docMode(data));
  if (isDoc(file, data)) renderDoc(file, staging, () => alignRows(el));
  decorateMoves(file, data.pairs, staging, onJump);
  expandControls(file, staging, onBeforeExpand, onRedraw);
  const lost = syncThreadsInDiff(staging, threads, view, actions, false);
  if (file.truncated) {
    staging.insertAdjacentHTML(
      'beforeend',
      `<div class="${FILE_CMTS_CLS}">Показано не всё: ещё ${file.truncated.hunks} ханков, ${file.truncated.lines} строк патча — ` +
        'файл сгенерирован, остальное смотрите в git diff</div>',
    );
  }
  const meta = renderedThreads.get(staging);
  cleanupCommentRows(el);
  el.replaceChildren(...staging.childNodes);
  if (meta) {
    renderedThreads.set(el, meta);
    renderedThreads.delete(staging);
  }
  alignRows(el);
  return lost;
}

export function flash(el: Element) {
  const hEl = el as HTMLElement;
  const attr = hEl.hasAttribute('data-diff-row') || hEl.hasAttribute('data-cmt-row') ? 'jump' : 'flash';
  hEl.dataset[attr] = '1';
  setTimeout(() => {
    delete hEl.dataset[attr];
  }, 1500);
}

function flashRows(rows: Element[]) {
  if (!rows.length) return;
  rows[0].scrollIntoView({block: 'center'});
  for (const tr of rows) (tr as HTMLElement).dataset.jump = '1';
  setTimeout(() => {
    for (const tr of rows) delete (tr as HTMLElement).dataset.jump;
  }, 1500);
}

export function jumpToMoveRows(detailsEl: Element, start: number, end: number, side: Side): boolean {
  const pane = detailsEl.querySelectorAll('[data-diff-pane]')[side === 'old' ? 0 : 1];
  const rows = pane
    ? [...pane.querySelectorAll('[data-diff-row]')].filter(tr => {
        const n = lineNum(tr);
        return n !== null && n >= start && n <= end && tr.hasAttribute('data-mv');
      })
    : [];
  if (!rows.length) return false;
  flashRows(rows);
  return true;
}

export function jumpToFileLine(detailsEl: Element, side: Side, line: number): boolean {
  const panes = [...detailsEl.querySelectorAll('[data-diff-pane]')].map(p => [
    ...p.querySelectorAll('[data-diff-row]'),
  ]);
  if (panes.length < 2) return false;
  const rows = panes[side === 'old' ? 0 : 1];
  const idx = rows.findIndex(tr => lineNum(tr) === line);
  if (idx < 0) return false;
  const targetRows = panes[0].length === panes[1].length ? [panes[0][idx], panes[1][idx]] : [rows[idx]];
  flashRows(targetRows);
  return true;
}

export function showMatch(detailsEl: Element, n: number, patch: string) {
  const t = lineTargets(patch)[n] || {kind: 'head' as const};
  const panes = [...detailsEl.querySelectorAll('[data-diff-pane]')].map(p => [
    ...p.querySelectorAll('[data-diff-row]'),
  ]);
  let k = -1;
  if (panes.length === 2 && panes[0].length === panes[1].length) {
    const rows = panes[t.kind === 'old' ? 0 : 1];
    if (t.kind === 'hunk') k = rows.indexOf(rows.filter(tr => tr.querySelector('.d2h-info'))[t.hunk]);
    else if (t.kind !== 'head') k = rows.findIndex(tr => lineNum(tr) === t.n);
  }
  if (k < 0) {
    detailsEl.scrollIntoView({block: 'start'});
    const sum = detailsEl.querySelector('[data-file-summary]');
    if (sum) flash(sum);
    return;
  }
  flashRows(panes.map(rows => rows[k]));
}

const CAN_FIND = typeof document !== 'undefined' && 'onbeforematch' in document.body;
let copiesQueued = false;

function addFindCopy(d: HTMLElement, patch: string | undefined) {
  d.dataset.copy = '1';
  if (!patch?.includes('@@')) return;
  const box = document.createElement('div');
  box.dataset.findCopy = '1';
  const rows = document.createDocumentFragment();
  patch.split('\n').forEach((text, n) => {
    if (!text) return;
    const row = document.createElement('div');
    (row as unknown as {hidden: boolean | string}).hidden = 'until-found';
    row.dataset.line = String(n);
    row.textContent = text;
    rows.appendChild(row);
  });
  box.appendChild(rows);
  d.appendChild(box);
}

export function queueFindCopies(getPatch: (index: number) => string | undefined) {
  if (!CAN_FIND || copiesQueued) return;
  copiesQueued = true;
  const idle = window.requestIdleCallback || (fn => setTimeout(fn, 50));
  const step = () => {
    const d = document.querySelector<HTMLElement>('[data-file-card]:not([data-drawn]):not([data-copy])');
    if (!d) {
      copiesQueued = false;
      return;
    }
    const idx = fileCardIndex(d);
    addFindCopy(d, getPatch(idx));
    idle(step);
  };
  idle(step);
}
