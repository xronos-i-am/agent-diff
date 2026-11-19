// Логика Переписки страницы: состояния сообщений, треды, ответы раньше номера,
// выход из диффа, переименование и гонка отправки со свежим снимком.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {threadRef} from '../frontend/src/format.ts';
import {createTalk, pathOf, selectionOf} from '../frontend/src/talk.ts';
import type {ServerDiscussion} from '../frontend/src/types.ts';

const FILES = [
  {old: 'old.py', new: 'a.py'},
  {old: 'del.py', new: null},
  {old: null, new: 'add.py'},
];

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

  assert.deepEqual(talk.deliver(1), [first.rootKey]);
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

  // Ещё не полученное сообщение человек правит и отменяет сам
  assert.equal(talk.pendingText(1), 'вопос');
  assert.equal(talk.edit(1, 'вопрос'), asked.rootKey);
  assert.equal(talk.pendingText(1), 'вопрос');
  assert.deepEqual(talk.thread(asked.rootKey)?.items, [
    {type: 'sent', state: 'late', id: 1, text: 'вопрос', err: undefined},
  ]);
  assert.equal(talk.thread(asked.rootKey)?.text, 'вопрос');

  // Полученное сообщение меняет уже агент: правка и отмена не проходят
  talk.deliver(1);
  assert.equal(talk.pendingText(1), null);
  assert.equal(talk.edit(1, 'поздно'), null);
  assert.equal(talk.cancel(1), null);
  const kept = talk.thread(asked.rootKey)?.items[0];
  assert.equal(kept?.type === 'sent' ? kept.text : null, 'вопрос');

  // Тред человека без сообщений после отмены исчезает целиком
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
    discussions: [agent('x', 'a.py', 3, 'сменилось')],
  });
  const [x] = talk.fileThreads(0);
  const reply = talk.send({...talk.select(x), text: 'а почему?', thread: x.id});
  talk.sent(reply.key, {id: 1, delivered: false});

  assert.equal(talk.edit(1, 'а почему так?'), x.key);
  assert.deepEqual(
    talk.thread(x.key)?.items.map(item => (item.type === 'sent' ? ['sent', item.text] : [item.type])),
    [['agent'], ['sent', 'а почему так?']],
  );

  assert.equal(talk.cancel(1), x.key);
  assert.deepEqual(
    talk.thread(x.key)?.items.map(item => item.type),
    ['agent'],
  );
  assert.equal(talk.thread(x.key)?.canReply, true);
  assert.deepEqual(talk.snapshot()[0].replies, []);
});

test('тред и ответ агента раньше номера сообщения', () => {
  const talk = createTalk({files: FILES});
  const root = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'x', text: 'первый'});

  // Long-poll events принёс ответ агента раньше, чем вернулся POST message с номером сообщения
  assert.equal(talk.reply({id: 1, text: 'ответ 1'}, 1), null);
  assert.equal(talk.cursor(), 1);

  assert.equal(talk.sent(root.key, {id: 1, delivered: true}), root.rootKey);
  assert.deepEqual(talk.thinking(), []);
  // Номер сообщения в тулбаре ведёт к его месту в треде
  assert.deepEqual(talk.messagePlace(1), {thread: root.rootKey, index: 0});
  assert.equal(talk.messagePlace(99), null);
  assert.equal(talk.thread(root.rootKey)?.canReply, true);
  assert.deepEqual(talk.thread(root.rootKey)?.items, [
    {type: 'sent', state: 'ok', id: 1, text: 'первый', err: undefined},
    {type: 'agent', text: 'ответ 1', slot: 'm1:0'},
  ]);

  // Продолжение в том же треде: ключ перерисовки — корень треда, кнопка ответа пропадает до нового ответа агента
  const follow = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'x', text: 'второй', thread: 1});
  assert.equal(follow.rootKey, root.rootKey);
  assert.equal(talk.thread(root.rootKey)?.canReply, false);
  assert.equal(talk.sent(follow.key, {id: 2, delivered: true}), root.rootKey);
  assert.deepEqual(talk.thinking(), [2]);

  assert.equal(talk.reply({id: 2, text: 'ответ 2'}, 2), root.rootKey);
  assert.equal(talk.cursor(), 2);
  assert.deepEqual(talk.thinking(), []);
  assert.equal(talk.thread(root.rootKey)?.canReply, true);
  assert.deepEqual(talk.thread(root.rootKey)?.items, [
    {type: 'sent', state: 'ok', id: 1, text: 'первый', err: undefined},
    {type: 'agent', text: 'ответ 1', slot: 'm1:0'},
    {type: 'sent', state: 'ok', id: 2, text: 'второй', err: undefined},
    {type: 'agent', text: 'ответ 2', slot: 'm2:0'},
  ]);
});

