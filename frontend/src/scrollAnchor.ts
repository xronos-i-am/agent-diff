// Логический якорь прокрутки при перерисовке файла в Живом разборе: diff2html пересобирает разметку целиком,
// и DOM-ссылка на строку диффа не переживает обновление. Поэтому страница запоминает, что было в кадре —
// Тред или строку кода — и находит их новое положение в перерисованном файле.
import type {Side} from './types.ts';

export type LogicalAnchor =
  | {kind: 'thread'; filePath: string; threadKey: number; top: number}
  | {kind: 'line'; filePath: string; side: Side; line: number; top: number}
  | {kind: 'card'; filePath: string; top: number};

export interface ViewportCandidates {
  filePath: string;
  cardTop: number;
  visibleThread?: {threadKey: number; top: number} | null;
  visibleLine?: {side: Side; line: number; top: number} | null;
}

export interface AnchorLookup {
  threadTop: (filePath: string, threadKey: number) => number | null;
  lineTop: (filePath: string, side: Side, line: number) => number | null;
  cardTop: (filePath: string) => number | null;
  // Строка кода могла сдвинуться: номер пересчитывается по строкам прежнего и нового файла
  remapLine?: (filePath: string, side: Side, line: number) => number;
}

// Якорь от точного к грубому: видимый Тред, видимая строка кода, карточка файла
export function captureLogicalAnchor(candidates: ViewportCandidates): LogicalAnchor | null {
  const {filePath, cardTop, visibleThread, visibleLine} = candidates;
  if (visibleThread) {
    return {kind: 'thread', filePath, threadKey: visibleThread.threadKey, top: visibleThread.top};
  }
  if (visibleLine) {
    return {kind: 'line', filePath, side: visibleLine.side, line: visibleLine.line, top: visibleLine.top};
  }
  return {kind: 'card', filePath, top: cardTop};
}

// Номер строки oldLine прежнего файла в новом: неизменённые строки до правки остаются на месте, после —
// переезжают на её сдвиг, а уцелевшая строка внутри изменённого куска ищется по тексту.
export function remapLineByLines(oldLines: string[], newLines: string[], oldLine: number): number {
  if (!oldLines.length || oldLine < 1) return Math.max(oldLine, 1);
  const at = Math.min(oldLine, oldLines.length) - 1;
  let start = 0;
  while (start < oldLines.length && start < newLines.length && oldLines[start] === newLines[start]) start += 1;
  let endOld = oldLines.length;
  let endNew = newLines.length;
  while (endOld > start && endNew > start && oldLines[endOld - 1] === newLines[endNew - 1]) {
    endOld -= 1;
    endNew -= 1;
  }
  if (at < start) return at + 1;
  if (at >= endOld) return at + 1 + (endNew - endOld);
  const text = oldLines[at];
  let found = -1;
  for (let i = start; i < endNew; i += 1) {
    if (newLines[i] !== text) continue;
    if (found < 0 || Math.abs(i - at) < Math.abs(found - at)) found = i;
  }
  if (found >= 0) return found + 1;
  // Строки в новой версии нет: место внутри изменённого куска переносится пропорционально
  const grown = endOld - start;
  const moved = grown > 0 ? start + Math.round(((at - start) * (endNew - start)) / grown) : start;
  return Math.min(Math.max(moved + 1, 1), Math.max(newLines.length, 1));
}

// Смещение прокрутки, которым прежнее место остаётся на экранной координате top: Тред или перенесённая
// строка кода встают на неё в перерисованном файле; null — якоря в новой разметке нет и трогать экран незачем.
export function resolveScrollDelta(anchor: LogicalAnchor, lookup: AnchorLookup): number | null {
  if (anchor.kind === 'thread') {
    const top = lookup.threadTop(anchor.filePath, anchor.threadKey);
    return top === null ? null : top - anchor.top;
  }
  if (anchor.kind === 'line') {
    const line = lookup.remapLine?.(anchor.filePath, anchor.side, anchor.line) ?? anchor.line;
    const top = lookup.lineTop(anchor.filePath, anchor.side, line);
    return top === null ? null : top - anchor.top;
  }
  const top = lookup.cardTop(anchor.filePath);
  return top === null ? null : top - anchor.top;
}
