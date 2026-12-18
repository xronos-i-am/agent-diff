// Чистые функции форматирования и моделирования данных страницы без DOM
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
  buildReadingList,
  clampSplit,
  computeInitialOpen,
  displayGroups,
  docMode,
  imagePlural,
  isDoc,
  isReanalyzeBlocked,
  label,
  mergeOpenState,
  messageLinks,
  movedTitle,
  pageMode,
  plural,
  previewText,
  stat,
  where,
} from '../frontend/src/format.ts';
import type {ReaskState, Thread} from '../frontend/src/talk.ts';
import type {AnnotationGroup, CategoryKey, PageData} from '../frontend/src/types.ts';

const CATEGORIES: Record<CategoryKey, string> = {
  renamed: 'Переименованы',
  nocontent: 'Без содержимого',
  deleted: 'Удалены',
  binary: 'Бинарные',
  generated: 'Сгенерированные',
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

test('imagePlural и previewText: пустой текст с картинками показывается их числом', () => {
  assert.equal(imagePlural(1), 'изображение');
  assert.equal(imagePlural(2), 'изображения');
  assert.equal(imagePlural(5), 'изображений');
  assert.equal(imagePlural(11), 'изображений');
  assert.equal(imagePlural(21), 'изображение');
  const images = [{url: 'images/a.png', mime: 'image/png', name: 'a.png'}];
  assert.equal(previewText('', images), '1 изображение');
  assert.equal(previewText('', [...images, ...images]), '2 изображения');
  assert.equal(previewText('сказано', images), 'сказано');
  assert.equal(previewText('', []), '');
});

test('where: форматирует адресацию комментария', () => {
  assert.equal(where({path: null}), 'без строки');
  // Якорь без строк — файл целиком: сторона в подписи не участвует
  assert.equal(where({path: 'a.py', side: 'old'}), 'a.py');
  assert.equal(where({path: 'a.py', side: 'new', start: null, end: null}), 'a.py');
  assert.equal(where({path: 'a.py', side: 'new', start: 4, end: 7}), 'a.py new:4–7');
});

test('messageLinks: под тредом — до двух последних реплик любого автора, ранние скрыты многоточием', () => {
  const said = (id: number, text: string): Thread['items'][number] => ({
    type: 'sent',
    state: 'ok',
    id,
    text,
    err: undefined,
  });
  const agent = (id: number, text: string): Thread['items'][number] => ({type: 'agent', id, text});
  const links = (items: Thread['items'], resolved = false) => messageLinks({items, resolved});

  // Корневое сообщение уже показано в главной строке треда; первая реплика (агента) показывается под тредом
  assert.deepEqual(links([said(7, 'вопрос'), agent(8, 'ответ')]), {
    links: [{index: 1, author: 'agent', id: 8, failed: false, text: 'ответ'}],
    hidden: 0,
  });
  assert.deepEqual(links([said(7, 'вопрос'), agent(8, 'ответ'), said(9, 'уточнение')]), {
    links: [
      {index: 1, author: 'agent', id: 8, failed: false, text: 'ответ'},
      {index: 2, author: 'human', id: 9, failed: false, text: 'уточнение'},
    ],
    hidden: 0,
  });
  // Индикатор ожидания (wait) в ссылки не попадает
  assert.deepEqual(links([said(7, 'вопрос'), {type: 'wait'}]), {links: [], hidden: 0});
  // Длинный тред панель не растягивает: видны две последние реплики любого автора, ранние — за «…»
  const long = links([said(7, 'a'), agent(8, 'b'), said(9, 'c'), agent(10, 'd'), said(11, 'e')]);
  assert.deepEqual(
    long.links.map(link => [link.author, link.id]),
    [
      ['agent', 10],
      ['human', 11],
    ],
  );
  assert.equal(long.hidden, 2);
  // У треда агента своё слово стоит в главной строке, под ней — реплики
  assert.deepEqual(links([agent(1, 'вопрос агента'), said(2, 'ответ человека')]).links, [
    {index: 1, author: 'human', id: 2, failed: false, text: 'ответ человека'},
  ]);
  // Провалившаяся отправка не выдаётся за ожидающую доставки: панель пометит её ✗, а не ⏳
  const failed: Thread['items'][number] = {type: 'sent', state: 'fail', id: undefined, text: 'не ушло', err: 'сеть'};
  assert.deepEqual(links([said(7, 'a'), failed]).links, [
    {index: 1, author: 'human', id: undefined, failed: true, text: 'не ушло'},
  ]);
  // Сообщение из одних картинок панель показывает их числом, а не пустой строкой
  const picture = {url: 'images/a.png', mime: 'image/png', name: 'a.png'};
  const withImage: Thread['items'][number] = {
    type: 'sent',
    state: 'ok',
    id: 9,
    text: '',
    err: undefined,
    images: [picture],
  };
  assert.deepEqual(links([said(7, 'a'), withImage]).links, [
    {index: 1, author: 'human', id: 9, failed: false, text: '1 изображение'},
  ]);
  // Решённый тред свёрнут: сообщений в разметке нет, вести к ним некуда
  assert.deepEqual(links([said(7, 'a'), said(9, 'b')], true), {links: [], hidden: 0});
});

test('isDoc: срабатывает только в live.doc для непустых markdown-файлов', () => {
  assert.equal(isDoc({old: null, new: 'README.md', lines: ['# h']}, {live: {doc: true}}), true);
  assert.equal(isDoc({old: null, new: 'README.MD', lines: []}, {live: {doc: true}}), false);
  assert.equal(isDoc({old: null, new: 'a.py', lines: ['x']}, {live: {doc: true}}), false);
  assert.equal(isDoc({old: null, new: 'README.md', lines: ['x']}, {live: null}), false);
});

test('docMode: вычитка включается только настройкой live.doc', () => {
  assert.equal(docMode({live: {doc: true}}), true);
  assert.equal(docMode({live: {doc: []}}), true);
  assert.equal(docMode({live: {doc: null}}), false);
  assert.equal(docMode({live: null}), false);
});

test('pageMode: рабочее дерево — local, фиксированная ревизия — remote', () => {
  assert.equal(pageMode({live: {}}), 'local');
  assert.equal(pageMode({live: {doc: null}}), 'local');
  assert.equal(pageMode({live: null}), 'remote');
  assert.equal(pageMode({}), 'remote');
});

test('clampSplit: доля левой колонки в 15–85% с шагом 0.1% и округлением', () => {
  assert.equal(clampSplit(500, 0, 1000), 50);
  assert.equal(clampSplit(477.77, 100, 1000), 37.8);
  // Указатель за пределами полосы упирается в ближний предел
  assert.equal(clampSplit(-500, 100, 1000), 15);
  assert.equal(clampSplit(2000, 100, 1000), 85);
  // Нулевая и отрицательная ширина не дают NaN: остаётся равная пропорция
  assert.equal(clampSplit(500, 100, 0), 50);
  assert.equal(clampSplit(500, 100, -10), 50);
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
    version: '1',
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
  const openByKey = computeInitialOpen(data, CATEGORIES);
  assert.equal(openByKey.get('a.py'), true);
  assert.equal(openByKey.get('b.py'), false);
  assert.equal(openByKey.get('c.py'), false);
  assert.equal(openByKey.get('d.lock'), false);
});

test('mergeOpenState: сохраняет ручное сворачивание при смене patch и применяет дефолты для новых файлов', () => {
  const prev = new Map<string, boolean>([
    ['a.py', false],
    ['b.py', true],
  ]);
  const nextData: PageData = {
    title: 't',
    repo: 'r',
    old: '1',
    head: '3',
    version: '2',
    titles: {general: 'Общие', group: 'Группы', out: 'Вне диффа'},
    pairs: [],
    files: [
      {old: 'a.py', new: 'a.py', key: 'k0-new', patch: '@@ -1 +1 @@\n-x\n+y', category: 'read'},
      {old: 'b.py', new: 'b.py', key: 'k1-new', patch: '@@ -1 +1 @@\n-a\n+b', category: 'read'},
      {old: null, new: 'new.py', key: 'k2', category: 'read'},
      {old: null, new: 'same.py', key: 'k3', category: 'read'},
      {old: null, new: 'gen.lock', key: 'k4', category: 'generated'},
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
            {file: 3, role: 'same'},
          ],
        },
      ],
    },
  };
  const merged = mergeOpenState(prev, nextData, CATEGORIES);
  // Ручное сворачивание a.py и раскрытие b.py сохранились несмотря на новые key и patch
  assert.equal(merged.get('a.py'), false);
  assert.equal(merged.get('b.py'), true);
  // Новые файлы получили начальное состояние по своей роли/категории
  assert.equal(merged.get('new.py'), true);
  assert.equal(merged.get('same.py'), false);
  assert.equal(merged.get('gen.lock'), false);
});

