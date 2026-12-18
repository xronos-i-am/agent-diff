// Логика Переписки страницы: состояния сообщений, сквозная нумерация #N, непрочитанное по id агента,
// выход из диффа, переименование и гонка отправки со свежим снимком.
import assert from 'node:assert/strict';
import {afterEach, test} from 'node:test';
import {createTalk, fragmentOf, pathOf, selectionOf, type TalkApi} from '../frontend/src/talk.ts';
import type {ServerDiscussion} from '../frontend/src/types.ts';

// Инварианты фичи «Не показывать тосты при повторном разборе»: хук после каждого теста читает
// зарегистрированные модели и проверяет общее состояние непрочитанного, а не локальные переменные теста.
interface Watched {
  talk: TalkApi;
  // Номера, которые обязаны остаться непрочитанными до просмотра
  unread: number[];
}

const watched: Watched[] = [];

const watchTalk = (talk: TalkApi): Watched => {
  const entry: Watched = {talk, unread: []};
  watched.push(entry);
  return entry;
};

afterEach(() => {
  // Реестр забирается целиком до проверок: упавшая проверка не оставляет записи следующему тесту
  const entries = watched.splice(0, watched.length);
  for (const entry of entries) {
    const unread = entry.talk.unread();
    const ids = unread.map(m => m.id);
    // [INV-2] в непрочитанном нет скрытых записей: каждая живёт в существующем треде
    for (const m of unread) assert.ok(entry.talk.thread(m.thread), `[INV-2] нет треда ${m.thread} для #${m.id}`);
    // [INV-3] одна запись — не больше одного тоста
    assert.equal(new Set(ids).size, ids.length, '[INV-3] сообщение объявлено непрочитанным дважды');
    // [INV-3] записи вне первой пачки остаются непрочитанными до просмотра
    for (const id of entry.unread) assert.ok(ids.includes(id), `[INV-3] #${id} обязан остаться непрочитанным`);
    // [INV-1] тост «Разбор обновлён» отдаётся не больше одного раза на просьбу
    assert.equal(entry.talk.takeReaskDone(), false, '[INV-1] тост «Разбор обновлён» показан повторно');
  }
});

const FILES = [
  {old: 'old.py', new: 'a.py'},
  {old: 'del.py', new: null},
  {old: null, new: 'add.py'},
];

const human = (
  id: number,
  path: string | null,
  start: number | null,
  end: number | null,
  text: string,
  extra: Partial<ServerDiscussion> = {},
): ServerDiscussion => ({
  id,
  author: 'human',
  origin: 'human_question',
  text,
  replies: [],
  status: 'open',
  anchor: {path, side: 'new', start, end, lost: false},
  ...extra,
});

const agent = (
  id: number,
  path: string | null,
  start: number | null,
  text: string,
  extra: Partial<ServerDiscussion> = {},
): ServerDiscussion => ({
  id,
  author: 'agent',
  origin: 'annotation',
  text,
  replies: [],
  status: 'open',
  anchor: {path, side: 'new', start, end: start, lost: false},
  ...extra,
});

const question = (id: number, text: string, extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id,
  author: 'agent',
  origin: 'agent_question',
  text,
  replies: [],
  status: 'open',
  anchor: {path: null, side: null, start: null, end: null, lost: false},
  ...extra,
});

const group = (id: number, index: number, text: string, extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id,
  author: 'agent',
  origin: 'annotation_group',
  group: index,
  text,
  replies: [],
  status: 'open',
  anchor: {path: null, side: null, start: null, end: null, lost: false},
  ...extra,
});

const summary = (id: number, text: string, extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id,
  author: 'agent',
  origin: 'annotation_summary',
  text,
  replies: [],
  status: 'open',
  anchor: {path: null, side: null, start: null, end: null, lost: false},
  ...extra,
});

test('тред файла целиком: путь без строк, без «В PR/MR», ниже аннотации', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 1,
    discussions: [agent(1, 'a.py', null, 'о файле')],
  });
  const picked = talk.fileSelection(0);
  assert.ok(picked);
  assert.equal(picked.path, 'a.py');
  assert.equal(picked.side, 'new');
  assert.equal(picked.start, null);
  assert.equal(picked.end, null);
  const root = talk.send({...picked, text: 'убери файл целиком'});
  talk.sent(root.key, {id: 2, delivered: true});

  // Номер корня задаёт порядок: аннотация разбора выше нового человеческого треда
  const threads = talk.fileThreads(0);
  assert.deepEqual(
    threads.map(t => t.id),
    [1, 2],
  );
  assert.equal(threads[0].canReply, true);
  // Якорь без строки в PR/MR не публикуется
  assert.equal(threads[0].canToReview, false);
  assert.equal(threads[1].line, null);
  assert.equal(threads[1].path, 'a.py');
  assert.equal(threads[1].side, 'new');

  // У удалённого файла якорь стоит на старой стороне и находит свою карточку
  const gone = talk.fileSelection(1);
  assert.ok(gone);
  assert.equal(gone.path, 'del.py');
  const del = talk.send({...gone, text: 'удали'});
  talk.sent(del.key, {id: 3, delivered: true});
  assert.equal(talk.fileThreads(1)[0].id, 3);
  assert.equal(talk.outOfDiff().length, 0);
});

test('треды файла идут по номеру корня: вопрос агента не обгоняет более раннего человека', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 1,
    discussions: [
      agent(1, 'a.py', null, 'аннотация'),
      // Сервер отдаёт вопросы агента раньше человеческих сообщений — порядок задаёт номер корня
      agent(5, 'a.py', null, 'вопрос', {origin: 'agent_question'}),
      human(4, 'a.py', null, null, 'человек'),
    ],
  });
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.id),
    [1, 4, 5],
  );
  // Ещё не отправленный тред стоит последним
  const anchor = talk.fileSelection(0);
  assert.ok(anchor);
  const pending = talk.send({...anchor, text: 'черновик'});
  assert.equal(talk.fileThreads(0).at(-1)?.key, pending.rootKey);
});

test('pathOf берёт путь своей стороны, а у добавленного и удалённого — единственный', () => {
  assert.equal(pathOf(FILES[0], 'old'), 'old.py');
  assert.equal(pathOf(FILES[0], 'new'), 'a.py');
  assert.equal(pathOf(FILES[1], 'new'), 'del.py');
  assert.equal(pathOf(FILES[2], 'old'), 'add.py');
});

test('переходы состояний: sending → late → ok и sending → fail', () => {
  const talk = createTalk({files: FILES});

  const first = talk.send({path: 'a.py', side: 'new', start: 10, end: 12, code: 'y', text: 'вопрос'});
  assert.ok(first.client_id);
  assert.equal(talk.thread(first.rootKey)?.line, 12);
  assert.deepEqual(talk.thread(first.rootKey)?.items, [
    {type: 'sent', state: 'sending', id: undefined, text: 'вопрос', err: undefined},
  ]);
  assert.deepEqual(talk.thinking(), []);
  assert.equal(talk.hasLate(), false);

  assert.equal(talk.sent(first.key, {id: 1, delivered: false}), first.rootKey);
  assert.equal(talk.hasLate(), true);
  assert.deepEqual(talk.thinking(), []);
  assert.deepEqual(talk.thread(first.rootKey)?.items, [
    {type: 'sent', state: 'late', id: 1, text: 'вопрос', err: undefined},
  ]);

  assert.deepEqual(talk.deliver(1), {threads: [first.rootKey], reask: false});
  assert.equal(talk.hasLate(), false);
  assert.deepEqual(talk.thinking(), [1]);
  assert.deepEqual(talk.thread(first.rootKey)?.items, [
    {type: 'sent', state: 'ok', id: 1, text: 'вопрос', err: undefined},
    {type: 'wait'},
  ]);

  const bad = talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'z', text: 'упадёт'});
  assert.equal(talk.fail(bad.key, 'сервер недоступен'), bad.rootKey);
  assert.deepEqual(talk.thread(bad.rootKey)?.items, [
    {type: 'sent', state: 'fail', id: undefined, text: 'упадёт', err: 'сервер недоступен'},
  ]);
});

