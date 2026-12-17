// Навигация из Markdown и схем Mermaid на странице Разбора: разбор ссылок, привязка узлов и маршрутизация кликов.
import type {AnalysisFile, Side} from './types.ts';

export type NavTarget =
  | {kind: 'group'; groupIndex: number}
  | {kind: 'file'; fileIndex: number; side?: Side; line?: number};

export interface NavHost {
  scrollToGroup(groupIndex: number): void;
  ensureFileDrawn(fileIndex: number): boolean;
  scrollToFile(fileIndex: number): void;
  scrollToLine(fileIndex: number, side: Side, line: number): boolean;
}

export interface DiagramNodeInfo {
  dataId?: string | null;
  id?: string | null;
  label?: string | null;
}

export interface DiagramClickContext {
  inWindow: boolean;
  interactive: boolean;
  isExpandButton: boolean;
  nodeTarget: NavTarget | null;
  inSvgBounds: boolean;
  wasDragged?: boolean;
}

export type DiagramClickAction =
  | {kind: 'navigate'; target: NavTarget; closeWindow: boolean}
  | {kind: 'open-window'}
  | {kind: 'none'};

const LINE_REF_RE = /^(.+?)\s+(old|new):(\d+)$/;
const GROUP_ID_RE = /^[Gg](\d+)$/;
const MERMAID_ID_RE = /^(?:flowchart|state|classId|entity)-(.+)-\d+$/;

function findFileIndex(path: string, files: readonly Pick<AnalysisFile, 'old' | 'new'>[], side?: Side): number {
  if (!path) return -1;
  if (side) {
    const bySide = files.findIndex(f => (side === 'old' ? f.old === path : f.new === path));
    if (bySide >= 0) return bySide;
  }
  const byNew = files.findIndex(f => f.new === path);
  if (byNew >= 0) return byNew;
  return files.findIndex(f => f.old === path);
}

export function resolveCodeRef(text: string, files: readonly Pick<AnalysisFile, 'old' | 'new'>[]): NavTarget | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const lineMatch = LINE_REF_RE.exec(trimmed);
  if (lineMatch) {
    const path = lineMatch[1].trim();
    const side = lineMatch[2] as Side;
    const line = Number.parseInt(lineMatch[3], 10);
    if (!Number.isSafeInteger(line) || line < 1) return null;
    const fileIndex = findFileIndex(path, files, side);
    return fileIndex >= 0 ? {kind: 'file', fileIndex, side, line} : null;
  }
  const fileIndex = findFileIndex(trimmed, files);
  return fileIndex >= 0 ? {kind: 'file', fileIndex} : null;
}

export function executeNavigation(target: NavTarget, host: NavHost): void {
  if (target.kind === 'group') {
    host.scrollToGroup(target.groupIndex);
    return;
  }
  host.ensureFileDrawn(target.fileIndex);
  if (target.side !== undefined && target.line !== undefined) {
    if (!host.scrollToLine(target.fileIndex, target.side, target.line)) {
      host.scrollToFile(target.fileIndex);
    }
    return;
  }
  host.scrollToFile(target.fileIndex);
}

function idCandidates(node: DiagramNodeInfo): string[] {
  const out: string[] = [];
  for (const raw of [node.dataId, node.id]) {
    const trimmed = raw?.trim();
    if (!trimmed) continue;
    out.push(trimmed);
    const stripped = MERMAID_ID_RE.exec(trimmed)?.[1];
    if (stripped && stripped !== trimmed) out.push(stripped);
  }
  return out;
}

export function resolveDiagramNode(
  node: DiagramNodeInfo,
  groupCount: number,
  files: readonly Pick<AnalysisFile, 'old' | 'new'>[],
): NavTarget | null {
  for (const candidate of idCandidates(node)) {
    const groupMatch = GROUP_ID_RE.exec(candidate);
    if (groupMatch) {
      const num = Number.parseInt(groupMatch[1], 10);
      if (num >= 1 && num <= groupCount) return {kind: 'group', groupIndex: num - 1};
    }
    const fileIndex = findFileIndex(candidate, files);
    if (fileIndex >= 0) return {kind: 'file', fileIndex};
  }
  const label = node.label?.trim();
  if (label) {
    const fileIndex = findFileIndex(label, files);
    if (fileIndex >= 0) return {kind: 'file', fileIndex};
  }
  return null;
}