const FORBIDDEN_SYSTEM_TITLES = new Set(['Читать', 'Без разбора', 'Без группы']);

function assertNoEmptyGroups(groups: AnnotationGroup[]) {
  assert.equal(
    groups.some(g => (g.files?.length ?? 0) === 0),
    false,
    'в группах не должно быть опустевшей группы',
  );
}

function assertSystemGroupInvariant(groups: AnnotationGroup[]) {
  const placeholders = groups.filter(g => g.placeholder);
  assert.ok(placeholders.length <= 1, 'системная группа должна быть не более одной');
  for (const g of groups) {
    assert.equal(
      FORBIDDEN_SYSTEM_TITLES.has(g.title || ''),
      false,
      `запрещённый прежний заголовок системной группы: ${g.title}`,
    );
  }
  for (const g of placeholders) {
    assert.equal(g.description || '', '', 'у системной группы не должно быть описания');
  }
}

test('Перенесённая Группа чтения с ровно 1 Файлом разбора отображается', () => {
  const groups: AnnotationGroup[] = [
    {title: 'Ядро', files: [{file: 0, role: 'read'}]},
    {title: 'Опустевшая', files: []},
  ];
  const shown = displayGroups(groups, {view: false, agentOff: null, reanalyzing: false});
  assertNoEmptyGroups(shown);
  assert.deepEqual(
    shown.map(g => g.title),
    ['Ядро'],
  );
});