test('правка и отмена сообщения, которое агент ещё не получил', () => {
  const talk = createTalk({files: FILES});
  const asked = talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x', text: 'вопос'});
  talk.sent(asked.key, {id: 1, delivered: false});

  assert.equal(talk.pendingText(1), 'вопос');
  assert.equal(talk.edit(1, 'вопрос'), asked.rootKey);
  assert.equal(talk.pendingText(1), 'вопрос');
  assert.deepEqual(talk.thread(asked.rootKey)?.items, [
    {type: 'sent', state: 'late', id: 1, text: 'вопрос', err: undefined},
  ]);
  assert.equal(talk.thread(asked.rootKey)?.text, 'вопрос');

  talk.deliver(1);
  assert.equal(talk.pendingText(1), null);
  assert.equal(talk.edit(1, 'поздно'), null);
  assert.equal(talk.cancel(1), null);
  const kept = talk.thread(asked.rootKey)?.items[0];
  assert.equal(kept?.type === 'sent' ? kept.text : null, 'вопрос');

  const second = talk.send({path: 'a.py', side: 'new', start: 2, end: 2, code: 'y', text: 'вторая'});
  talk.sent(second.key, {id: 2, delivered: false});
  assert.equal(talk.cancel(2), second.rootKey);
  assert.equal(talk.thread(second.rootKey), null);
  assert.equal(talk.counts().total, 1);
});

test('правка и отмена сообщения в треде агента оставляют его слово', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 0,
    discussions: [agent(1, 'a.py', 3, 'сменилось')],
  });
  const [x] = talk.fileThreads(0);
  const reply = talk.send({...talk.select(x), text: 'а почему?', thread: x.id as number});
  talk.sent(reply.key, {id: 2, delivered: false});

  assert.equal(talk.edit(2, 'а почему так?'), x.key);
  assert.deepEqual(
    talk.thread(x.key)?.items.map(item => (item.type === 'sent' ? ['sent', item.text] : [item.type])),
    [['agent'], ['sent', 'а почему так?']],
  );

  assert.equal(talk.cancel(2), x.key);
  assert.deepEqual(
    talk.thread(x.key)?.items.map(item => item.type),
    ['agent'],
  );
  assert.equal(talk.thread(x.key)?.canReply, true);
  assert.deepEqual(talk.snapshot()[0].replies, []);
});

test('тред и ответы агента через place с reply_to', () => {
  const talk = createTalk({files: FILES});
  const root = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'x', text: 'первый'});
  talk.sent(root.key, {id: 1, delivered: true});
  assert.deepEqual(talk.thinking(), [1]);

  talk.place({
    files: FILES,
    delivered: 1,
    discussions: [
      human(1, 'a.py', 3, 3, 'первый', {
        replies: [{id: 2, author: 'agent', text: 'ответ 1', reply_to: 1}],
      }),
    ],
  });
  assert.deepEqual(talk.thinking(), []);
  // Номер сообщения в тулбаре ведёт к его месту в треде
  assert.deepEqual(talk.messagePlace(1), {thread: root.rootKey, index: 0});
  assert.equal(talk.messagePlace(99), null);
  assert.equal(talk.thread(root.rootKey)?.canReply, true);
  assert.deepEqual(talk.thread(root.rootKey)?.items, [
    {type: 'sent', state: 'ok', id: 1, text: 'первый', err: undefined},
    {type: 'agent', id: 2, text: 'ответ 1'},
  ]);

  const follow = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'x', text: 'второй', thread: 1});
  assert.equal(follow.rootKey, root.rootKey);
  assert.equal(talk.thread(root.rootKey)?.canReply, false);
  talk.sent(follow.key, {id: 3, delivered: true});
  assert.deepEqual(talk.thinking(), [3]);

  talk.place({
    files: FILES,
    delivered: 3,
    discussions: [
      human(1, 'a.py', 3, 3, 'первый', {
        replies: [
          {id: 2, author: 'agent', text: 'ответ 1', reply_to: 1},
          {id: 3, author: 'human', text: 'второй'},
          {id: 4, author: 'agent', text: 'ответ 2', reply_to: 3},
        ],
      }),
    ],
  });
  assert.deepEqual(talk.thinking(), []);
  assert.equal(talk.thread(root.rootKey)?.canReply, true);
  assert.deepEqual(talk.thread(root.rootKey)?.items, [
    {type: 'sent', state: 'ok', id: 1, text: 'первый', err: undefined},
    {type: 'agent', id: 2, text: 'ответ 1'},
    {type: 'sent', state: 'ok', id: 3, text: 'второй', err: undefined},
    {type: 'agent', id: 4, text: 'ответ 2'},
  ]);
});

test('начальная загрузка, сообщения вне диффа и смена пути при переносе на новый снимок', () => {
  const talk = createTalk({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 1,
    discussions: [
      human(1, 'a.py', 4, 6, 'в диффе', {
        code: 'c',
        replies: [{id: 2, author: 'agent', text: 'ответ', reply_to: 1}],
      }),
      human(3, 'gone.py', 1, 1, 'ушёл', {code: 'g'}),
    ],
  });

  const inFile = talk.fileThreads(0);
  const out = talk.outOfDiff();
  assert.equal(inFile.length, 1);
  assert.equal(inFile[0].id, 1);
  assert.equal(inFile[0].line, 6);
  assert.equal(inFile[0].code, 'c');
  assert.equal(inFile[0].items[0].type, 'sent');
  if (inFile[0].items[0].type === 'sent') assert.equal(inFile[0].items[0].state, 'ok');
  assert.deepEqual(inFile[0].items[1], {type: 'agent', id: 2, text: 'ответ'});
  assert.equal(out.length, 1);
  assert.equal(out[0].id, 3);
  assert.equal(out[0].path, 'gone.py');
  if (out[0].items[0].type === 'sent') assert.equal(out[0].items[0].state, 'late');

  const key1 = inFile[0].key;
  const key2 = out[0].key;
  const deliveredKeys = talk.place({
    files: [{old: 'gone.py', new: 'gone.py'}],
    delivered: 3,
    discussions: [
      human(1, 'a.py', null, null, 'в диффе', {replies: [{id: 2, author: 'agent', text: 'ответ', reply_to: 1}]}),
      human(3, 'gone.py', 1, 1, 'ушёл'),
    ],
  });
  assert.deepEqual(deliveredKeys, [key2]);
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.key),
    [key2],
  );
  assert.deepEqual(
    talk.outOfDiff().map(t => [t.key, t.start, t.line]),
    [[key1, null, null]],
  );
  const item2 = talk.thread(key2)?.items[0];
  if (item2?.type === 'sent') assert.equal(item2.state, 'ok');

  talk.place({
    files: [{old: 'gone.py', new: 'renamed.py'}],
    delivered: 3,
    discussions: [human(3, 'renamed.py', 10, 12, 'ушёл')],
  });
  const moved = talk.thread(key2);
  assert.equal(moved?.file, 0);
  assert.equal(moved?.path, 'renamed.py');
  assert.equal(moved?.start, 10);
  assert.equal(moved?.end, 12);
  assert.equal(moved?.line, 12);
});

test('гонка с новым снимком: сообщение без id узнаётся по client_id и не дублируется', () => {
  const talk = createTalk({files: [{old: 'a.py', new: 'a.py'}]});
  const sent1 = talk.send({path: 'a.py', side: 'new', start: 5, end: 5, code: 'x = 1', text: 'почему?'});

  talk.place({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 0,
    discussions: [
      human(1, 'a.py', 2, 2, 'без client_id'),
      human(2, 'a.py', 8, 8, 'почему?', {client_id: sent1.client_id}),
    ],
  });

  const threads = talk.fileThreads(0);
  assert.equal(threads.length, 2);
  const mine = talk.thread(sent1.rootKey);
  assert.equal(mine?.line, 8);
  assert.equal(mine?.start, 8);

  assert.equal(talk.sent(sent1.key, {id: 2, delivered: true}), sent1.rootKey);
  assert.equal(talk.fileThreads(0).length, 2);
  assert.equal(talk.thread(sent1.rootKey)?.id, 2);
  const firstItem = talk.thread(sent1.rootKey)?.items[0];
  if (firstItem?.type === 'sent') assert.equal(firstItem.state, 'ok');
});

test('комментарий агента и ответ человека в одном треде; удаление убирает тред целиком', () => {
  const talk = createTalk({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 2,
    discussions: [
      agent(1, 'a.py', 3, 'сменилось значение', {
        replies: [
          {id: 2, author: 'human', text: 'почему?'},
          {id: 3, author: 'agent', text: 'по задаче', reply_to: 2},
        ],
      }),
      agent(4, 'a.py', null, 'про файл'),
    ],
  });
  const [x, y] = talk.fileThreads(0);
  assert.deepEqual(x.items, [
    {type: 'agent', id: 1, text: 'сменилось значение'},
    {type: 'sent', state: 'ok', id: 2, text: 'почему?', err: undefined},
    {type: 'agent', id: 3, text: 'по задаче'},
  ]);
  assert.deepEqual([x.author, x.id, x.replies, x.last, x.waiting, x.canReply], ['agent', 1, 2, 'agent', false, true]);
  assert.deepEqual([y.author, y.replies, y.canReply, y.waiting], ['agent', 0, true, false]);

  // Удалённый комментарий #1 исчезает вместе со своим тредом
  talk.place({files: [{old: 'a.py', new: 'a.py'}], delivered: 2, discussions: [agent(4, 'a.py', null, 'про файл')]});
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.id),
    [4],
  );
  assert.equal(talk.counts().total, 1);
});

