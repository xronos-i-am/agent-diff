// Логика Переписки страницы: состояния фрагментов, ветки, ответы раньше номера,
// выход из диффа, переименование и гонка отправки со свежим снимком.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const {createTalk, pathOf, selectionOf} = require('../.apm/skills/agent-diff/assets/talk.js');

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

test('переходы состояний: copied без сервера, sending → late → ok и sending → fail', () => {
  const talk = createTalk({files: FILES});

  const copied = talk.send({path: 'a.py', side: 'new', start: 3, end: 5, code: 'x', text: 'в буфер'}, {copied: true});
  assert.deepEqual(talk.thread(copied.key).items, [
    {type: 'sent', state: 'copied', id: undefined, text: 'в буфер', err: undefined},
  ]);

  const first = talk.send({path: 'a.py', side: 'new', start: 10, end: 12, code: 'y', text: 'вопрос'});
  assert.ok(first.client_id);
  assert.equal(talk.thread(first.key).line, 12);
  assert.deepEqual(talk.thread(first.key).items, [
    {type: 'sent', state: 'sending', id: undefined, text: 'вопрос', err: undefined},
  ]);
  assert.deepEqual(talk.thinking(), []);
  assert.equal(talk.hasLate(), false);

  assert.equal(talk.sent(first.key, {id: 1, delivered: false}), first.key);
  assert.equal(talk.hasLate(), true);
  assert.deepEqual(talk.thinking(), []);
  assert.deepEqual(talk.thread(first.key).items, [
    {type: 'sent', state: 'late', id: 1, text: 'вопрос', err: undefined},
  ]);

  assert.deepEqual(talk.deliver(1), [first.key]);
  assert.equal(talk.hasLate(), false);
  assert.deepEqual(talk.thinking(), [1]);
  assert.deepEqual(talk.thread(first.key).items, [
    {type: 'sent', state: 'ok', id: 1, text: 'вопрос', err: undefined},
    {type: 'wait'},
  ]);

  const bad = talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'z', text: 'упадёт'});
  assert.equal(talk.fail(bad.key, 'сервер недоступен'), bad.key);
  assert.deepEqual(talk.thread(bad.key).items, [
    {type: 'sent', state: 'fail', id: undefined, text: 'упадёт', err: 'сервер недоступен'},
  ]);
});

test('ветка и ответ агента раньше номера фрагмента', () => {
  const talk = createTalk({files: FILES});
  const root = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'x', text: 'первый'});

  // Long-poll events принёс ответ агента раньше, чем вернулся POST note с номером фрагмента
  assert.equal(talk.reply({id: 1, text: 'ответ 1'}, 1), null);
  assert.equal(talk.cursor(), 1);

  assert.equal(talk.sent(root.key, {id: 1, delivered: true}), root.key);
  assert.deepEqual(talk.thinking(), []);
  assert.equal(talk.thread(root.key).canReply, true);
  assert.deepEqual(talk.thread(root.key).items, [
    {type: 'sent', state: 'ok', id: 1, text: 'первый', err: undefined},
    {type: 'agent', text: 'ответ 1'},
  ]);

  // Продолжение в той же ветке: ключ перерисовки — корень ветки, кнопка ответа пропадает до нового ответа агента
  const follow = talk.send({path: 'a.py', side: 'new', start: 3, end: 3, code: 'x', text: 'второй', thread: 1});
  assert.equal(follow.rootKey, root.key);
  assert.equal(talk.thread(root.key).canReply, false);
  assert.equal(talk.sent(follow.key, {id: 2, delivered: true}), root.key);
  assert.deepEqual(talk.thinking(), [2]);

  assert.equal(talk.reply({id: 2, text: 'ответ 2'}, 2), root.key);
  assert.equal(talk.cursor(), 2);
  assert.deepEqual(talk.thinking(), []);
  assert.equal(talk.thread(root.key).canReply, true);
  assert.deepEqual(talk.thread(root.key).items, [
    {type: 'sent', state: 'ok', id: 1, text: 'первый', err: undefined},
    {type: 'agent', text: 'ответ 1'},
    {type: 'sent', state: 'ok', id: 2, text: 'второй', err: undefined},
    {type: 'agent', text: 'ответ 2'},
  ]);
});