test('При первичном разборе и слушающем Агенте файлы вне Групп чтения попадают в «Агент думает»', () => {
  const groups: AnnotationGroup[] = [
    {
      title: 'Ещё не описаны агентом',
      description: 'Агент не отнёс эти файлы ни к одной группе.',
      placeholder: true,
      files: [{file: 0}, {file: 1}],
    },
  ];
  const shown = displayGroups(groups, {view: false, agentOff: null, reanalyzing: false});
  assertNoEmptyGroups(shown);
  assertSystemGroupInvariant(shown);
  assert.equal(shown.length, 1);
  assert.equal(shown[0].title, 'Агент думает');
  assert.equal(shown[0].description, '');
  assert.equal(shown[0].placeholder, true);
});

test('При повторном разборе и слушающем Агенте файлы вне Групп чтения попадают в «Агент думает»', () => {
  const groups: AnnotationGroup[] = [
    {title: 'Ядро', placeholder: false, files: [{file: 0}]},
    {title: 'Ещё не описаны агентом', description: '', placeholder: true, files: [{file: 1}]},
  ];
  const shown = displayGroups(groups, {view: false, agentOff: null, reanalyzing: true});
  assertNoEmptyGroups(shown);
  assertSystemGroupInvariant(shown);
  assert.deepEqual(
    shown.map(g => g.title),
    ['Ядро', 'Агент думает'],
  );
  assert.equal(shown[1].description, '');
});

test('В состоянии «в покое» новый файл вне Групп чтения попадает в «Ещё не описаны агентом»', () => {
  const groups: AnnotationGroup[] = [
    {title: 'Ядро', placeholder: false, files: [{file: 0}]},
    {title: 'Ещё не описаны агентом', description: '', placeholder: true, files: [{file: 1}]},
  ];
  const shown = displayGroups(groups, {view: false, agentOff: null, reanalyzing: false});
  assertNoEmptyGroups(shown);
  assertSystemGroupInvariant(shown);
  assert.deepEqual(
    shown.map(g => g.title),
    ['Ядро', 'Ещё не описаны агентом'],
  );
  assert.equal(shown[1].description, '');
});

test('При Агенте в состоянии «не ждёт» файлы вне Групп чтения попадают в «Ещё не описаны агентом»', () => {
  const agentOff = 'Агент сейчас не ждёт сообщений';
  const primary = displayGroups([{title: 'Ещё не описаны агентом', placeholder: true, files: [{file: 0}]}], {
    view: false,
    agentOff,
    reanalyzing: false,
  });
  const duringReanalyze = displayGroups(
    [
      {title: 'Ядро', placeholder: false, files: [{file: 0}]},
      {title: 'Ещё не описаны агентом', placeholder: true, files: [{file: 1}]},
    ],
    {view: false, agentOff, reanalyzing: true},
  );
  assertNoEmptyGroups(primary);
  assertSystemGroupInvariant(primary);
  assertNoEmptyGroups(duringReanalyze);
  assertSystemGroupInvariant(duringReanalyze);
  assert.deepEqual(
    primary.map(g => g.title),
    ['Ещё не описаны агентом'],
  );
  assert.deepEqual(
    duringReanalyze.map(g => g.title),
    ['Ядро', 'Ещё не описаны агентом'],
  );
});

test('В сохранённом HTML файлы вне Групп чтения попадают в «Ещё не описаны агентом»', () => {
  const groups: AnnotationGroup[] = [{title: 'Ещё не описаны агентом', placeholder: true, files: [{file: 0}]}];
  const shown = displayGroups(groups, {view: true, agentOff: null, reanalyzing: true});
  assertNoEmptyGroups(shown);
  assertSystemGroupInvariant(shown);
  assert.deepEqual(
    shown.map(g => g.title),
    ['Ещё не описаны агентом'],
  );
});

test('isReanalyzeBlocked: активная просьба блокирует кнопку только при слушающем агенте', () => {
  const off = 'Агент сейчас не ждёт сообщений';
  const cases: Array<[ReaskState | null, string | null, boolean]> = [
    [null, null, false],
    [{state: 'fail', analyzed: 'a1', err: 'нет сервера'}, null, false],
    [{state: 'sending', analyzed: 'a1'}, null, true],
    [{state: 'late', analyzed: 'a1', id: 5}, null, true],
    [{state: 'ok', analyzed: 'a1', id: 5}, null, true],
    [{state: 'ok', analyzed: 'a1', id: 5}, off, false],
    [{state: 'sending', analyzed: 'a1'}, off, false],
  ];
  for (const [reask, agentOff, expected] of cases) {
    assert.equal(isReanalyzeBlocked(reask, agentOff), expected, JSON.stringify({reask, agentOff}));
  }
});