test('панель: порядок групп и тредов, ⏳ и ✗, счётчики', () => {
  const files = [
    {old: 'a.py', new: 'a.py'},
    {old: 'b.py', new: 'b.py'},
    {old: 'c.py', new: 'c.py'},
  ];
  const talk = createTalk({
    files,
    delivered: 10,
    discussions: [
      human(1, 'gone.py', 1, 1, 'вне диффа'),
      human(2, null, null, null, 'общий'),
      agent(3, 'b.py', 9, 'поздно'),
      agent(4, 'b.py', null, 'шапка'),
      agent(5, 'b.py', null, 'потеряна', {
        anchor: {path: 'b.py', side: 'new', start: null, end: null, lost: true},
      }),
      agent(6, 'b.py', 2, 'рано'),
      agent(7, 'c.py', 1, 'в c'),
      human(8, 'a.py', 7, 8, 'вопрос', {
        replies: [
          {id: 9, author: 'agent', text: 'ответ', reply_to: 8},
          {id: 10, author: 'human', text: 'ещё'},
        ],
      }),
    ],
  });
  const groups = talk.listing([2, 0, 1]);
  assert.deepEqual(
    groups.map(g => [g.kind, g.file]),
    [
      ['general', undefined],
      ['file', 2],
      ['file', 0],
      ['file', 1],
      ['out', undefined],
    ],
  );
  assert.deepEqual(
    groups[3].threads.map(t => t.id),
    [4, 5, 6, 3],
  );
  assert.equal(groups[0].threads[0].text, 'общий');

  const asked = groups[2].threads[0];
  assert.deepEqual([asked.waiting, asked.replies, asked.last], [true, 2, 'human']);
  assert.deepEqual(talk.counts(), {total: 8, waiting: 3});

  const bad = talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x', text: 'упадёт'});
  talk.fail(bad.key, 'нет сервера');
  const failed = talk.thread(bad.rootKey);
  assert.deepEqual([failed?.failed, failed?.waiting], [true, false]);
  assert.deepEqual(talk.counts(), {total: 9, waiting: 3});
});

test('непрочитанное: по id сообщения агента, включая замену summary и description', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [summary(1, 'первое summary'), group(2, 0, 'первое описание'), human(3, 'a.py', 4, 4, 'вопрос')],
  });
  // После начальной загрузки всё прочитано
  assert.deepEqual(talk.unread(), []);

  const [thread] = talk.fileThreads(0);
  // Новый ответ агента #4 и замена summary #5 + описания группы #6 становятся непрочитанными
  talk.place({
    files: FILES,
    delivered: 3,
    discussions: [
      summary(5, 'новое summary'),
      group(6, 0, 'новое описание'),
      human(3, 'a.py', 4, 4, 'вопрос', {replies: [{id: 4, author: 'agent', text: 'ответ', reply_to: 3}]}),
    ],
  });
  assert.deepEqual(
    talk.unread().map(m => [m.id, m.text]),
    [
      [5, 'новое summary'],
      [6, 'новое описание'],
      [4, 'ответ'],
    ],
  );
  assert.equal(talk.unread().find(m => m.id === 4)?.thread, thread.key);

  // Повторный place не дублирует непрочитанное
  talk.place({
    files: FILES,
    delivered: 3,
    discussions: [
      summary(5, 'новое summary'),
      group(6, 0, 'новое описание'),
      human(3, 'a.py', 4, 4, 'вопрос', {replies: [{id: 4, author: 'agent', text: 'ответ', reply_to: 3}]}),
    ],
  });
  assert.equal(talk.unread().length, 3);

  // Прочитанное уходит из списка, повторная отметка возвращает false
  assert.equal(talk.markRead(4), true);
  assert.equal(talk.markRead(4), false);
  assert.deepEqual(
    talk.unread().map(m => m.id),
    [5, 6],
  );

  // Удалённые сообщения исчезают из unread
  talk.place({files: FILES, delivered: 3, discussions: [human(3, 'a.py', 4, 4, 'вопрос')]});
  assert.deepEqual(talk.unread(), []);
});

test('повторный анализ очищает треды и непрочитанное, новая аннотация снова непрочитана', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 3,
    discussions: [summary(1, 'старое summary'), group(2, 0, 'старое описание'), human(3, 'a.py', 4, 4, 'вопрос')],
  });
  // Ответ #4, новое summary #5 и описание группы #6 пришли при открытой странице
  talk.place({
    files: FILES,
    delivered: 3,
    discussions: [
      summary(5, 'новое summary'),
      group(6, 0, 'новое описание'),
      human(3, 'a.py', 4, 4, 'вопрос', {replies: [{id: 4, author: 'agent', text: 'ответ', reply_to: 3}]}),
    ],
  });
  assert.deepEqual(
    talk.unread().map(m => m.id),
    [5, 6, 4],
  );

  // Повторный анализ: сервер удалил все прежние треды, в discussions остаётся только сама просьба, которую не показывают
  talk.place({files: FILES, delivered: 7, discussions: []});
  assert.deepEqual(talk.unread(), []);
  // Отметки исчезнувших #N сняты вместе с тредами, а не просто отфильтрованы на выдаче
  assert.equal(talk.markRead(5), false);
  assert.equal(talk.markRead(6), false);
  assert.equal(talk.markRead(4), false);

  // Новая аннотация приходит с бо́льшими #N и снова становится непрочитанной
  talk.place({
    files: FILES,
    delivered: 7,
    discussions: [
      summary(8, 'свежее summary'),
      group(9, 0, 'свежее описание'),
      agent(10, 'a.py', 2, 'новый комментарий'),
    ],
  });
  assert.deepEqual(
    talk.unread().map(m => m.id),
    [8, 9, 10],
  );
  assert.equal(talk.fileThreads(0)[0].text, 'новый комментарий');
});

test('clearDrafts убирает не дошедшие до сервера сообщения, принятые оставляет', () => {
  const talk = createTalk({files: FILES, delivered: 1, discussions: [human(1, 'a.py', 1, 1, 'старый')]});
  const failed = talk.send({path: 'a.py', side: 'new', start: 2, end: 2, code: 'x', text: 'не дошло'});
  talk.fail(failed.key, 'сервер недоступен');
  const queued = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'y', text: 'в очереди'});
  talk.sent(queued.key, {id: 2, delivered: false});

  talk.clearDrafts();
  // Принятые сервером #1 и #2 остаются, а неудачная отправка после очистки страницы не переживает её
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.text),
    ['старый', 'в очереди'],
  );
});

test('listing: файл вне порядка чтения не теряется', () => {
  const talk = createTalk({
    files: [
      {old: 'a.py', new: 'a.py'},
      {old: 'b.py', new: 'b.py'},
    ],
    discussions: [human(1, 'a.py', 1, 1, 'q'), human(2, 'b.py', 1, 1, 'q')],
  });
  assert.deepEqual(
    talk.listing([1]).map(g => g.file),
    [1, 0],
  );
});

test('статус приходит с сервера, и place называет треды, у которых он сменился', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [agent(1, 'a.py', 1, 'слово', {status: 'resolved'}), human(2, 'a.py', 2, 2, 'q')],
  });
  const [a, h] = talk.fileThreads(0);
  assert.deepEqual([a.resolved, h.resolved], [true, false]);
  const changed = talk.place({
    files: FILES,
    discussions: [agent(1, 'a.py', 1, 'слово'), human(2, 'a.py', 2, 2, 'q', {status: 'resolved'})],
  });
  assert.deepEqual(changed.sort(), [a.key, h.key].sort());
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.resolved),
    [false, true],
  );
  assert.deepEqual(
    talk.place({
      files: FILES,
      discussions: [agent(1, 'a.py', 1, 'слово'), human(2, 'a.py', 2, 2, 'q', {status: 'resolved'})],
    }),
    [],
  );
});

test('setStatus меняет статус по числовому id; треду без id статус не ставится', () => {
  const talk = createTalk({files: FILES, discussions: [agent(1, 'a.py', 1, 'слово')]});
  const [a] = talk.fileThreads(0);
  assert.deepEqual(talk.setStatus(a.key, 'resolved'), {id: 1, status: 'resolved', was: 'open'});
  assert.equal(talk.thread(a.key)?.resolved, true);
  assert.equal(talk.thread(a.key)?.canReply, false);
  assert.deepEqual(talk.setStatus(a.key, 'open'), {id: 1, status: 'open', was: 'resolved'});
  const fresh = talk.send({path: 'a.py', side: 'new', start: 5, end: 5, code: 'c', text: 'q'});
  assert.equal(talk.setStatus(fresh.rootKey, 'resolved'), null);
  assert.equal(talk.setStatus(999, 'resolved'), null);
});