test('начальная загрузка, фрагменты вне диффа и смена пути при переносе на новый снимок', () => {
  const talk = createTalk({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 1,
    notes: [
      {id: 1, path: 'a.py', side: 'new', start: 4, end: 6, code: 'c', text: 'в диффе'},
      {id: 2, path: 'gone.py', side: 'new', start: 1, end: 1, code: 'g', text: 'ушёл'},
      {id: 3, kind: 'reanalyze'},
    ],
    replies: [{id: 1, text: 'ответ'}],
  });

  assert.equal(talk.cursor(), 1);
  const inFile = talk.fileThreads(0);
  const out = talk.outOfDiff();
  assert.equal(inFile.length, 1);
  assert.equal(inFile[0].id, 1);
  assert.equal(inFile[0].line, 6);
  assert.equal(inFile[0].items[0].state, 'ok');
  assert.equal(out.length, 1);
  assert.equal(out[0].id, 2);
  assert.equal(out[0].path, 'gone.py');
  assert.equal(out[0].items[0].state, 'late');

  // Файл a.py откатили, а gone.py вернулся: ветки меняются местами без потери ключей
  const key1 = inFile[0].key;
  const key2 = out[0].key;
  const deliveredKeys = talk.place({
    files: [{old: 'gone.py', new: 'gone.py'}],
    delivered: 2,
    notes: [
      {id: 1, path: 'a.py', side: 'new', start: null, end: null, code: 'c', text: 'в диффе'},
      {id: 2, path: 'gone.py', side: 'new', start: 1, end: 1, code: 'g', text: 'ушёл'},
    ],
  });
  assert.deepEqual(deliveredKeys, [key2]);
  assert.deepEqual(talk.fileThreads(0).map(t => t.key), [key2]);
  assert.deepEqual(talk.outOfDiff().map(t => [t.key, t.start, t.line]), [[key1, null, null]]);
  assert.equal(talk.thread(key2).items[0].state, 'ok');

  // Переименование и сдвиг строк на новом снимке обновляют путь и строки корня ветки
  talk.place({
    files: [{old: 'gone.py', new: 'renamed.py'}],
    delivered: 2,
    notes: [
      {id: 2, path: 'renamed.py', side: 'new', start: 10, end: 12, code: 'g', text: 'ушёл'},
    ],
  });
  const moved = talk.thread(key2);
  assert.equal(moved.file, 0);
  assert.equal(moved.path, 'renamed.py');
  assert.equal(moved.start, 10);
  assert.equal(moved.end, 12);
  assert.equal(moved.line, 12);
});

test('гонка с новым снимком: фрагмент без id узнаётся по client_id и не дублируется', () => {
  const talk = createTalk({files: [{old: 'a.py', new: 'a.py'}]});
  const sent1 = talk.send({path: 'a.py', side: 'new', start: 5, end: 5, code: 'x = 1', text: 'почему?'});

  // Пока POST note ждёт доставки (до 10 с), сервер записал фрагмент в feedback.jsonl и прислал новый снимок
  talk.place({
    files: [{old: 'a.py', new: 'a.py'}],
    delivered: 0,
    notes: [
      {id: 1, path: 'a.py', side: 'new', start: 2, end: 2, code: 'y = 2', text: 'без client_id'},
      {id: 2, client_id: sent1.client_id, path: 'a.py', side: 'new', start: 8, end: 8, code: 'x = 1', text: 'почему?'},
    ],
  });

  const threads = talk.fileThreads(0);
  assert.equal(threads.length, 2);
  const mine = talk.thread(sent1.key);
  assert.equal(mine.line, 8);
  assert.equal(mine.start, 8);

  // Когда POST note возвращается, тот же фрагмент переходит в ok без дубля
  assert.equal(talk.sent(sent1.key, {id: 2, delivered: true}), sent1.key);
  assert.equal(talk.fileThreads(0).length, 2);
  assert.equal(talk.thread(sent1.key).id, 2);
  assert.equal(talk.thread(sent1.key).items[0].state, 'ok');
});




test('selectionOf берёт только выделение: путь, сторону, диапазон и код', () => {
  assert.deepEqual(
    selectionOf({path: 'a.py', side: 'new', start: 1, end: 2, code: 'x', line: 2, text: 'q', thread: 3}),
    {path: 'a.py', side: 'new', start: 1, end: 2, code: 'x'},
  );
});

test('select: из индекса файла и стороны выводит путь, из ветки берёт готовый', () => {
  const talk = createTalk({files: FILES});
  const span = {side: 'old', start: 3, end: 4, code: 'x'};
  assert.deepEqual(talk.select({file: 0, ...span}), {file: 0, path: 'old.py', ...span});
  assert.deepEqual(talk.select({file: 1, ...span, side: 'new'}), {file: 1, path: 'del.py', ...span, side: 'new'});
  const {key} = talk.send({path: 'old.py', ...span, text: 'q'});
  const again = talk.select(talk.thread(key));
  assert.deepEqual(again, {file: 0, path: 'old.py', ...span});
});

test('send отдаёт payload для сервера: выделение, текст, ветка и client_id', () => {
  const talk = createTalk({files: FILES});
  const {payload, client_id} = talk.send({path: 'a.py', side: 'new', start: 1, end: 2, code: 'c', text: 'вопрос', rows: [1]});
  assert.deepEqual(payload, {path: 'a.py', side: 'new', start: 1, end: 2, code: 'c', text: 'вопрос', thread: null, client_id});
});
