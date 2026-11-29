// Математика окна диаграммы: вписывание, ограничение панорамы краями и зум к точке — без DOM.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
  clampPan,
  type DiagramFrame,
  fitScale,
  fitView,
  MAX_SCALE,
  MIN_SCALE,
  zoomAt,
} from '../frontend/src/diagramZoom.ts';

const content = {w: 1000, h: 1000};
const viewport = {w: 400, h: 400};
const frame: DiagramFrame = {content, viewport};

// Точка схемы под точкой окна; координаты точки окна — от его центра, как в компоненте
const under = (view: {scale: number; x: number; y: number}, point: {x: number; y: number}) => {
  const left = view.x - (content.w * view.scale) / 2;
  const top = view.y - (content.h * view.scale) / 2;
  return {x: (point.x - left) / view.scale, y: (point.y - top) / view.scale};
};

test('вписывание: по меньшей стороне окна и не выше натурального размера', () => {
  assert.equal(fitScale({content: {w: 1000, h: 500}, viewport}), 0.4);
  assert.equal(fitScale({content: {w: 500, h: 1000}, viewport}), 0.4);
  // Маленькая схема не растягивается до окна
  assert.equal(fitScale({content: {w: 100, h: 50}, viewport}), 1);
  // Нечего вписывать — масштаб по умолчанию
  assert.equal(fitScale({content: {w: 0, h: 0}, viewport}), 1);
});

test('вписанный вид стоит по центру окна', () => {
  assert.deepEqual(fitView({content: {w: 1000, h: 500}, viewport}), {scale: 0.4, x: 0, y: 0});
});

test('панорама: схема больше окна ограничена её краями, меньше окна — по центру', () => {
  assert.deepEqual(clampPan({scale: 1, x: 900, y: -900}, frame), {scale: 1, x: 300, y: -300});
  assert.deepEqual(clampPan({scale: 0.2, x: 50, y: -50}, frame), {scale: 0.2, x: 0, y: 0});
});

test('зум к курсору оставляет точку схемы под ним на месте', () => {
  const start = fitView(frame);
  const point = {x: 100, y: 50};
  const before = under(start, point);
  const next = zoomAt(start, frame, 2, point);
  assert.equal(next.scale, 0.8);
  const after = under(next, point);
  assert.ok(Math.abs(after.x - before.x) < 1e-9);
  assert.ok(Math.abs(after.y - before.y) < 1e-9);
});

test('зум держится в 25–500% и не уходит ниже вписывания очень большой схемы', () => {
  const start = fitView(frame);
  assert.equal(zoomAt(start, frame, 100, {x: 0, y: 0}).scale, MAX_SCALE);
  assert.equal(zoomAt({scale: 1, x: 0, y: 0}, frame, 0.001, {x: 0, y: 0}).scale, MIN_SCALE);
  // Схема, которая и вписанной занимает меньше 25%: открыть её целиком важнее нижней границы ручного зума,
  // поэтому вписанный вид и остаётся пределом
  const huge: DiagramFrame = {content: {w: 10000, h: 10000}, viewport};
  const fitted = fitView(huge);
  assert.equal(fitted.scale, 0.04);
  assert.equal(zoomAt(fitted, huge, 0.5, {x: 0, y: 0}).scale, fitted.scale);
});
