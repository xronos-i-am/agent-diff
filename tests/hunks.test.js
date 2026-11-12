// Логика ханков страницы: раскрытие скрытых строк на патче из настоящего вида — два ханка, сдвиг
// на строку между сторонами, по промежутку сверху, между ханками и снизу.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {
  expand,
  expandable,
  gap,
  lineTargets,
  parsePatch,
  printPatch,
} = require('../.apm/skills/agent-diff/assets/hunks.js');

const HEAD = ['diff --git a/f b/f', '--- a/f', '+++ b/f'];
const FIRST = [' L3', '-old', '+L4', '+L5', ' L6'];
const SECOND = [' L9', '-old', '+L10', ' L11'];
const patch = (...rows) => `${[...HEAD, ...rows].join('\n')}\n`;
const PATCH = patch('@@ -3,3 +3,4 @@ top', ...FIRST, '@@ -8,3 +9,3 @@', ...SECOND);
const LINES = Array.from({length: 13}, (_, i) => `L${i + 1}`);
const file = () => ({view: PATCH, lines: LINES});

function expanded(...steps) {
  const f = file();
  for (const [k, dir, size] of steps) expand(f, k, dir, size);
  return f.view;
}

test('патч без правок печатается как был', () => {
  assert.equal(printPatch(parsePatch(PATCH)), PATCH);
});

test('строка без перевода в конце файла не считается в заголовке', () => {
  const p = patch('@@ -1,2 +1,2 @@', ' a', '-b', '\\ No newline at end of file', '+c', '\\ No newline at end of file');
  assert.equal(printPatch(parsePatch(p)), p);
});

test('заголовок без счётчиков получает их', () => {
  assert.equal(printPatch(parsePatch(patch('@@ -1 +1 @@', '-a', '+b'))), patch('@@ -1,1 +1,1 @@', '-a', '+b'));
});

test('одиночный \\r в хвосте заголовка не рвёт ханк', () => {
  const p = patch('@@ -1,1 +1,1 @@ a\rb', '-a', '+b');
  assert.equal(parsePatch(p).hunks.length, 1);
  assert.equal(printPatch(parsePatch(p)), p);
});

test('промежутки — строки новой версии перед ханками и после последнего', () => {
  const p = parsePatch(PATCH);
  assert.deepEqual(
    [0, 1, 2].map(k => gap(p, 13, k)),
    [
      [1, 2],
      [7, 8],
      [12, 13],
    ],
  );
});

test('вверх над первым ханком: номера обеих сторон сдвигаются', () => {
  assert.equal(expanded([0, 'up', 1]), patch('@@ -2,4 +2,5 @@ top', ' L2', ...FIRST, '@@ -8,3 +9,3 @@', ...SECOND));
});

test('вверх к ханку между ханками', () => {
  assert.equal(expanded([1, 'up', 1]), patch('@@ -3,3 +3,4 @@ top', ...FIRST, '@@ -7,4 +8,4 @@', ' L8', ...SECOND));
});

test('вниз от ханка: следующий ханк не меняется', () => {
  assert.equal(expanded([1, 'down', 1]), patch('@@ -3,4 +3,5 @@ top', ...FIRST, ' L7', '@@ -8,3 +9,3 @@', ...SECOND));
});

test('вниз после последнего ханка', () => {
  assert.equal(expanded([2, 'down', 1]), patch('@@ -3,3 +3,4 @@ top', ...FIRST, '@@ -8,4 +9,4 @@', ...SECOND, ' L12'));
});

test('целиком над первым ханком', () => {
  assert.equal(
    expanded([0, 'up', 2]),
    patch('@@ -1,5 +1,6 @@ top', ' L1', ' L2', ...FIRST, '@@ -8,3 +9,3 @@', ...SECOND),
  );
});

test('целиком после последнего ханка: ханки не склеиваются', () => {
  assert.equal(
    expanded([2, 'down', 2]),
    patch('@@ -3,3 +3,4 @@ top', ...FIRST, '@@ -8,5 +9,5 @@', ...SECOND, ' L12', ' L13'),
  );
});

test('размер больше промежутка раскрывает только промежуток', () => {
  assert.equal(expanded([0, 'up', 99]), expanded([0, 'up', 2]));
});

const MERGED = ['@@ -3,8 +3,9 @@ top', ...FIRST, ' L7', ' L8', ...SECOND];

