// Оглавление файлов: порядок чтения и дерево без DOM
import assert from 'node:assert/strict';
import {test} from 'node:test';
import type {TreeNode} from '../frontend/src/toc.ts';
import * as toc from '../frontend/src/toc.ts';

const CATS = ['renamed', 'nocontent', 'deleted', 'binary', 'generated', 'read'];
const file = (old: string | null, now: string | null, category = 'read') => ({old, new: now, category});

test('порядок чтения: группы с номером, потом непустые категории механики; файл из группы не повторяется', () => {
  const files = [
    file('a.py', 'a.py'),
    file('old.py', 'new.py', 'renamed'),
    file('gone.py', null, 'deleted'),
    file(null, 'logo.png', 'binary'),
    file('b.py', 'b.py', 'read'),
  ];
  const groups = [
    {title: 'Ядро', files: [{file: 0}, {file: 4}]},
    {title: 'Пусто', files: []},
  ];
  const sections = toc.reading(files, groups, CATS);
  assert.deepEqual(
    sections.map(s => [s.kind, s.kind === 'group' ? s.title : undefined, s.target, s.files]),
    [
      ['group', '1. Ядро', 'g0', [0, 4]],
      ['group', '2. Пусто', 'g1', []],
      ['category', undefined, 'mech-renamed', [1]],
      ['category', undefined, 'mech-deleted', [2]],
      ['category', undefined, 'mech-binary', [3]],
    ],
  );
  assert.deepEqual(
    sections.filter(s => s.kind === 'category').map(s => s.key),
    ['renamed', 'deleted', 'binary'],
  );
});

test('нумерация: группы одной темы подряд — 1.1, 1.2 под номером темы, без темы — плоско', () => {
  const groups = [{}, {theme: 'А'}, {theme: 'А'}, {theme: 'Б'}, {}, {theme: 'А'}];
  assert.deepEqual(
    toc.outline(groups).map(o => [o.label, o.theme, o.top]),
    [
      ['1', '', 0],
      ['2.1', 'А', 2],
      ['2.2', '', 0],
      ['3.1', 'Б', 3],
      ['4', '', 0],
      ['5.1', 'А', 5],
    ],
  );
});

test('порядок чтения: у первой группы темы — заголовок темы, номера вложенные', () => {
  const files = [file('a.py', 'a.py'), file('b.py', 'b.py')];
  const groups = [
    {title: 'Ядро', theme: 'Разбор', files: [{file: 0}]},
    {title: 'Тесты', theme: 'Разбор', files: [{file: 1}]},
  ];
  const sections = toc.reading(files, groups, CATS);
  assert.deepEqual(
    sections.map(s => [
      s.kind === 'group' ? s.title : undefined,
      s.kind === 'group' ? s.theme : undefined,
      s.kind === 'group' ? s.nested : undefined,
    ]),
    [
      ['1.1. Ядро', '1. Разбор', true],
      ['1.2. Тесты', '', true],
    ],
  );
});

type ShapeNode = string | {dir: string; path: string; children: ShapeNode[]};
const shape = (nodes: TreeNode[]): ShapeNode[] =>
  nodes.map(n => (n.type === 'dir' ? {dir: n.name, path: n.path, children: shape(n.children)} : n.label));

test('дерево: цепочка каталогов склеена, каталоги раньше файлов, всё по алфавиту', () => {
  const files = [file('z.md', 'z.md'), file('src/app/b.ts', 'src/app/b.ts'), file('src/app/a.ts', 'src/app/a.ts')];
  files.push(file('docs/x.md', 'docs/x.md'), file('src/app/lib/c.ts', 'src/app/lib/c.ts'));
  assert.deepEqual(shape(toc.tree(files)), [
    {dir: 'docs', path: 'docs/', children: ['x.md']},
    {
      dir: 'src/app',
      path: 'src/app/',
      children: [{dir: 'lib', path: 'src/app/lib/', children: ['c.ts']}, 'a.ts', 'b.ts'],
    },
    'z.md',
  ]);
});

test('каталог с файлом рядом с единственным подкаталогом не склеивается', () => {
  const files = [file('a/f.ts', 'a/f.ts'), file('a/b/g.ts', 'a/b/g.ts')];
  assert.deepEqual(shape(toc.tree(files)), [
    {dir: 'a', path: 'a/', children: [{dir: 'b', path: 'a/b/', children: ['g.ts']}, 'f.ts']},
  ]);
});

test('переименованный файл стоит один раз по новому пути; удалённый — по старому', () => {
  const files = [
    file('src/old.ts', 'src/new.ts', 'renamed'),
    file('lib/m.ts', 'src/m.ts', 'renamed'),
    file('gone/x.ts', null, 'deleted'),
  ];
  const nodes = toc.tree(files);
  assert.deepEqual(shape(nodes), [
    {dir: 'gone', path: 'gone/', children: ['x.ts']},
    {dir: 'src', path: 'src/', children: ['lib/m.ts → m.ts', 'old.ts → new.ts']},
  ]);
  const all = JSON.stringify(nodes).match(/"file":\d+/g);
  assert.equal(all?.length, 3);
});

test('дерево: порядок без учёта регистра, каталоги — по склеенному имени', () => {
  const files = [
    file('b.ts', 'b.ts'),
    file('README.md', 'README.md'),
    file('z/q/1.ts', 'z/q/1.ts'),
    file('a/b/2.ts', 'a/b/2.ts'),
  ];
  assert.deepEqual(
    toc.tree(files).map(n => n.name),
    ['a/b', 'z/q', 'b.ts', 'README.md'],
  );
});
