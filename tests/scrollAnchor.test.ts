// Логический якорь прокрутки при перерисовке файла в Живом разборе.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {captureLogicalAnchor, remapLineByLines, resolveScrollDelta} from '../frontend/src/scrollAnchor.ts';

test('При перерисовке файла область просмотра удерживает видимый Тред', () => {
  const anchor = captureLogicalAnchor({
    filePath: 'a.py',
    cardTop: -400,
    visibleThread: {threadKey: 14, top: 120},
    visibleLine: {side: 'new', line: 26, top: 80},
  });
  assert.deepEqual(anchor, {kind: 'thread', filePath: 'a.py', threadKey: 14, top: 120});

  // После вставки 14 строк выше тред сместился вниз на 280 px (с 120 до 400)
  const delta = resolveScrollDelta(anchor, {
    threadTop: (path, key) => (path === 'a.py' && key === 14 ? 400 : null),
    lineTop: () => null,
    cardTop: () => -400,
  });
  assert.equal(delta, 280);
});

test('Без видимого Треда область просмотра удерживает видимую строку кода по Дельте', () => {
  const anchor = captureLogicalAnchor({
    filePath: 'a.py',
    cardTop: -300,
    visibleThread: null,
    visibleLine: {side: 'new', line: 20, top: 90},
  });
  assert.deepEqual(anchor, {kind: 'line', filePath: 'a.py', side: 'new', line: 20, top: 90});

  const oldLines = Array.from({length: 30}, (_, i) => `line${i + 1}`);
  const newLines = ['inserted1', 'inserted2', 'inserted3', ...oldLines];
  const mapped = remapLineByLines(oldLines, newLines, 20);
  assert.equal(mapped, 23);

  const delta = resolveScrollDelta(anchor, {
    threadTop: () => null,
    lineTop: (path, side, line) => (path === 'a.py' && side === 'new' && line === 23 ? 150 : null),
    cardTop: () => -300,
    remapLine: (_path, _side, line) => remapLineByLines(oldLines, newLines, line),
  });
  assert.equal(delta, 60);
});