test('промежуток между ханками целиком склеивает их', () => {
  for (const dir of ['up', 'down']) assert.equal(expanded([1, dir, 2]), patch(...MERGED));
});

test('раскрытие подряд с разных концов закрывает промежуток и склеивает ханки', () => {
  assert.equal(expanded([1, 'up', 1], [1, 'down', 1]), patch(...MERGED));
  assert.equal(expanded([1, 'down', 1], [1, 'down', 1]), patch(...MERGED));
});

test('раскрытие всех промежутков подряд даёт файл одним ханком', () => {
  assert.equal(
    expanded([0, 'up', 1], [0, 'up', 1], [1, 'up', 1], [1, 'up', 1], [1, 'down', 2]),
    patch('@@ -1,12 +1,13 @@ top', ' L1', ' L2', ...FIRST, ' L7', ' L8', ...SECOND, ' L12', ' L13'),
  );
});

test('раскрывается файл с одной парой версий и строками новой', () => {
  assert.ok(expandable(file(), parsePatch(PATCH)));
});

test('не раскрывается новый файл', () => {
  const view = patch('@@ -0,0 +1,2 @@', '+a', '+b');
  assert.ok(!expandable({view, lines: ['a', 'b']}, parsePatch(view)));
});

test('не раскрывается удалённый файл', () => {
  const view = patch('@@ -1,2 +0,0 @@', '-a', '-b');
  assert.ok(!expandable({view, lines: []}, parsePatch(view)));
});

test('не раскрывается патч без строк новой версии', () => {
  assert.ok(!expandable({view: PATCH, lines: []}, parsePatch(PATCH)));
});

test('не раскрывается сабмодуль: у ссылки на чужой коммит нет строк новой версии', () => {
  const view = [
    'diff --git a/sub b/sub',
    `index ${'1'.repeat(7)}..${'2'.repeat(7)} 160000`,
    '--- a/sub',
    '+++ b/sub',
    '@@ -1 +1 @@',
    `-Subproject commit ${'1'.repeat(40)}`,
    `+Subproject commit ${'2'.repeat(40)}`,
    '',
  ].join('\n');
  assert.ok(!expandable({view, lines: []}, parsePatch(view)));
});

test('не раскрывается смена типа файла: git пишет её двумя diff --git', () => {
  const view = [
    'diff --git a/f b/f',
    'deleted file mode 100644',
    '--- a/f',
    '+++ /dev/null',
    '@@ -1,2 +0,0 @@',
    '-a',
    '-b',
    'diff --git a/f b/f',
    'new file mode 120000',
    '--- /dev/null',
    '+++ b/f',
    '@@ -0,0 +1 @@',
    '+x',
    '\\ No newline at end of file',
    '',
  ].join('\n');
  assert.ok(!expandable({view, lines: ['x']}, parsePatch(view)));
});

test('не раскрывается смена типа пустого файла: первый diff --git без ханков', () => {
  const view = [
    'diff --git a/f b/f',
    'deleted file mode 100644',
    'diff --git a/f b/f',
    'new file mode 120000',
    '--- /dev/null',
    '+++ b/f',
    '@@ -0,0 +1 @@',
    '+x',
    '',
  ].join('\n');
  assert.ok(!expandable({view, lines: ['x']}, parsePatch(view)));
});

test('lineTargets: каждая строка патча ведёт к шапке, ханку или строке файла', () => {
  const patch = [
    'diff --git a/x b/x',
    '--- a/x',
    '+++ b/x',
    '@@ -3,3 +3,3 @@ f',
    ' ctx',
    '-old',
    '+new',
    '\\ No newline at end of file',
    ' tail',
    '@@ -20,1 +20,1 @@',
    '-a',
    '',
  ].join('\n');
  const t = lineTargets(patch);
  assert.deepEqual(t[0], {kind: 'head'});
  assert.deepEqual(t[3], {kind: 'hunk', hunk: 0});
  assert.deepEqual(t[4], {kind: 'new', n: 3, hunk: 0});
  assert.deepEqual(t[5], {kind: 'old', n: 4, hunk: 0});
  assert.deepEqual(t[6], {kind: 'new', n: 4, hunk: 0});
  assert.deepEqual(t[7], t[6]);
  assert.deepEqual(t[8], {kind: 'new', n: 5, hunk: 0});
  assert.deepEqual(t[9], {kind: 'hunk', hunk: 1});
  assert.deepEqual(t[10], {kind: 'old', n: 20, hunk: 1});
});