const human = (
  id: number,
  path: string | null,
  start: number | null,
  end: number | null,
  text: string,
  extra: Partial<ServerDiscussion> = {},
): ServerDiscussion => ({
  id: `h:${id}`,
  author: 'human',
  origin: 'human_question',
  text,
  replies: [],
  status: 'open',
  anchor: {path, side: 'new', start, end, lost: false},
  ...extra,
});
const agent = (
  id: string,
  path: string | null,
  start: number | null,
  text: string,
  extra: Partial<ServerDiscussion> = {},
): ServerDiscussion => ({
  id: `a:${id}`,
  author: 'agent',
  origin: 'annotation',
  text,
  replies: [],
  status: 'open',
  anchor: {path, side: 'new', start, end: start, lost: false},
  ...extra,
});

test('начальная загрузка, сообщения вне диффа и смена пути при переносе на новый снимок', () => {
  const talk = createTalk({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 1,
    discussions: [
      human(1, 'a.py', 4, 6, 'в диффе', {code: 'c', replies: [{author: 'agent', text: 'ответ'}]}),
      human(2, 'gone.py', 1, 1, 'ушёл', {code: 'g'}),
    ],
    replies: [{id: 1, text: 'ответ'}],
  });

  assert.equal(talk.cursor(), 1);
  const inFile = talk.fileThreads(0);
  const out = talk.outOfDiff();
  assert.equal(inFile.length, 1);
  assert.equal(inFile[0].id, 1);
  assert.equal(inFile[0].line, 6);
  assert.equal(inFile[0].code, 'c');
  assert.equal(inFile[0].items[0].type, 'sent');
  if (inFile[0].items[0].type === 'sent') assert.equal(inFile[0].items[0].state, 'ok');
  assert.deepEqual(inFile[0].items[1], {type: 'agent', text: 'ответ', slot: 'm1:0'});
  assert.equal(out.length, 1);
  assert.equal(out[0].id, 2);
  assert.equal(out[0].path, 'gone.py');
  if (out[0].items[0].type === 'sent') assert.equal(out[0].items[0].state, 'late');

  // Файл a.py откатили, а gone.py вернулся: треды меняются местами без потери ключей
  const key1 = inFile[0].key;
  const key2 = out[0].key;
  const deliveredKeys = talk.place({
    files: [{old: 'gone.py', new: 'gone.py'}],
    delivered: 2,
    discussions: [human(1, 'a.py', null, null, 'в диффе'), human(2, 'gone.py', 1, 1, 'ушёл')],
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
  // Ответ, уже полученный страницей, новые данные без него не стирают
  assert.deepEqual(
    talk.thread(key1)?.items.map(item => item.type),
    ['sent', 'agent'],
  );

  // Переименование и сдвиг строк на новом снимке обновляют путь и строки корня треда
  talk.place({
    files: [{old: 'gone.py', new: 'renamed.py'}],
    delivered: 2,
    discussions: [human(2, 'renamed.py', 10, 12, 'ушёл')],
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

  // Пока POST message ждёт доставки (до 10 с), сервер записал сообщение в feedback.jsonl и прислал новый снимок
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

  // Когда POST message возвращается, то же сообщение переходит в ok без дубля
  assert.equal(talk.sent(sent1.key, {id: 2, delivered: true}), sent1.rootKey);
  assert.equal(talk.fileThreads(0).length, 2);
  assert.equal(talk.thread(sent1.rootKey)?.id, 2);
  const firstItem = talk.thread(sent1.rootKey)?.items[0];
  if (firstItem?.type === 'sent') assert.equal(firstItem.state, 'ok');
});

test('комментарий агента и ответ человека в одном треде; повторный анализ убирает ушедший комментарий', () => {
  const talk = createTalk({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 1,
    discussions: [
      agent('x', 'a.py', 3, 'сменилось значение', {
        replies: [
          {author: 'human', text: 'почему?', message: 1},
          {author: 'agent', text: 'по задаче'},
        ],
      }),
      agent('y', 'a.py', null, 'про файл'),
    ],
    replies: [{id: 1, text: 'по задаче'}],
  });
  const [x, y] = talk.fileThreads(0);
  assert.deepEqual(x.items, [
    {type: 'agent', text: 'сменилось значение', slot: `a${x.key}`},
    {type: 'sent', state: 'ok', id: 1, text: 'почему?', err: undefined},
    {type: 'agent', text: 'по задаче', slot: 'm1:0'},
  ]);
  assert.deepEqual(
    [x.author, x.id, x.replies, x.last, x.waiting, x.canReply],
    ['agent', 'a:x', 2, 'agent', false, true],
  );
  assert.deepEqual([y.author, y.replies, y.canReply, y.waiting], ['agent', 0, true, false]);

  // Повторный анализ оставил только y
  talk.place({files: [{old: 'a.py', new: 'a.py'}], delivered: 1, discussions: [agent('y', 'a.py', null, 'про файл')]});
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.discussion),
    ['a:y'],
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
    delivered: 5,
    discussions: [
      human(1, 'gone.py', 1, 1, 'вне диффа'),
      human(2, null, null, null, 'общий'),
      agent('late', 'b.py', 9, 'поздно'),
      agent('head', 'b.py', null, 'шапка'),
      agent('lost', 'b.py', null, 'потеряна', {
        anchor: {path: 'b.py', side: 'new', start: null, end: null, lost: true},
      }),
      agent('early', 'b.py', 2, 'рано'),
      agent('c', 'c.py', 1, 'в c'),
      human(3, 'a.py', 7, 8, 'вопрос', {
        replies: [
          {author: 'agent', text: 'ответ'},
          {author: 'human', text: 'ещё', message: 4},
        ],
      }),
    ],
  });
  // Порядок чтения: c раньше a, b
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
    groups[3].threads.map(t => t.discussion),
    ['a:head', 'a:lost', 'a:early', 'a:late'],
  );
  assert.equal(groups[0].threads[0].text, 'общий');

  const asked = groups[2].threads[0];
  assert.deepEqual([asked.waiting, asked.replies, asked.last], [true, 2, 'human']);
  // ⏳ — в скольких последнее слово за человеком: общий вопрос, вопрос вне диффа и вопрос в a.py
  assert.deepEqual(talk.counts(), {total: 8, waiting: 3});

  const bad = talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x', text: 'упадёт'});
  talk.fail(bad.key, 'нет сервера');
  const failed = talk.thread(bad.rootKey);
  assert.deepEqual([failed?.failed, failed?.waiting], [true, false]);
  assert.deepEqual(talk.counts(), {total: 9, waiting: 3});
});

