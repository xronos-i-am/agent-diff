// Чистые функции форматирования и моделирования данных страницы без DOM
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
  buildReadingList,
  computeInitialOpen,
  isDoc,
  label,
  lineLabel,
  messageLinks,
  movedTitle,
  plural,
  stat,
  threadRef,
  where,
} from '../frontend/src/format.ts';
import type {Thread} from '../frontend/src/talk.ts';
import type {CategoryKey, PageData} from '../frontend/src/types.ts';

const CATEGORIES: Record<CategoryKey, string> = {
  renamed: 'Переименованы',
  nocontent: 'Без содержимого',
  deleted: 'Удалены',
  binary: 'Бинарные',
  generated: 'Lock-файлы',
  read: 'Остальное',
};

test('label: переименованный файл показывает старый и новый путь, обычный — один путь', () => {
  assert.equal(label({old: 'a.py', new: 'b.py'}), 'a.py → b.py');
  assert.equal(label({old: 'a.py', new: 'a.py'}), 'a.py');
  assert.equal(label({old: 'gone.py', new: null}), 'gone.py');
  assert.equal(label({old: null, new: 'new.py'}), 'new.py');
});

test('stat: собирает счётчики, переносы, статус нового и переименованного файла', () => {
  assert.equal(stat({old: 'a', new: 'a', add: 3, del: 1}), '+3 −1');
  assert.equal(
    stat({old: 'a', new: 'b', status: 'R', sim: 85, moved_add: 2, moved_del: 2, detail: 'деталь'}),
    '+0 −0 · перенесено +2 −2 · переименован, сходство 85% · деталь',
  );
  assert.equal(stat({old: null, new: 'a', status: 'A', add: 5}), '+5 −0 · новый');
});

test('plural: склоняет слово «сообщение»', () => {
  assert.equal(plural(1), 'сообщение');
  assert.equal(plural(2), 'сообщения');
  assert.equal(plural(5), 'сообщений');
  assert.equal(plural(11), 'сообщений');
  assert.equal(plural(21), 'сообщение');
  assert.equal(plural(24), 'сообщения');
});

test('lineLabel и where: форматируют адресацию комментария', () => {
  assert.equal(lineLabel({path: null, side: null, start: null, end: null}), '');
  assert.equal(lineLabel({path: 'a.py', side: 'new', start: null, end: null}), 'шапка');
  assert.equal(lineLabel({path: 'a.py', side: 'new', start: 10, end: 10}), ':10');
  assert.equal(lineLabel({path: 'a.py', side: 'old', start: 3, end: 5}), '−:3–5');

  assert.equal(where({path: null}), 'без строки');
  assert.equal(where({path: 'a.py', side: 'old'}), 'a.py old');
  assert.equal(where({path: 'a.py', side: 'new', start: 4, end: 7}), 'a.py new:4–7');
});

test('threadRef: у треда человека — номер корневого сообщения, у треда агента — его id', () => {
  assert.equal(threadRef({id: 7, author: 'human'}), '#7');
  assert.equal(threadRef({id: 'a:summary', author: 'agent'}), 'a:summary');
  assert.equal(threadRef({id: 'q:1', author: 'agent'}), 'q:1');
  assert.equal(threadRef({id: 'g:main', author: 'agent'}), 'g:main');
  // Ещё не дошедший до сервера тред ссылки не имеет
  assert.equal(threadRef({id: undefined, author: 'human'}), '');
});