test('новое сообщение человека снова открывает решённый тред', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [agent(1, 'a.py', 1, 'слово', {status: 'resolved'})],
  });
  const [a] = talk.fileThreads(0);
  talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'c', text: 'а почему?', thread: a.id as number});
  assert.equal(talk.thread(a.key)?.resolved, false);
});

test('решённое не меняет счётчик и порядок списка: последнее слово человека остаётся в ожидании', () => {
  const waiting = human(2, 'a.py', 2, 2, 'q', {status: 'resolved'});
  const talk = createTalk({files: FILES, delivered: 2, discussions: [waiting, agent(1, 'a.py', 1, 'слово')]});
  assert.deepEqual(talk.counts(), {total: 2, waiting: 1});
  const order = talk.listing([0]).flatMap(g => g.threads.map(t => t.id));
  const open = createTalk({
    files: FILES,
    delivered: 2,
    discussions: [{...waiting, status: 'open'}, agent(1, 'a.py', 1, 'слово')],
  });
  assert.deepEqual(
    order,
    open.listing([0]).flatMap(g => g.threads.map(t => t.id)),
  );
});

test('selectionOf берёт только выделение: путь, сторону, диапазон, фрагмент и код', () => {
  assert.deepEqual(selectionOf({path: 'a.py', side: 'new', start: 1, end: 2, code: 'x'}), {
    path: 'a.py',
    side: 'new',
    start: 1,
    end: 2,
    code: 'x',
  });
  assert.deepEqual(
    selectionOf({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x', start_col: 3, end_col: 4, fragment: 'y'}),
    {path: 'a.py', side: 'new', start: 1, end: 1, code: 'x', start_col: 3, end_col: 4, fragment: 'y'},
  );
});

test('fragmentOf: конец включительный, у многострочного границы на первой и последней строке', () => {
  assert.equal(fragmentOf('    return 200', 5, 10), 'return');
  assert.equal(fragmentOf('x', 1, 1), 'x');
  assert.equal(fragmentOf('a = 1\nb = 2\nc = 3', 3, 2), '= 1\nb = 2\nc ');
});

test('select: из индекса файла и стороны выводит путь, из треда берёт готовый', () => {
  const talk = createTalk({files: FILES});
  const span = {side: 'old' as const, start: 3, end: 4, code: 'x'};
  assert.deepEqual(talk.select({file: 0, ...span}), {file: 0, path: 'old.py', ...span});
  assert.deepEqual(talk.select({file: 1, ...span, side: 'new'}), {file: 1, path: 'del.py', ...span, side: 'new'});
  const {rootKey} = talk.send({path: 'old.py', ...span, text: 'q'});
  const t = talk.thread(rootKey);
  assert.ok(t);
  const again = talk.select(t);
  assert.deepEqual(again, {file: 0, path: 'old.py', ...span});
});

test('вложения: send, place, snapshot и pendingImages не теряют картинки', () => {
  const image = (url: string, name: string) => ({url, mime: 'image/png', name});
  const talk = createTalk({files: FILES});
  const root = talk.send({
    path: 'a.py',
    side: 'new',
    start: 1,
    end: 1,
    code: 'x',
    text: '',
    images: [image('data:image/png;base64,AA==', 'shot.png')],
  });
  assert.deepEqual(
    root.payload.images?.map(i => i.name),
    ['shot.png'],
  );
  const item = talk.thread(root.rootKey)?.items[0];
  assert.equal(item?.type, 'sent');
  if (item?.type === 'sent')
    assert.deepEqual(
      item.images?.map(i => i.name),
      ['shot.png'],
    );

  talk.sent(root.key, {id: 1, delivered: false});
  assert.deepEqual(
    talk.pendingImages(1)?.map(i => i.name),
    ['shot.png'],
  );
  assert.equal(talk.pendingText(1), '');
  // Правка текста вложения не трогает
  assert.equal(talk.edit(1, 'описание'), root.rootKey);
  assert.deepEqual(
    talk.pendingImages(1)?.map(i => i.name),
    ['shot.png'],
  );

  // Сервер сохранил файл: страница получает относительный адрес, а не base64
  const stored = image('images/aaaa.png', 'shot.png');
  talk.place({
    files: FILES,
    delivered: 1,
    discussions: [human(1, 'a.py', 1, 1, 'описание', {images: [stored]})],
  });
  const placed = talk.thread(root.rootKey)?.items[0];
  assert.equal(placed?.type, 'sent');
  if (placed?.type === 'sent') assert.deepEqual(placed.images, [stored]);

  const replyImage = image('images/bbbb.png', 'reply.png');
  talk.send({
    path: 'a.py',
    side: 'new',
    start: 1,
    end: 1,
    code: 'x',
    text: '',
    thread: 1,
    images: [replyImage],
  });
  const snap = JSON.parse(JSON.stringify(talk.snapshot()));
  assert.deepEqual(snap[0].images, [stored]);
  assert.deepEqual(snap[0].replies[0].images, [replyImage]);
});

test('send отдаёт payload для сервера: выделение, текст, тред и client_id', () => {
  const talk = createTalk({files: FILES});
  const {payload, client_id} = talk.send({
    path: 'a.py',
    side: 'new',
    start: 1,
    end: 2,
    code: 'c',
    text: 'вопрос',
    rows: [1],
  });
  assert.deepEqual(payload, {
    path: 'a.py',
    side: 'new',
    start: 1,
    end: 2,
    code: 'c',
    text: 'вопрос',
    thread: null,
    client_id,
  });
});

test('фрагмент с колонками: payload, тред и снимок сохраняют границы и текст', () => {
  const talk = createTalk({files: FILES});
  const span = {
    path: 'a.py',
    side: 'new' as const,
    start: 2,
    end: 3,
    code: 'x = 1\ny = 2',
    start_col: 3,
    end_col: 2,
    fragment: '= 1\ny ',
  };
  const {payload, rootKey} = talk.send({...span, text: 'тут'});
  assert.deepEqual(payload, {...span, text: 'тут', thread: null, client_id: payload.client_id});
  const t = talk.thread(rootKey);
  assert.ok(t);
  assert.deepEqual([t.start_col, t.end_col, t.fragment], [3, 2, '= 1\ny ']);
  const snap = JSON.parse(JSON.stringify(talk.snapshot()));
  assert.deepEqual([snap[0].start_col, snap[0].end_col, snap[0].fragment], [3, 2, '= 1\ny ']);
  const back = createTalk({files: FILES, delivered: 1, discussions: snap});
  const [restored] = back.listing([0])[0].threads;
  assert.deepEqual(
    [restored.start, restored.end, restored.start_col, restored.end_col, restored.fragment],
    [2, 3, 3, 2, '= 1\ny '],
  );
});

test('вопрос агента: общий, ждёт ответа человека, числовой id', () => {
  const talk = createTalk({files: FILES, delivered: 0, discussions: [question(5, 'намеренно?')]});
  const [q] = talk.general();
  assert.deepEqual([q.author, q.origin, q.id, q.canReply, q.waiting], ['agent', 'agent_question', 5, true, true]);
  assert.deepEqual(talk.counts(), {total: 1, waiting: 1});
  const {payload} = talk.send({path: null, text: 'да', thread: q.id as number});
  assert.equal(payload.thread, 5);
  assert.equal(talk.general().length, 1);
});

test('вопрос агента: после ответа человека ждёт агента, после слова агента — снова человека, снятый не считается', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 2,
    discussions: [question(1, 'раз?', {replies: [{id: 2, author: 'human', text: 'да'}]})],
  });
  assert.equal(talk.counts().waiting, 1);
  const answered = createTalk({
    files: FILES,
    delivered: 2,
    discussions: [
      question(1, 'раз?', {
        replies: [
          {id: 2, author: 'human', text: 'да'},
          {id: 3, author: 'agent', text: 'понял, а ещё?', reply_to: 2},
        ],
      }),
    ],
  });
  const [a] = answered.general();
  assert.deepEqual([a.last, a.waiting, a.replies], ['agent', true, 2]);
  const withdrawn = createTalk({files: FILES, delivered: 1, discussions: [question(1, 'раз?', {status: 'resolved'})]});
  assert.deepEqual(withdrawn.counts(), {total: 1, waiting: 0});
  assert.equal(withdrawn.general()[0].resolved, true);
});