test('непрочитанное: ответ агента при открытой странице — слот, место в треде и отметка прочтения', () => {
  const talk = createTalk({files: FILES, discussions: [human(1, 'a.py', 4, 4, 'вопрос')]});
  // Всё, что пришло с начальной страницей, прочитано
  assert.deepEqual(talk.unread(), []);

  const [thread] = talk.fileThreads(0);
  assert.equal(talk.reply({id: 1, text: 'ответ'}, 1), thread.key);
  assert.deepEqual(talk.unread(), [{slot: 'm1:0', thread: thread.key, index: 1, text: 'ответ'}]);

  // Второй ответ — свой слот и своя позиция в треде
  talk.reply({id: 1, text: 'ещё'}, 2);
  assert.deepEqual(
    talk.unread().map(m => [m.slot, m.index, m.text]),
    [
      ['m1:0', 1, 'ответ'],
      ['m1:1', 2, 'ещё'],
    ],
  );

  // Прочитанное уходит из списка, повторная отметка не врёт
  assert.equal(talk.markRead('m1:0'), true);
  assert.equal(talk.markRead('m1:0'), false);
  assert.deepEqual(
    talk.unread().map(m => m.slot),
    ['m1:1'],
  );
});

test('непрочитанное: комментарий агента и описание группы из place не дублируются пересборкой', () => {
  const talk = createTalk({files: FILES});
  const data = () => ({files: FILES, discussions: [agent('x', 'a.py', 3, 'сменилось'), group('cli', 0, 'команда')]});
  talk.place(data());
  const [x] = talk.fileThreads(0);
  const g = talk.group(0);
  assert.ok(g);
  assert.deepEqual(
    talk.unread().map(m => [m.slot, m.thread, m.index, m.text]),
    [
      [`a${x.key}`, x.key, 0, 'сменилось'],
      [`a${g.key}`, g.key, 0, 'команда'],
    ],
  );

  // Те же данные ещё раз: новых сообщений агента нет
  talk.place(data());
  assert.equal(talk.unread().length, 2);

  // Ушедший при повторном анализе комментарий из счётчика пропадает
  talk.place({files: FILES, discussions: []});
  assert.deepEqual(talk.unread(), []);
});