export function resolveDiagramClick(ctx: DiagramClickContext): DiagramClickAction {
  if (ctx.inWindow) {
    if (ctx.interactive && !ctx.wasDragged && ctx.nodeTarget !== null) {
      return {kind: 'navigate', target: ctx.nodeTarget, closeWindow: true};
    }
    return {kind: 'none'};
  }
  if (ctx.isExpandButton) return {kind: 'open-window'};
  if (ctx.interactive && ctx.nodeTarget !== null) {
    return {kind: 'navigate', target: ctx.nodeTarget, closeWindow: false};
  }
  if (ctx.inSvgBounds) return {kind: 'open-window'};
  return {kind: 'none'};
}

export function readNavTarget(el: Element | null): NavTarget | null {
  if (!el) return null;
  const rawGroup = el.getAttribute('data-nav-group');
  if (rawGroup !== null) {
    const groupIndex = Number.parseInt(rawGroup, 10);
    if (Number.isInteger(groupIndex) && groupIndex >= 0) return {kind: 'group', groupIndex};
  }
  const rawFile = el.getAttribute('data-nav-file');
  if (rawFile !== null) {
    const fileIndex = Number.parseInt(rawFile, 10);
    if (!Number.isInteger(fileIndex) || fileIndex < 0) return null;
    const rawSide = el.getAttribute('data-nav-side');
    const rawLine = el.getAttribute('data-nav-line');
    if ((rawSide === 'old' || rawSide === 'new') && rawLine !== null) {
      const line = Number.parseInt(rawLine, 10);
      if (Number.isInteger(line) && line >= 1) return {kind: 'file', fileIndex, side: rawSide, line};
    }
    return {kind: 'file', fileIndex};
  }
  return null;
}

// Помечает inline-элементы <code> вне <pre> и Вычитки кликабельными переходами к Файлам разбора и строкам
export function linkifyCodeRefs(root: ParentNode, files: readonly Pick<AnalysisFile, 'old' | 'new'>[]): void {
  for (const code of root.querySelectorAll<HTMLElement>('[data-md] code')) {
    if (code.closest('pre, a, [data-doc-cell]')) continue;
    const hadNav = code.dataset.navFile !== undefined;
    delete code.dataset.navFile;
    delete code.dataset.navSide;
    delete code.dataset.navLine;
    const target = resolveCodeRef(code.textContent ?? '', files);
    if (target && target.kind === 'file') {
      code.dataset.navFile = String(target.fileIndex);
      if (target.side !== undefined && target.line !== undefined) {
        code.dataset.navSide = target.side;
        code.dataset.navLine = String(target.line);
      }
      code.setAttribute('role', 'button');
      code.tabIndex = 0;
    } else if (hadNav) {
      code.removeAttribute('role');
      code.removeAttribute('tabindex');
    }
  }
}

// Привязывает узлы отрисованной SVG-схемы к Группам чтения и Файлам разбора и добавляет кнопку увеличения
export function bindDiagramNodes(
  host: Element,
  groupCount: number,
  files: readonly Pick<AnalysisFile, 'old' | 'new'>[],
): void {
  if (!host.querySelector('[data-mermaid-expand]')) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = '__ad-mermaid-expand';
    btn.dataset.mermaidExpand = '1';
    btn.title = 'Открыть схему на весь экран';
    btn.setAttribute('aria-label', 'Открыть схему на весь экран');
    btn.textContent = '⤢';
    host.appendChild(btn);
  }
  const svg = host.querySelector('svg');
  if (!svg) return;
  for (const el of svg.querySelectorAll('g.node, g[data-id], g[id^="entity-"]')) {
    el.removeAttribute('data-nav-node');
    el.removeAttribute('data-nav-group');
    el.removeAttribute('data-nav-file');
    const target = resolveDiagramNode(
      {dataId: el.getAttribute('data-id'), id: el.getAttribute('id'), label: el.textContent},
      groupCount,
      files,
    );
    if (!target) continue;
    el.setAttribute('data-nav-node', '1');
    if (target.kind === 'group') el.setAttribute('data-nav-group', String(target.groupIndex));
    else el.setAttribute('data-nav-file', String(target.fileIndex));
  }
}