test('вопрос агента к строке стоит у файла, а потерявший строку — в шапке с пометкой', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 0,
    discussions: [
      question(1, 'здесь?', {anchor: {path: 'a.py', side: 'new', start: 2, end: 2, lost: false}}),
      question(2, 'была тут', {anchor: {path: 'a.py', side: 'new', start: null, end: null, lost: true}}),
    ],
  });
  assert.deepEqual(
    talk.fileThreads(0).map(t => [t.id, t.line, t.lost]),
    [
      [1, 2, false],
      [2, null, true],
    ],
  );
});

test('snapshot отдаёт треды, из которых createTalk восстанавливает ответы и статусы', () => {
  const initial = {
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 2,
    discussions: [
      agent(1, 'a.py', 5, 'порт сменился', {
        replies: [
          {id: 2, author: 'human', text: 'почему?'},
          {id: 3, author: 'agent', text: 'так надо', reply_to: 2},
        ],
      }),
      human(4, 'a.py', 10, 12, 'вопрос', {
        code: 'var x = 1;',
        replies: [{id: 5, author: 'agent', text: 'ответ на вопрос 4', reply_to: 4}],
      }),
    ],
  };
  const talk = createTalk(initial);
  const follow = talk.send({
    path: 'a.py',
    side: 'new',
    start: 5,
    end: 5,
    code: '',
    text: 'ясно',
    thread: 1,
  });
  talk.sent(follow.key, {id: 6, delivered: true});

  const t2 = talk.fileThreads(0).find(t => t.id === 4);
  assert.ok(t2);
  talk.setStatus(t2.key, 'resolved');

  const snap = JSON.parse(JSON.stringify(talk.snapshot()));
  assert.equal(snap.length, 2);

  const restored = createTalk({files: initial.files, discussions: snap});
  const threads = restored.fileThreads(0);
  assert.equal(threads.length, 2);

  const rAgent = threads.find(t => t.id === 1);
  assert.ok(rAgent);
  assert.deepEqual(
    rAgent.items.map(item => [item.type, item.type === 'wait' ? undefined : item.text]),
    [
      ['agent', 'порт сменился'],
      ['sent', 'почему?'],
      ['agent', 'так надо'],
      ['sent', 'ясно'],
      ['wait', undefined],
    ],
  );

  const rHuman = threads.find(t => t.id === 4);
  assert.ok(rHuman);
  assert.equal(rHuman.resolved, true);
  assert.deepEqual(
    rHuman.items.map(item => [item.type, item.type === 'wait' ? undefined : item.text]),
    [
      ['sent', 'вопрос'],
      ['agent', 'ответ на вопрос 4'],
    ],
  );
});

test('описание группы — тред под заголовком, а не общий тред', () => {
  const talk = createTalk({files: FILES, discussions: [group(1, 0, 'новая команда')]});
  const g = talk.group(0);
  assert.ok(g);
  assert.deepEqual([g.origin, g.group, g.text, g.canReply], ['annotation_group', 0, 'новая команда', true]);
  assert.deepEqual(talk.general(), []);
  assert.deepEqual(
    talk.listing([0]).map(g => g.kind),
    ['group'],
  );
  assert.equal(talk.snapshot()[0].group, 0);
  assert.equal(talk.counts().total, 1);
});

test('панель показывает треды групп отдельным разделом «Группы»', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [group(1, 0, 'новая команда'), human(2, null, null, null, 'общий вопрос')],
  });
  const sections = talk.listing([0]);
  assert.deepEqual(
    sections.map(s => s.kind),
    ['general', 'group'],
  );
  assert.deepEqual(
    sections[1].threads.map(t => t.id),
    [1],
  );
});

test('summary идёт первым в talk.general(), учитывается в счётчиках, принимает ответы и меняет статус', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 0,
    discussions: [summary(1, 'суть MR'), question(2, 'зачем?'), human(3, null, null, null, 'общий вопрос')],
  });
  assert.deepEqual(
    talk.general().map(t => t.id),
    [1, 2, 3],
  );
  assert.deepEqual(talk.counts(), {total: 3, waiting: 2});

  const [sum] = talk.general();
  assert.deepEqual([sum.author, sum.origin, sum.canReply, sum.resolved], ['agent', 'annotation_summary', true, false]);

  assert.deepEqual(talk.setStatus(sum.key, 'resolved'), {id: 1, status: 'resolved', was: 'open'});
  assert.equal(talk.thread(sum.key)?.resolved, true);
  assert.equal(talk.thread(sum.key)?.canReply, false);
  assert.deepEqual(talk.setStatus(sum.key, 'open'), {id: 1, status: 'open', was: 'resolved'});
  assert.equal(talk.thread(sum.key)?.resolved, false);
});

test('фидбек без выделения встаёт в «Общие» и несёт kind на сервер', () => {
  const talk = createTalk({files: FILES});
  const sent = talk.send({path: null, text: 'не работает кнопка', kind: 'feedback'});
  assert.equal(sent.payload.kind, 'feedback');
  assert.equal(sent.payload.path, null);
  assert.equal(sent.payload.thread, null);
  assert.equal(sent.payload.action, undefined);
  const [t] = talk.general();
  assert.equal(t.kind, 'feedback');
  assert.equal(t.path, null);
  assert.equal(t.start, null);
});

const externalThread = (extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id: 'gh:PRRT_1',
  author: 'human',
  origin: 'external',
  text: 'вопрос из PR',
  replies: [],
  status: 'open',
  anchor: {path: 'a.py', side: 'new', start: 2, end: 2, lost: false},
  external: {
    id: 'gh:PRRT_1',
    source: 'github',
    url: 'https://github.com/o/r/pull/1#c1',
    outdated: false,
    resolved_externally: false,
    messages: [{id: 'c1', author: 'dev', body: 'вопрос из PR'}],
  },
  ...extra,
});

test('внешний тред PR/MR виден на файле и допускает локальное обсуждение без сообщений', () => {
  const talk = createTalk({files: FILES, discussions: [externalThread()]});
  const [t] = talk.fileThreads(0);
  assert.equal(t.origin, 'external');
  assert.equal(t.external?.source, 'github');
  assert.equal(t.external?.messages[0].body, 'вопрос из PR');
  assert.equal(t.id, 'gh:PRRT_1');
  assert.equal(t.canReply, true);
  assert.equal(t.items.length, 0);
  assert.deepEqual(talk.counts(), {total: 1, waiting: 0});
});

test('первое локальное сообщение в импортированном треде несёт external_id, а ответ — обычный thread', () => {
  const talk = createTalk({files: FILES, discussions: [externalThread()]});
  const [t] = talk.fileThreads(0);
  const first = talk.send({...talk.select(t), text: 'разберём?', external_id: t.external?.id});
  assert.equal(first.payload.external_id, 'gh:PRRT_1');
  assert.equal(first.payload.thread, null);
  talk.sent(first.key, {id: 5, delivered: true});

  const second = talk.send({...talk.select(t), text: 'ещё', thread: 5});
  assert.equal(second.payload.thread, 5);
  assert.equal(second.payload.external_id, undefined);
  assert.deepEqual(
    talk.thread(t.key)?.items.map(item => (item.type === 'sent' ? item.text : item.type)),
    ['разберём?', 'wait', 'ещё'],
  );
});

test('внешний тред приносит локальную переписку и независимый статус по внешнему id', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [
      externalThread({
        local_id: 5,
        text: 'обсудим',
        replies: [{id: 6, author: 'agent', text: 'обсудили', reply_to: 5}],
      }),
    ],
  });
  const [t] = talk.fileThreads(0);
  assert.equal(t.localId, 5);
  assert.equal(t.canReply, true);
  assert.deepEqual(
    t.items.map(item => (item.type === 'sent' ? item.text : item.type === 'agent' ? item.text : item.type)),
    ['обсудим', 'обсудили'],
  );
  assert.deepEqual(talk.setStatus(t.key, 'resolved'), {id: 'gh:PRRT_1', status: 'resolved', was: 'open'});
  assert.equal(talk.thread(t.key)?.resolved, true);
});

test('обновление внешнего треда приносит новые сообщения и сохраняет локальные без дублей', () => {
  const talk = createTalk({files: FILES, discussions: [externalThread()]});
  talk.place({
    files: FILES,
    discussions: [
      externalThread({
        local_id: 5,
        text: 'обсудим',
        replies: [{id: 6, author: 'agent', text: 'обсудили', reply_to: 5}],
        external: {
          id: 'gh:PRRT_1',
          source: 'github',
          url: 'https://github.com/o/r/pull/1#c1',
          outdated: false,
          resolved_externally: true,
          messages: [
            {id: 'c1', author: 'dev', body: 'вопрос из PR'},
            {id: 'c2', author: 'author', body: 'ответ автора'},
          ],
        },
      }),
    ],
  });
  const [t] = talk.fileThreads(0);
  assert.equal(t.external?.resolved_externally, true);
  assert.equal(t.external?.messages.length, 2);
  assert.equal(t.items.length, 2);
  assert.equal(talk.counts().total, 1);
});