test('непрочитанное: ответы из place не повторяют пришедшие событием', () => {
  const talk = createTalk({files: FILES, discussions: [human(1, 'a.py', 4, 4, 'вопрос')]});
  const placed = (replies: Array<{author: 'agent'; text: string}>) =>
    talk.place({files: FILES, discussions: [human(1, 'a.py', 4, 4, 'вопрос', {replies})]});

  placed([]);
  talk.reply({id: 1, text: 'ответ'}, 1);
  // Пересборка принесла тот же ответ и ещё один: непрочитанным становится только новый
  placed([
    {author: 'agent', text: 'ответ'},
    {author: 'agent', text: 'второй'},
  ]);
  assert.deepEqual(
    talk.unread().map(m => [m.slot, m.index, m.text]),
    [
      ['m1:0', 1, 'ответ'],
      ['m1:1', 2, 'второй'],
    ],
  );

  placed([
    {author: 'agent', text: 'ответ'},
    {author: 'agent', text: 'второй'},
  ]);
  assert.equal(talk.unread().length, 2);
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
    discussions: [agent('x', 'a.py', 1, 'слово', {status: 'resolved'}), human(1, 'a.py', 2, 2, 'q')],
  });
  const [a, h] = talk.fileThreads(0);
  assert.deepEqual([a.resolved, h.resolved], [true, false]);
  const changed = talk.place({
    files: FILES,
    discussions: [agent('x', 'a.py', 1, 'слово'), human(1, 'a.py', 2, 2, 'q', {status: 'resolved'})],
  });
  assert.deepEqual(changed.sort(), [a.key, h.key].sort());
  assert.deepEqual(
    talk.fileThreads(0).map(t => t.resolved),
    [false, true],
  );
  assert.deepEqual(
    talk.place({
      files: FILES,
      discussions: [agent('x', 'a.py', 1, 'слово'), human(1, 'a.py', 2, 2, 'q', {status: 'resolved'})],
    }),
    [],
  );
});

test('setStatus меняет статус по id; треду без id статус не ставится', () => {
  const talk = createTalk({files: FILES, discussions: [agent('x', 'a.py', 1, 'слово')]});
  const [a] = talk.fileThreads(0);
  assert.deepEqual(talk.setStatus(a.key, 'resolved'), {id: 'a:x', status: 'resolved', was: 'open'});
  assert.equal(talk.thread(a.key)?.resolved, true);
  assert.equal(talk.thread(a.key)?.canReply, false);
  assert.deepEqual(talk.setStatus(a.key, 'open'), {id: 'a:x', status: 'open', was: 'resolved'});
  const fresh = talk.send({path: 'a.py', side: 'new', start: 5, end: 5, code: 'c', text: 'q'});
  assert.equal(talk.setStatus(fresh.rootKey, 'resolved'), null);
  assert.equal(talk.setStatus(999, 'resolved'), null);
});

