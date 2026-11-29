// Математика окна диаграммы без DOM: вписывание схемы, ограничение панорамы краями окна и зум к точке.
// Масштаб абсолютный: 1 — натуральный размер схемы, поэтому 100% в окне означают её настоящую ширину.

export interface Size {
  w: number;
  h: number;
}

// Схема и окно, в которое она вписывается: пара едет вместе, чтобы содержимое и окно не перепутать
export interface DiagramFrame {
  content: Size;
  viewport: Size;
}

// Сдвиг схемы от центра окна в пикселях; при масштабе 1 схема стоит по центру
export interface DiagramView {
  scale: number;
  x: number;
  y: number;
}

export const MIN_SCALE = 0.25;
export const MAX_SCALE = 5;

// Масштаб «вписать целиком»: по меньшей стороне окна и не выше натурального размера, чтобы маленькая схема
// не растягивалась. Слишком большая схема может не влезть и в 25% — тогда её вписывание и остаётся пределом
export function fitScale({content, viewport}: DiagramFrame): number {
  if (!(content.w > 0 && content.h > 0 && viewport.w > 0 && viewport.h > 0)) return 1;
  return Math.min(1, viewport.w / content.w, viewport.h / content.h);
}

export function fitView(frame: DiagramFrame): DiagramView {
  return {scale: fitScale(frame), x: 0, y: 0};
}

// Сдвиг не уводит схему за края окна: меньше окна — она стоит по центру, больше — края схемы совпадают
// с краями окна, дальше сдвигать некуда
export function clampPan(view: DiagramView, {content, viewport}: DiagramFrame): DiagramView {
  const maxPan = (length: number, box: number): number => Math.max(0, (length * view.scale - box) / 2);
  // Нет запаса — схема меньше окна и стоит по центру, а не с отрицательным нулём
  const clamp = (value: number, max: number): number => (max === 0 ? 0 : Math.min(max, Math.max(-max, value)));
  return {
    scale: view.scale,
    x: clamp(view.x, maxPan(content.w, viewport.w)),
    y: clamp(view.y, maxPan(content.h, viewport.h)),
  };
}

// Зум колесом к точке окна в координатах от его центра: точка схемы под курсором остаётся на месте
export function zoomAt(
  view: DiagramView,
  frame: DiagramFrame,
  factor: number,
  point: {x: number; y: number},
): DiagramView {
  // Ниже 25% и ниже самого вписывания схема не уходит: иначе от неё не остаётся читаемого превью
  const min = Math.min(MIN_SCALE, fitScale(frame));
  const scale = Math.min(MAX_SCALE, Math.max(min, view.scale * factor));
  const ratio = scale / view.scale;
  return clampPan({scale, x: view.x * ratio + point.x * (1 - ratio), y: view.y * ratio + point.y * (1 - ratio)}, frame);
}