test('фидбек сразу в issue несёт action create_issue, а черновик — write_draft', () => {
  const talk = createTalk({files: FILES});
  const issue = talk.send({path: null, text: 'кнопка не работает', kind: 'feedback', action: 'create_issue'});
  assert.equal(issue.payload.kind, 'feedback');
  assert.equal(issue.payload.action, 'create_issue');

  const draft = talk.send({path: null, text: 'ещё одно замечание', kind: 'feedback', action: 'write_draft'});
  assert.equal(draft.payload.kind, 'feedback');
  assert.equal(draft.payload.action, 'write_draft');
});

test('правила треда: решение, публикация в PR/MR и issue выведены из одного места', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 2,
    discussions: [
      agent(1, 'a.py', 3, 'строка'),
      human(2, null, null, null, 'общий фидбек', {
        kind: 'feedback',
        replies: [{id: 3, author: 'agent', text: 'черновик', reply_to: 2}],
      }),
      agent(4, 'gone.py', 1, 'вне диффа'),
    ],
  });
  const [line] = talk.fileThreads(0);
  const [feedback] = talk.general();
  const [out] = talk.outOfDiff();
  assert.deepEqual(
    [line.canResolve, line.canToReview, line.canToIssue, line.awaitingAgent],
    [true, true, false, false],
  );
  assert.deepEqual(
    [feedback.canResolve, feedback.canToReview, feedback.canToIssue, feedback.awaitingAgent],
    [true, false, true, false],
  );
  assert.deepEqual([out.canResolve, out.canToReview, out.canToIssue], [true, false, false]);

  // Пока ход у агента, решать нечего: отправленное сообщение и ответ агента ждут своей очереди
  const asked = talk.send({...talk.select(line), text: 'почему?', thread: line.id as number});
  assert.deepEqual([talk.thread(line.key)?.awaitingAgent, talk.thread(line.key)?.canResolve], [true, false]);
  talk.fail(asked.key, 'нет сервера');
  assert.deepEqual([talk.thread(line.key)?.awaitingAgent, talk.thread(line.key)?.canResolve], [false, true]);

  // Решённый тред не решают снова и не продолжают
  talk.setStatus(line.key, 'resolved');
  assert.deepEqual(
    [talk.thread(line.key)?.canResolve, talk.thread(line.key)?.canToReview, talk.thread(line.key)?.canReply],
    [false, false, false],
  );
});

test('replySelection: корень локального, агентского и внешнего треда', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [agent(1, 'a.py', 4, 'слово агента', {code: 'x'})],
  });
  const [line] = talk.fileThreads(0);
  const toAgent = talk.replySelection(line.key);
  assert.ok(toAgent);
  assert.deepEqual(
    [toAgent.path, toAgent.start, toAgent.start_col, toAgent.end_col, toAgent.fragment, toAgent.code],
    ['a.py', 4, undefined, undefined, undefined, undefined],
  );
  assert.deepEqual([toAgent.thread, toAgent.external_id, toAgent.context], [1, undefined, 'слово агента']);

  // Ответ в человеческий тред — обычный thread с номером корня и без контекста агента
  const root = talk.send({path: 'a.py', side: 'new', start: 2, end: 2, code: 'c', text: 'вопрос'});
  talk.sent(root.key, {id: 2, delivered: true});
  const toHuman = talk.replySelection(root.rootKey);
  assert.ok(toHuman);
  assert.deepEqual(
    [toHuman.thread, toHuman.external_id, toHuman.context, toHuman.code],
    [2, undefined, undefined, 'c'],
  );

  // Внешний тред без локальной переписки отвечает через external_id, с ней — в её корень
  const external = createTalk({files: FILES, discussions: [externalThread()]});
  const [fresh] = external.fileThreads(0);
  assert.deepEqual(
    [external.replySelection(fresh.key)?.thread, external.replySelection(fresh.key)?.external_id],
    [undefined, 'gh:PRRT_1'],
  );
  const withLocal = createTalk({files: FILES, discussions: [externalThread({local_id: 5})]});
  const [local] = withLocal.fileThreads(0);
  assert.deepEqual(
    [withLocal.replySelection(local.key)?.thread, withLocal.replySelection(local.key)?.external_id],
    [5, undefined],
  );

  assert.equal(talk.replySelection(999), null);
});

test('повторный разбор: sending → late → ok, ожидание по reanalyzing, завершение, восстановление и fail', () => {
  const talk = createTalk({
    files: FILES,
    analyzed: 'a1',
    delivered: 0,
    discussions: [summary(1, 'старое summary')],
  });
  const failed = talk.send({path: 'a.py', side: 'new', start: 2, end: 2, code: 'x', text: 'не дойдёт'});
  talk.fail(failed.key, 'сервер недоступен');

  assert.deepEqual(talk.reanalyzeStart('a1'), {state: 'sending', analyzed: 'a1'});
  assert.equal(talk.hasLate(), false);
  // Сервер принял просьбу, но агент её ещё не получил: страница чистит свои черновики, а реask ждёт доставки
  assert.deepEqual(talk.reanalyzeSent({id: 10, delivered: false}), {state: 'late', analyzed: 'a1', id: 10});
  assert.equal(talk.reask()?.state, 'late');
  assert.equal(talk.hasLate(), true);
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.text),
    [],
  );

  // deliver двигает late → ok и снимает ожидание
  assert.deepEqual(talk.deliver(10), {threads: [], reask: true});
  assert.deepEqual(talk.reask(), {state: 'ok', analyzed: 'a1', id: 10});
  assert.equal(talk.hasLate(), false);

  // Смена снимка и промежуточная аннотация без групп не гасят ожидание, пока сервер сообщает reanalyzing
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 11, delivered: true});
  talk.place({files: FILES, analyzed: 'a2', delivered: 11, reanalyzing: true, discussions: []});
  assert.equal(talk.reask()?.state, 'ok');
  talk.place({
    files: FILES,
    analyzed: 'a2',
    delivered: 11,
    reanalyzing: true,
    discussions: [summary(13, 'свежее summary')],
  });
  assert.equal(talk.reask()?.state, 'ok');
  assert.equal(talk.takeReaskDone(), false);

  // Завершение — когда сервер снял признак повторного разбора
  talk.place({
    files: FILES,
    analyzed: 'a2',
    delivered: 11,
    reanalyzing: false,
    discussions: [summary(13, 'свежее summary')],
  });
  assert.equal(talk.reask(), null);
  assert.equal(talk.takeReaskDone(), true);

  // Перезагрузка страницы восстанавливает ожидание из серверного признака
  const reloaded = createTalk({
    files: FILES,
    analyzed: 'a1',
    reanalyzing: true,
    discussions: [summary(13, 'свежее summary')],
  });
  assert.equal(reloaded.reask()?.state, 'ok');
  reloaded.place({files: FILES, analyzed: 'a1', reanalyzing: false, discussions: [summary(13, 'свежее summary')]});
  assert.equal(reloaded.reask(), null);
  assert.equal(reloaded.takeReaskDone(), true);

  talk.reanalyzeStart('a2');
  talk.reanalyzeSent({id: 14, delivered: false});
  assert.deepEqual(talk.reanalyzeFail('нет сервера'), {state: 'fail', analyzed: 'a2', id: 14, err: 'нет сервера'});
  assert.equal(talk.reask()?.err, 'нет сервера');
});

test('устаревшие данные до просьбы повторного разбора не завершают ожидание', () => {
  const talk = createTalk({
    files: FILES,
    analyzed: 'a1',
    delivered: 2,
    discussions: [summary(1, 'старое summary'), agent(2, 'a.py', 1, 'старое замечание')],
  });
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 10, delivered: true});

  // Ответ long-poll, собранный до просьбы: delivered и номера записей старые, reanalyzing снят
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 2,
    reanalyzing: false,
    discussions: [summary(1, 'старое summary'), agent(2, 'a.py', 1, 'старое замечание')],
  });
  assert.equal(talk.reask()?.state, 'ok');
  assert.equal(talk.takeReaskDone(), false);

  // Свежий ответ сервера подтверждает разбор и держит ожидание
  talk.place({files: FILES, analyzed: 'a1', delivered: 2, reanalyzing: true, discussions: []});
  assert.equal(talk.reask()?.state, 'ok');
  assert.equal(talk.takeReaskDone(), false);

  // Завершение приходит со снятием признака и новыми записями аннотации
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 2,
    reanalyzing: false,
    discussions: [summary(11, 'новое summary'), group(12, 0, 'описание')],
  });
  assert.equal(talk.reask(), null);
  assert.equal(talk.takeReaskDone(), true);
});