test('новое сообщение человека и ответ агента снова открывают решённый тред', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [
      agent('x', 'a.py', 1, 'слово', {status: 'resolved'}),
      human(1, 'a.py', 2, 2, 'q', {status: 'resolved'}),
    ],
  });
  const [a, h] = talk.fileThreads(0);
  talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'c', text: 'а почему?', thread: a.id});
  assert.equal(talk.thread(a.key)?.resolved, false);
  talk.reply({id: 1, text: 'вот'});
  assert.equal(talk.thread(h.key)?.resolved, false);
});

test('решённое не меняет счётчик и порядок списка: последнее слово человека остаётся в ожидании', () => {
  const waiting = human(1, 'a.py', 2, 2, 'q', {status: 'resolved'});
  const talk = createTalk({files: FILES, delivered: 1, discussions: [waiting, agent('x', 'a.py', 1, 'слово')]});
  assert.deepEqual(talk.counts(), {total: 2, waiting: 1});
  const order = talk.listing([0]).flatMap(g => g.threads.map(t => t.discussion));
  const open = createTalk({
    files: FILES,
    delivered: 1,
    discussions: [{...waiting, status: 'open'}, agent('x', 'a.py', 1, 'слово')],
  });
  assert.deepEqual(
    order,
    open.listing([0]).flatMap(g => g.threads.map(t => t.discussion)),
  );
});