test('messageLinks: под ссылкой на тред — последние два сообщения человека, ранние скрыты многоточием', () => {
  const said = (id: number, text: string): Thread['items'][number] => ({
    type: 'sent',
    state: 'ok',
    id,
    text,
    err: undefined,
  });
  const agent = (text: string): Thread['items'][number] => ({type: 'agent', text, slot: `slots/${text}`});
  const links = (items: Thread['items'], resolved = false) => messageLinks({items, resolved});

  // Корневое сообщение уже показано в самой ссылке на тред: строка под ней — только про следующие
  assert.deepEqual(links([said(7, 'вопрос'), agent('ответ')]), {links: [], hidden: 0});
  assert.deepEqual(links([said(7, 'вопрос'), agent('ответ'), said(9, 'уточнение')]), {
    links: [{index: 2, id: 9, failed: false, text: 'уточнение'}],
    hidden: 0,
  });
  // Ответ агента в конце не мешает: ссылки ведут к сообщениям человека, а не к последней строке треда
  assert.deepEqual(links([said(7, 'a'), said(9, 'b'), agent('ответ'), said(11, 'c')]).links, [
    {index: 1, id: 9, failed: false, text: 'b'},
    {index: 3, id: 11, failed: false, text: 'c'},
  ]);
  // Длинный тред панель не растягивает: видны два последних, ранние — за «…»
  const long = links([said(7, 'a'), said(9, 'b'), said(11, 'c'), said(13, 'd'), said(15, 'e')]);
  assert.deepEqual(
    long.links.map(link => link.id),
    [13, 15],
  );
  assert.equal(long.hidden, 2);
  // У треда агента своё слово стоит в ссылке на тред, поэтому ссылками становятся все сообщения человека
  assert.deepEqual(links([agent('вопрос агента'), said(8, 'ответ человека')]).links, [
    {index: 1, id: 8, failed: false, text: 'ответ человека'},
  ]);
  // Провалившаяся отправка не выдаётся за ожидающую доставки: панель пометит её ✗, а не ⏳
  const failed: Thread['items'][number] = {type: 'sent', state: 'fail', id: undefined, text: 'не ушло', err: 'сеть'};
  assert.deepEqual(links([said(7, 'a'), failed]).links, [{index: 1, id: undefined, failed: true, text: 'не ушло'}]);
  // Решённый тред свёрнут: сообщений в разметке нет, вести к ним некуда
  assert.deepEqual(links([said(7, 'a'), said(9, 'b')], true), {links: [], hidden: 0});
});

test('isDoc: срабатывает только в live.doc для непустых markdown-файлов', () => {
  assert.equal(isDoc({old: null, new: 'README.md', lines: ['# h']}, {live: {doc: true}}), true);
  assert.equal(isDoc({old: null, new: 'README.MD', lines: []}, {live: {doc: true}}), false);
  assert.equal(isDoc({old: null, new: 'a.py', lines: ['x']}, {live: {doc: true}}), false);
  assert.equal(isDoc({old: null, new: 'README.md', lines: ['x']}, {live: null}), false);
});

test('movedTitle: берёт адрес парного блока и падает на общий текст вне пар', () => {
  const pairs = [{from: 'a.py', from_start: 10, from_end: 12, to: 'b.py', to_start: 20, to_end: 22}];
  assert.equal(movedTitle(pairs, 'old', 'a.py', 11), 'перенесено в b.py:20–22');
  assert.equal(movedTitle(pairs, 'new', 'b.py', 20), 'перенесено из a.py:10–12');
  assert.equal(movedTitle(pairs, 'old', 'other.py', 1), 'перенесено (строка ушла в другое место)');
});

test('buildReadingList: группирует подряд идущие группы одной темы', () => {
  const list = buildReadingList([
    {title: 'Старт', files: [{file: 0}]},
    {title: 'Ядро', theme: 'UI', files: [{file: 1}, {file: 2}]},
    {title: 'Тесты', theme: 'UI', files: []},
    {title: 'Финал', files: [{file: 3}]},
  ]);
  assert.deepEqual(list, [
    {kind: 'item', index: 0, title: 'Старт', count: 1},
    {
      kind: 'theme',
      title: 'UI',
      items: [
        {index: 1, title: 'Ядро', count: 2},
        {index: 2, title: 'Тесты', count: 0},
      ],
    },
    {kind: 'item', index: 3, title: 'Финал', count: 1},
  ]);
});

test('computeInitialOpen: роль same и механика свёрнуты, явное f.open имеет приоритет', () => {
  const data: PageData = {
    title: 't',
    repo: 'r',
    old: '1',
    head: '2',
    version: 1,
    titles: {general: 'Общие', group: 'Группы', out: 'Вне диффа'},
    pairs: [],
    files: [
      {old: 'a.py', new: 'a.py', key: 'k0', category: 'read'},
      {old: 'b.py', new: 'b.py', key: 'k1', category: 'read'},
      {old: 'c.py', new: 'c.py', key: 'k2', category: 'read', open: false},
      {old: 'd.lock', new: 'd.lock', key: 'k3', category: 'generated'},
    ],
    ann: {
      summary: '',
      groups: [
        {
          title: 'G',
          files: [
            {file: 0, role: 'read'},
            {file: 1, role: 'same'},
            {file: 2, role: 'read'},
          ],
        },
      ],
    },
  };
  const {openByKey} = computeInitialOpen(data, CATEGORIES);
  assert.equal(openByKey.get('k0'), true);
  assert.equal(openByKey.get('k1'), false);
  assert.equal(openByKey.get('k2'), false);
  assert.equal(openByKey.get('k3'), false);
});
