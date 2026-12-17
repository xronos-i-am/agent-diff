// Навигация из Markdown и схем Mermaid на странице Разбора: разбор ссылок, привязка узлов и маршрутизация кликов.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
  executeNavigation,
  type NavHost,
  type NavTarget,
  resolveCodeRef,
  resolveDiagramClick,
  resolveDiagramNode,
} from '../frontend/src/nav.ts';

const FILES = [
  {old: 'src/app.ts', new: 'src/app.ts'},
  {old: 'src/old.ts', new: 'src/renamed.ts'},
];

function spyHost(lineFound = true): {host: NavHost; calls: string[]} {
  const calls: string[] = [];
  return {
    calls,
    host: {
      scrollToGroup: groupIndex => calls.push(`group:${groupIndex}`),
      ensureFileDrawn: fileIndex => {
        calls.push(`draw:${fileIndex}`);
        return true;
      },
      scrollToFile: fileIndex => calls.push(`file:${fileIndex}`),
      scrollToLine: (fileIndex, side, line) => {
        calls.push(`line:${fileIndex}:${side}:${line}`);
        return lineFound;
      },
    },
  };
}

// --- Оживление Markdown ---

test('путь существующего Файла разбора в обратных кавычках становится переходом', () => {
  assert.deepEqual(resolveCodeRef('src/app.ts', FILES), {kind: 'file', fileIndex: 0});
});

test('ссылка на строку стороны new становится переходом к строке', () => {
  assert.deepEqual(resolveCodeRef('src/app.ts new:17', FILES), {
    kind: 'file',
    fileIndex: 0,
    side: 'new',
    line: 17,
  });
});

test('ссылка на строку стороны old становится переходом к строке', () => {
  assert.deepEqual(resolveCodeRef('src/app.ts old:17', FILES), {
    kind: 'file',
    fileIndex: 0,
    side: 'old',
    line: 17,
  });
});

test('ссылка на первую строку стороны new становится переходом к строке 1', () => {
  assert.deepEqual(resolveCodeRef('src/app.ts new:1', FILES), {
    kind: 'file',
    fileIndex: 0,
    side: 'new',
    line: 1,
  });
});

// --- Выполнение перехода ---

test('переход к свёрнутому Файлу разбора раскрывает карточку, дорисовывает дифф и прокручивает к файлу', () => {
  const {host, calls} = spyHost();
  executeNavigation({kind: 'file', fileIndex: 0}, host);
  assert.deepEqual(calls, ['draw:0', 'file:0']);
});

test('переход к строке раскрывает карточку, дорисовывает дифф и прокручивает к строке с подсветкой', () => {
  const {host, calls} = spyHost(true);
  executeNavigation({kind: 'file', fileIndex: 0, side: 'new', line: 17}, host);
  assert.deepEqual(calls, ['draw:0', 'line:0:new:17']);
});

// --- Привязка узлов схемы Mermaid ---

test('узлы схемы с идентификаторами G2 и g2 привязываются к Группе чтения 2', () => {
  assert.deepEqual(resolveDiagramNode({dataId: 'G2', id: 'flowchart-G2-0'}, 3, FILES), {
    kind: 'group',
    groupIndex: 1,
  });
  assert.deepEqual(resolveDiagramNode({id: 'flowchart-g2-1'}, 3, FILES), {
    kind: 'group',
    groupIndex: 1,
  });
});

test('узел схемы с путём существующего Файла разбора привязывается к этому Файлу разбора', () => {
  assert.deepEqual(resolveDiagramNode({dataId: 'src/app.ts', id: 'flowchart-src/app.ts-0'}, 3, FILES), {
    kind: 'file',
    fileIndex: 0,
  });
});

test('узел схемы G1 привязывается к первой Группе чтения', () => {
  assert.deepEqual(resolveDiagramNode({dataId: 'G1', id: 'flowchart-G1-0'}, 3, FILES), {
    kind: 'group',
    groupIndex: 0,
  });
});

test('узел схемы G3 привязывается к последней Группе чтения', () => {
  assert.deepEqual(resolveDiagramNode({dataId: 'G3', id: 'flowchart-G3-0'}, 3, FILES), {
    kind: 'group',
    groupIndex: 2,
  });
});

// --- Разведение кликов по узлу и открытия Окна диаграммы ---

test('клик по узлу Группы чтения в Превью диаграммы переходит к группе без открытия Окна диаграммы', () => {
  const target: NavTarget = {kind: 'group', groupIndex: 1};
  assert.deepEqual(
    resolveDiagramClick({
      inWindow: false,
      interactive: true,
      isExpandButton: false,
      nodeTarget: target,
      inSvgBounds: true,
    }),
    {kind: 'navigate', target, closeWindow: false},
  );
});

test('клик по узлу Файла разбора в Превью диаграммы переходит к файлу с раскрытием без открытия Окна диаграммы', () => {
  const target: NavTarget = {kind: 'file', fileIndex: 0};
  const action = resolveDiagramClick({
    inWindow: false,
    interactive: true,
    isExpandButton: false,
    nodeTarget: target,
    inSvgBounds: true,
  });
  assert.deepEqual(action, {kind: 'navigate', target, closeWindow: false});
  const {host, calls} = spyHost();
  if (action.kind === 'navigate') executeNavigation(action.target, host);
  assert.deepEqual(calls, ['draw:0', 'file:0']);
});

test('клик по привязанному узлу в открытом Окне диаграммы закрывает окно и переходит к цели', () => {
  const target: NavTarget = {kind: 'group', groupIndex: 1};
  assert.deepEqual(
    resolveDiagramClick({
      inWindow: true,
      interactive: true,
      isExpandButton: false,
      nodeTarget: target,
      inSvgBounds: true,
      wasDragged: false,
    }),
    {kind: 'navigate', target, closeWindow: true},
  );
});

test('клик по фону или непривязанному элементу Превью диаграммы открывает Окно диаграммы', () => {
  assert.deepEqual(
    resolveDiagramClick({
      inWindow: false,
      interactive: true,
      isExpandButton: false,
      nodeTarget: null,
      inSvgBounds: true,
    }),
    {kind: 'open-window'},
  );
});

test('клик по кнопке увеличения в Превью диаграммы открывает Окно диаграммы', () => {
  assert.deepEqual(
    resolveDiagramClick({
      inWindow: false,
      interactive: true,
      isExpandButton: true,
      nodeTarget: null,
      inSvgBounds: false,
    }),
    {kind: 'open-window'},
  );
});

test('в режиме Вычитки переходы страницы Разбора не вмешиваются в Превью диаграммы и Окно диаграммы', () => {
  const target: NavTarget = {kind: 'group', groupIndex: 0};
  const preview = resolveDiagramClick({
    inWindow: false,
    interactive: false,
    isExpandButton: false,
    nodeTarget: target,
    inSvgBounds: true,
  });
  const win = resolveDiagramClick({
    inWindow: true,
    interactive: false,
    isExpandButton: false,
    nodeTarget: target,
    inSvgBounds: true,
    wasDragged: false,
  });
  assert.ok(preview.kind !== 'navigate');
  assert.ok(win.kind !== 'navigate');
});