test('selectionOf берёт только выделение: путь, сторону, диапазон и код', () => {
  assert.deepEqual(selectionOf({path: 'a.py', side: 'new', start: 1, end: 2, code: 'x'}), {
    path: 'a.py',
    side: 'new',
    start: 1,
    end: 2,
    code: 'x',
  });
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

test('тред, отправленный со страницы, до ответа сервера номера не имеет', () => {
  const talk = createTalk({files: FILES});
  const {key, rootKey} = talk.send({path: 'a.py', side: 'new', start: 1, end: 1, text: 'вопрос'});
  const t = talk.thread(rootKey);
  assert.ok(t);
  assert.equal(threadRef(t), '');
  talk.sent(key, {id: 5, delivered: false});
  assert.equal(threadRef(talk.thread(rootKey) ?? t), '#5');
});

test('ответ на комментарий агента без сообщений встаёт тредом под него', () => {
  const talk = createTalk({
    files: FILES,
    discussions: [agent('x', 'a.py', 3, 'сменилось'), agent('g', null, null, 'общее')],
  });
  const [x] = talk.fileThreads(0);
  assert.equal(x.canReply, true);
  assert.equal(talk.general()[0].canReply, true);

  const sent = talk.send({...talk.select(x), text: 'почему?', thread: x.id});
  assert.equal(sent.rootKey, x.key);
  assert.equal(sent.payload.thread, 'a:x');
  assert.equal(sent.payload.code, undefined);
  assert.equal(talk.thread(x.key)?.canReply, false);
  talk.sent(sent.key, {id: 1, delivered: true});
  talk.reply({id: 1, text: 'по задаче'}, 1);
  assert.deepEqual(
    talk.thread(x.key)?.items.map(i => i.type),
    ['agent', 'sent', 'agent'],
  );
  assert.equal(talk.thread(x.key)?.canReply, true);
});

const question = (n: number, text: string, extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id: `q:${n}`,
  author: 'agent',
  origin: 'agent_question',
  text,
  replies: [],
  status: 'open',
  anchor: {path: null, side: null, start: null, end: null, lost: false},
  ...extra,
});

test('вопрос агента: общий, ждёт ответа человека, ссылка на тред — его id', () => {
  const talk = createTalk({files: FILES, delivered: 0, discussions: [question(1, 'намеренно?')]});
  const [q] = talk.general();
  assert.deepEqual(
    [q.author, q.origin, q.discussion, q.id, q.canReply, q.waiting],
    ['agent', 'agent_question', 'q:1', 'q:1', true, true],
  );
  assert.deepEqual(talk.counts(), {total: 1, waiting: 1});
  // Ответ человека уходит сообщением с thread «q:1» и без корневого номера
  const {payload} = talk.send({path: null, text: 'да', thread: q.id});
  assert.equal(payload.thread, 'q:1');
  assert.equal(talk.general().length, 1);
});

test('вопрос агента: после ответа человека ждёт агента, после слова агента — снова человека, снятый не считается', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 1,
    discussions: [
      question(1, 'раз?', {
        replies: [{author: 'human', text: 'да', message: 1}],
      }),
    ],
  });
  assert.equal(talk.counts().waiting, 1);
  const answered = createTalk({
    files: FILES,
    delivered: 1,
    discussions: [
      question(1, 'раз?', {
        replies: [
          {author: 'human', text: 'да', message: 1},
          {author: 'agent', text: 'понял, а ещё?'},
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
    talk.fileThreads(0).map(t => [t.discussion, t.line, t.lost]),
    [
      ['q:1', 2, false],
      ['q:2', null, true],
    ],
  );
});

test('snapshot отдаёт треды, из которых createTalk восстанавливает ответы и статусы', () => {
  const initial = {
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 1,
    discussions: [
      agent('main-port', 'a.py', 5, 'порт сменился', {
        replies: [
          {author: 'human', text: 'почему?', message: 1},
          {author: 'agent', text: 'так надо'},
        ],
      }),
      human(2, 'a.py', 10, 12, 'вопрос', {code: 'var x = 1;'}),
    ],
    replies: [{id: 1, text: 'так надо'}],
  };
  const talk = createTalk(initial);

  // Ответ агента на второй вопрос
  talk.reply({id: 2, text: 'ответ на вопрос 2'});

  // Человек пишет продолжение в первом треде
  const follow = talk.send({
    path: 'a.py',
    side: 'new',
    start: 5,
    end: 5,
    code: '',
    text: 'ясно',
    thread: 'a:main-port',
  });
  talk.sent(follow.key, {id: 3, delivered: true});

  // Закрываем второй вопрос
  const t2 = talk.fileThreads(0).find(t => t.id === 2);
  assert.ok(t2);
  talk.setStatus(t2.key, 'resolved');

  // Снимок проходит через JSON, как в сохранённом файле
  const snap = JSON.parse(JSON.stringify(talk.snapshot()));
  assert.equal(snap.length, 2);

  // Снимок инициализирует новый экземпляр talk с тем же состоянием
  const restored = createTalk({files: initial.files, discussions: snap});
  const threads = restored.fileThreads(0);
  assert.equal(threads.length, 2);

  const rAgent = threads.find(t => t.discussion === 'a:main-port');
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

  const rHuman = threads.find(t => t.discussion === 'h:2');
  assert.ok(rHuman);
  assert.equal(rHuman.resolved, true);
  assert.deepEqual(
    rHuman.items.map(item => [item.type, item.type === 'wait' ? undefined : item.text]),
    [
      ['sent', 'вопрос'],
      ['agent', 'ответ на вопрос 2'],
    ],
  );
});

const group = (id: string, index: number, text: string, extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id: `g:${id}`,
  author: 'agent',
  origin: 'annotation_group',
  group: index,
  text,
  replies: [],
  status: 'open',
  anchor: {path: null, side: null, start: null, end: null, lost: false},
  ...extra,
});

test('описание группы — тред под заголовком, а не общий тред', () => {
  const talk = createTalk({files: FILES, discussions: [group('cli', 0, 'новая команда')]});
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
    discussions: [group('cli', 0, 'новая команда'), human(1, null, null, null, 'общий вопрос')],
  });
  const sections = talk.listing([0]);
  assert.deepEqual(
    sections.map(s => s.kind),
    ['general', 'group'],
  );
  assert.deepEqual(
    sections[1].threads.map(t => t.discussion),
    ['g:cli'],
  );
});