test('события сервера завершают повторный разбор до ответа POST /message', () => {
  const talk = createTalk({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    discussions: [summary(1, 'старое summary')],
  });
  talk.reanalyzeStart('a1');
  talk.place({files: FILES, analyzed: 'a1', delivered: 4, reanalyzing: true, discussions: []});
  assert.equal(talk.reask()?.state, 'sending');
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: false,
    discussions: [summary(11, 'новое summary')],
  });
  assert.equal(talk.reask(), null);
  assert.equal(talk.takeReaskDone(), true);

  // Поздний ответ POST уже не возвращает ожидание и не даёт повторный тост
  assert.equal(talk.reanalyzeSent({id: 10, delivered: true}), null);
  assert.equal(talk.reask(), null);
  assert.equal(talk.takeReaskDone(), false);
});

test('ответ POST /message завершает разбор, если события успели прийти до него', () => {
  // Свежие данные показали снятие признака и delivered >= id просьбы
  const byDelivered = createTalk({files: FILES, analyzed: 'a1', delivered: 4, discussions: []});
  byDelivered.reanalyzeStart('a1');
  byDelivered.place({files: FILES, analyzed: 'a1', delivered: 10, reanalyzing: false, discussions: []});
  assert.equal(byDelivered.reask()?.state, 'sending');
  assert.equal(byDelivered.takeReaskDone(), false);
  assert.equal(byDelivered.reanalyzeSent({id: 10, delivered: true}), null);
  assert.equal(byDelivered.reask(), null);
  assert.equal(byDelivered.takeReaskDone(), true);

  // Свежие данные показали запись журнала с номером больше id просьбы
  const byId = createTalk({files: FILES, analyzed: 'a1', delivered: 0, discussions: []});
  byId.reanalyzeStart('a1');
  byId.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 0,
    reanalyzing: false,
    discussions: [summary(11, 'новое summary')],
  });
  assert.equal(byId.reask()?.state, 'sending');
  assert.equal(byId.reanalyzeSent({id: 10, delivered: false}), null);
  assert.equal(byId.reask(), null);
  assert.equal(byId.takeReaskDone(), true);

  // Устаревшие данные до просьбы не завершают разбор ни до, ни после ответа POST
  const stale = createTalk({
    files: FILES,
    analyzed: 'a1',
    delivered: 2,
    discussions: [summary(1, 'старое summary')],
  });
  stale.reanalyzeStart('a1');
  stale.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 2,
    reanalyzing: false,
    discussions: [summary(1, 'старое summary')],
  });
  assert.equal(stale.reask()?.state, 'sending');
  assert.equal(stale.reanalyzeSent({id: 10, delivered: true})?.state, 'ok');
  assert.equal(stale.takeReaskDone(), false);
});

test('reanalyzing true восстанавливает ожидание из fail и подавляет непрочитанное в том же place', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', delivered: 4, discussions: []});
  watchTalk(talk);
  talk.reanalyzeStart('a1');
  talk.reanalyzeFail('обрыв связи');
  assert.equal(talk.reask()?.state, 'fail');

  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: true,
    discussions: [summary(5, 'промежуточное summary'), agent(6, 'a.py', 1, 'замечание')],
  });
  assert.equal(talk.reask()?.state, 'ok');
  assert.deepEqual(talk.unread(), []);
  assert.equal(talk.takeReaskDone(), false);

  // Без локальной просьбы reanalyzing true тоже поднимает ожидание и скрывает первую пачку из непрочитанного
  const idle = createTalk({files: FILES, analyzed: 'a1', delivered: 4, discussions: []});
  watchTalk(idle);
  idle.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: true,
    discussions: [summary(5, 'промежуточное summary')],
  });
  assert.equal(idle.reask()?.state, 'ok');
  assert.deepEqual(idle.unread(), []);
});

test('после перезагрузки во время повторного разбора первая пачка аннотации приходит прочитанной', () => {
  const talk = createTalk({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: true,
    discussions: [summary(4, 'прежнее summary')],
  });
  const entry = watchTalk(talk);

  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: true,
    discussions: [summary(5, 'новое summary')],
  });
  assert.deepEqual(talk.unread(), []);
  assert.equal(talk.takeReaskDone(), false);

  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: false,
    discussions: [summary(5, 'новое summary'), group(6, 0, 'описание группы'), agent(7, 'a.py', 1, 'замечание')],
  });
  assert.equal(talk.takeReaskDone(), true);
  assert.deepEqual(talk.unread(), []);

  // Следующая пачка после завершения уже непрочитана
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    reanalyzing: false,
    discussions: [
      summary(5, 'новое summary'),
      group(6, 0, 'описание группы'),
      agent(7, 'a.py', 1, 'замечание'),
      agent(8, 'a.py', 2, 'дополнение'),
    ],
  });
  entry.unread = [8];
  assert.deepEqual(
    talk.unread().map(m => m.id),
    [8],
  );
});

test('мягко удалённые тред и ответы остаются в модели, но не ждут ответа', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 3,
    discussions: [
      agent(1, 'a.py', 2, 'удалённый комментарий', {
        deleted: true,
        replies: [
          {id: 2, author: 'human', text: 'ответ человека'},
          {id: 3, author: 'agent', text: 'удалённый ответ', reply_to: 2, deleted: true},
        ],
      }),
    ],
  });

  const t = talk.thread(talk.fileThreads(0)[0].key);
  assert.ok(t);
  assert.equal(t.deleted, true);
  assert.deepEqual(t.items, [
    {type: 'agent', id: 1, text: 'удалённый комментарий', deleted: true},
    {type: 'sent', state: 'ok', id: 2, text: 'ответ человека', err: undefined},
    {type: 'agent', id: 3, text: 'удалённый ответ', deleted: true},
  ]);
  assert.deepEqual([t.replies, t.waiting, t.canReply], [2, false, true]);
  assert.deepEqual(talk.counts(), {total: 1, waiting: 0});

  const snap = talk.snapshot();
  assert.equal(snap[0].deleted, true);
  assert.equal(snap[0].replies?.[1].deleted, true);
});

test('прежнее описание группы стоит рядом с новым, а без группы уходит в «Общие»', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [
      group(1, 0, 'старое описание', {deleted: true}),
      group(2, 0, 'новое описание'),
      group(3, 0, 'описание исчезнувшей группы', {deleted: true, group: undefined}),
    ],
  });

  assert.deepEqual(
    talk.groupAll(0).map(t => [t.text, t.deleted]),
    [
      ['старое описание', true],
      ['новое описание', false],
    ],
  );
  assert.deepEqual(
    talk.general().map(t => t.text),
    ['описание исчезнувшей группы'],
  );
});

test('единый порядок threadOrder в general, outOfDiff, groupAll и панели', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 20,
    discussions: [
      // Сервер группирует по origin: summary → agent_question → human_question; на странице порядок задаёт #N корня
      summary(10, 'обновлённое summary'),
      question(5, 'вопрос агента'),
      human(3, null, null, null, 'общий вопрос человека'),
      externalThread({
        id: 'gh:PRRT_gen',
        anchor: {path: null, side: null, start: null, end: null},
        external: {
          id: 'gh:PRRT_gen',
          source: 'github',
          outdated: false,
          resolved_externally: false,
          messages: [{id: 'c1', author: 'dev', body: 'в общих'}],
        },
      }),
      // Вне диффа: аннотация #8 на строке 2 пришла раньше человека #4 на строке 10 — порядок задаёт #N корня
      agent(8, 'gone.py', 2, 'аннотация вне диффа'),
      human(4, 'gone.py', 10, 10, 'вопрос вне диффа'),
      externalThread({
        id: 'gh:PRRT_out',
        anchor: {path: 'gone.py', side: 'new', start: 20, end: 20},
        external: {
          id: 'gh:PRRT_out',
          source: 'github',
          outdated: false,
          resolved_externally: false,
          messages: [{id: 'c2', author: 'dev', body: 'вне диффа'}],
        },
      }),
      // Группа 0: более новый тред пришёл раньше в списке сервера
      group(9, 0, 'новое описание'),
      group(2, 0, 'старое описание', {deleted: true}),
    ],
  });
  const pendingGeneral = talk.send({path: null, text: 'черновик в общих'});

  assert.deepEqual(
    talk.general().map(t => t.external?.id ?? t.id ?? 'draft'),
    ['gh:PRRT_gen', 3, 5, 10, 'draft'],
  );
  assert.equal(talk.general().at(-1)?.key, pendingGeneral.rootKey);
  assert.deepEqual(
    talk.outOfDiff().map(t => t.external?.id ?? t.id),
    ['gh:PRRT_out', 4, 8],
  );
  assert.deepEqual(
    talk.groupAll(0).map(t => t.id),
    [2, 9],
  );

  const sections = talk.listing([0]);
  const gen = sections.find(s => s.kind === 'general');
  const grp = sections.find(s => s.kind === 'group');
  const out = sections.find(s => s.kind === 'out');
  assert.deepEqual(
    gen?.threads.map(t => t.external?.id ?? t.id ?? 'draft'),
    ['gh:PRRT_gen', 3, 5, 10, 'draft'],
  );
  assert.deepEqual(
    grp?.threads.map(t => t.id),
    [2, 9],
  );
  assert.deepEqual(
    out?.threads.map(t => t.external?.id ?? t.id),
    ['gh:PRRT_out', 4, 8],
  );
});

test('[RULE-1.1] первая пачка аннотации после «Заново» приходит прочитанной', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', delivered: 0, discussions: []});
  watchTalk(talk);
  // Given: просьба о повторном разборе отправлена с этой страницы разбора и принята
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 4, delivered: true});

  // When: на страницу приходит первая пачка аннотации
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    discussions: [
      summary(5, 'свежее summary'),
      group(6, 0, 'свежее описание'),
      agent(7, 'a.py', 2, 'свежий комментарий'),
    ],
  });

  // Then: записи пачки прочитаны — тостов нет, счётчик не растёт, в панели не отмечены
  assert.equal(talk.takeReaskDone(), true);
  assert.deepEqual(talk.unread(), []);
});

test('[RULE-3.1] записи следующей пачки аннотации непрочитаны, первая остаётся прочитанной', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  const entry = watchTalk(talk);
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 4, delivered: true});

  // Given: первая пачка аннотации пришла
  talk.place({files: FILES, analyzed: 'a1', delivered: 4, discussions: [summary(5, 'первое summary')]});
  assert.equal(talk.takeReaskDone(), true);

  // When: приходит следующая пачка записей аннотации
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    discussions: [summary(5, 'первое summary'), agent(6, 'a.py', 2, 'дополнение')],
  });

  // Then: первая пачка осталась прочитанной, а записи следующей дали тосты и непрочитанность
  entry.unread = [6];
  assert.deepEqual(
    talk.unread().map(m => m.id),
    [6],
  );
});

test('[RULE-6.1] вопрос и ответ агента в первой пачке дают тосты, записи аннотации прочитаны', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  const entry = watchTalk(talk);
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 4, delivered: true});

  // When: вместе с первой пачкой аннотации приходят вопрос агента и ответ в треде группы
  talk.place({
    files: FILES,
    analyzed: 'a1',
    delivered: 4,
    discussions: [
      summary(5, 'свежее summary'),
      question(6, 'это намеренно?'),
      group(7, 0, 'свежее описание', {
        replies: [{id: 8, author: 'agent', text: 'ответ в треде', reply_to: 1}],
      }),
    ],
  });

  // Then: записи первой пачки прочитаны, а на вопрос и ответ есть тосты и непрочитанность
  entry.unread = [6, 8];
  assert.equal(talk.takeReaskDone(), true);
  assert.deepEqual(
    talk.unread().map(m => m.id),
    [6, 8],
  );
});

test('[MUT-WHEN-1.1] без первой пачки новых записей аннотации не появляется', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: [summary(1, 'прежнее summary')]});
  watchTalk(talk);
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 4, delivered: true});

  // When: первая пачка аннотации не приходит — приходит только очистка журнала
  talk.place({files: FILES, analyzed: 'a1', delivered: 4, reanalyzing: true, discussions: []});

  // Then: новых записей нет, непрочитанное и счётчик не изменились
  assert.deepEqual(talk.unread(), []);
  assert.equal(talk.takeReaskDone(), false);
});

test('[MUT-WHEN-3.1] без следующей пачки новых тостов и непрочитанных записей нет', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  watchTalk(talk);
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 4, delivered: true});
  talk.place({files: FILES, analyzed: 'a1', delivered: 4, discussions: [summary(5, 'первое summary')]});
  const before = talk.unread().map(m => m.id);

  // When: следующая пачка не приходит — приходят те же данные
  talk.place({files: FILES, analyzed: 'a1', delivered: 4, discussions: [summary(5, 'первое summary')]});

  // Then: новых тостов и непрочитанных записей нет
  assert.deepEqual(
    talk.unread().map(m => m.id),
    before,
  );
  talk.takeReaskDone();
});

test('[MUT-WHEN-4.1] без пачки аннотации тостов после перезагрузки нет', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: [summary(1, 'старое summary')]});
  watchTalk(talk);

  // Given: страница открыта после перезагрузки посреди разбора и просьбу не помнит
  // When: пачка аннотации не приходит — приходят те же данные
  talk.place({files: FILES, analyzed: 'a1', discussions: [summary(1, 'старое summary')]});

  // Then: новых тостов и непрочитанных записей нет
  assert.deepEqual(talk.unread(), []);
});

test('[MUT-WHEN-5.1] без дополнения аннотации тостов в живом разборе нет', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: [summary(1, 'summary')]});
  watchTalk(talk);

  // Given: идёт живой разбор, в рабочем дереве появились правки
  // When: аннотация не дополняется записями для новых строк
  talk.place({files: FILES, analyzed: 'a1', discussions: [summary(1, 'summary')]});

  // Then: новых тостов и непрочитанных записей нет
  assert.deepEqual(talk.unread(), []);
});

test('[MUT-WHEN-6.1] без вопроса агента в первой пачке тоста на него нет', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  watchTalk(talk);
  talk.reanalyzeStart('a1');
  talk.reanalyzeSent({id: 4, delivered: true});

  // When: вместе с первой пачкой аннотации вопрос агента не приходит
  talk.place({files: FILES, analyzed: 'a1', delivered: 4, discussions: [summary(5, 'свежее summary')]});

  // Then: тоста на вопрос агента нет
  assert.equal(
    talk.unread().some(m => m.id === 6),
    false,
  );
  talk.takeReaskDone();
});

test('удалённый корень с живым ответом остаётся видимым и снимается с непрочитанных', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  talk.place({
    files: FILES,
    analyzed: 'a1',
    discussions: [agent(1, 'a.py', 2, 'комментарий', {replies: [{id: 2, author: 'human', text: 'ответ'}]})],
  });
  assert.equal(
    talk.unread().some(m => m.id === 1),
    true,
  );

  talk.place({
    files: FILES,
    analyzed: 'a1',
    discussions: [
      agent(1, 'a.py', 2, 'комментарий', {deleted: true, replies: [{id: 2, author: 'human', text: 'ответ'}]}),
      agent(3, 'a.py', 3, 'ещё', {deleted: true, replies: [{id: 4, author: 'human', text: 'ответ 2'}]}),
    ],
  });

  const threads = talk.fileThreads(0);
  assert.equal(threads.length, 2);
  assert.equal(threads[0].deleted, true);
  assert.equal(threads[0].items.length, 2);
  assert.equal(
    talk.unread().some(m => m.id === 1 || m.id === 3),
    false,
  );
});

test('удалённый ответ агента внутри треда остаётся видимым и снимается с непрочитанных', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  talk.place({
    files: FILES,
    analyzed: 'a1',
    discussions: [
      human(1, 'a.py', 2, 2, 'вопрос', {
        replies: [{id: 2, author: 'agent', reply_to: 1, text: 'ответ агента'}],
      }),
    ],
  });
  assert.equal(
    talk.unread().some(m => m.id === 2),
    true,
  );

  talk.place({
    files: FILES,
    analyzed: 'a1',
    discussions: [
      human(1, 'a.py', 2, 2, 'вопрос', {
        replies: [{id: 2, author: 'agent', reply_to: 1, text: 'ответ агента', deleted: true}],
      }),
    ],
  });

  const [thread] = talk.fileThreads(0);
  const reply = thread.items.find(item => item.type === 'agent' && item.id === 2);
  assert.ok(reply && reply.type === 'agent' && reply.deleted === true);
  assert.equal(
    talk.unread().some(m => m.id === 2),
    false,
  );
});

test('скрытый сервером тред без живых ответов пропадает из панели, счётчиков и снимка', () => {
  const talk = createTalk({files: FILES, analyzed: 'a1', discussions: []});
  talk.place({
    files: FILES,
    analyzed: 'a1',
    discussions: [agent(1, 'a.py', 2, 'комментарий')],
  });
  assert.equal(talk.listing([]).length, 1);

  talk.place({files: FILES, analyzed: 'a1', discussions: []});

  assert.deepEqual(talk.listing([]), []);
  assert.deepEqual(talk.counts(), {total: 0, waiting: 0});
  assert.deepEqual(talk.snapshot(), []);
});