test('ответ человека на описание группы встаёт в тот же тред', () => {
  const talk = createTalk({files: FILES, discussions: [group('cli', 0, 'текст')]});
  const g = talk.group(0);
  assert.ok(g);
  const sent = talk.send({path: null, text: 'почему?', thread: g.id});
  assert.equal(sent.rootKey, g.key);
  assert.equal(sent.payload.thread, 'g:cli');
  talk.sent(sent.key, {id: 1, delivered: true});
  talk.reply({id: 1, text: 'так надо'}, 1);
  assert.deepEqual(
    talk.group(0)?.items.map(item => item.type),
    ['agent', 'sent', 'agent'],
  );
});

test('группа переезжает в place по id и номеру группы', () => {
  const talk = createTalk({files: FILES, discussions: [group('cli', 0, 'старое')]});
  talk.place({files: FILES, discussions: [group('cli', 1, 'новое')]});
  assert.equal(talk.group(0), null);
  assert.equal(talk.group(1)?.text, 'новое');
});

test('a:summary идёт первым в talk.general(), учитывается в счётчиках, принимает ответы и меняет статус', () => {
  const talk = createTalk({
    files: FILES,
    delivered: 0,
    discussions: [
      agent('summary', null, null, 'суть MR'),
      question(1, 'зачем?'),
      human(1, null, null, null, 'общий вопрос'),
    ],
  });
  assert.deepEqual(
    talk.general().map(t => t.discussion),
    ['a:summary', 'q:1', 'h:1'],
  );
  assert.deepEqual(
    talk.listing([0])[0].threads.map(t => t.discussion),
    ['a:summary', 'q:1', 'h:1'],
  );
  assert.deepEqual(talk.counts(), {total: 3, waiting: 2});

  const [sum] = talk.general();
  assert.deepEqual([sum.author, sum.origin, sum.canReply, sum.resolved], ['agent', 'annotation', true, false]);

  const sent = talk.send({...talk.select(sum), text: 'поясни', thread: sum.id});
  assert.equal(sent.rootKey, sum.key);
  assert.equal(sent.payload.thread, 'a:summary');
  assert.equal(talk.counts().waiting, 3);
  talk.sent(sent.key, {id: 2, delivered: true});
  talk.reply({id: 2, text: 'поясняю'}, 1);
  assert.equal(talk.counts().waiting, 2);
  assert.deepEqual(
    talk.thread(sum.key)?.items.map(i => i.type),
    ['agent', 'sent', 'agent'],
  );

  assert.deepEqual(talk.setStatus(sum.key, 'resolved'), {id: 'a:summary', status: 'resolved', was: 'open'});
  assert.equal(talk.thread(sum.key)?.resolved, true);
  assert.equal(talk.thread(sum.key)?.canReply, false);
  assert.deepEqual(talk.setStatus(sum.key, 'open'), {id: 'a:summary', status: 'open', was: 'resolved'});
  assert.equal(talk.thread(sum.key)?.resolved, false);
});

test('фидбек без выделения встаёт в «Общие» и несёт kind на сервер', () => {
  const talk = createTalk({files: FILES});
  const sent = talk.send({path: null, text: 'не работает кнопка', kind: 'feedback'});
  assert.equal(sent.payload.kind, 'feedback');
  assert.equal(sent.payload.path, null);
  assert.equal(sent.payload.thread, null);
  const [t] = talk.general();
  assert.equal(t.kind, 'feedback');
  assert.equal(t.path, null);
  assert.equal(t.start, null);
});

test('kind фидбека переживает place и snapshot, а ответ агента открывает тред', () => {
  const message: ServerDiscussion = {
    id: 'h:1',
    author: 'human',
    origin: 'human_question',
    kind: 'feedback',
    anchor: {path: null, side: null, start: null, end: null, lost: false},
    text: 'не работает кнопка',
    status: 'resolved',
    replies: [{author: 'agent', text: '### Что делали\nнажал кнопку'}],
  };
  const talk = createTalk({files: FILES, discussions: [message]});
  const [t] = talk.general();
  assert.equal(t.kind, 'feedback');
  assert.deepEqual(talk.snapshot()[0].kind, 'feedback');

  talk.reply({id: 1, text: 'второй черновик'}, 1);
  assert.equal(talk.general()[0].resolved, false);
  assert.equal(talk.general()[0].replies, 2);
});
