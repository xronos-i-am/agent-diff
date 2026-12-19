// Координация страницы с сервером из session.ts: heartbeat и long-poll, слияние данных, оптимистичные
// отправки и откаты. Транспорт — in-memory заглушка, таймеры — mock.timers node:test: без браузера и Playwright.
import assert from 'node:assert/strict';
import {afterEach, type TestContext, test} from 'node:test';
import {isReanalyzeBlocked} from '../frontend/src/format.ts';
import {createSession, type Post} from '../frontend/src/session.ts';
import type {PageData, ServerDiscussion} from '../frontend/src/types.ts';

const HEAD = '1111111111';

const page = (extra: Partial<PageData> = {}): PageData => ({
  title: 't',
  repo: 'r',
  old: '0000000000',
  head: HEAD,
  titles: {general: 'Общие', group: 'Группы', out: 'Вне диффа'},
  version: 'v1',
  files: [{key: 'k1', old: 'a.py', new: 'a.py', patch: 'p1'}],
  ann: {summary: '', groups: []},
  pairs: [],
  discussions: [],
  delivered: 0,
  analyzed: 'a1',
  ...extra,
});

const human = (extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id: 1,
  author: 'human',
  origin: 'human_question',
  text: 'вопрос',
  replies: [],
  status: 'open',
  anchor: {path: 'a.py', side: 'new', start: 1, end: 1, lost: false},
  ...extra,
});

const agent = (extra: Partial<ServerDiscussion> = {}): ServerDiscussion => ({
  id: 1,
  author: 'agent',
  origin: 'annotation',
  text: 'слово агента',
  replies: [],
  status: 'open',
  anchor: {path: 'a.py', side: 'new', start: 2, end: 2, lost: false},
  ...extra,
});

const feedback = (extra: Partial<ServerDiscussion> = {}): ServerDiscussion =>
  human({
    id: 2,
    origin: 'human_question',
    kind: 'feedback',
    text: 'фидбек',
    anchor: {path: null, side: null, start: null, end: null, lost: false},
    replies: [{id: 3, author: 'agent', text: 'черновик', reply_to: 2}],
    ...extra,
  });

const deferred = <T>() => {
  let resolve!: (value: T) => void;
  let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return {promise, resolve, reject};
};

// Микрозадачи: обработчики транспорта и heartbeat — обычные async-функции, таймеры двигает только тест
const flush = async (times = 20) => {
  for (let i = 0; i < times; i++) await Promise.resolve();
};

type Reply = unknown | Error | ((body: unknown) => unknown | Promise<unknown>);

function transport(replies: Record<string, Reply> = {}) {
  const calls: Array<{action: string; body: unknown; extra?: RequestInit}> = [];
  const post: Post = async (action, body, extra) => {
    calls.push({action, body, extra});
    const reply = replies[action];
    const value = typeof reply === 'function' ? (reply as (b: unknown) => unknown)(body) : reply;
    if (value instanceof Error) throw value;
    return value ?? {};
  };
  return {post, calls};
}

const sessions: Array<ReturnType<typeof createSession>> = [];

afterEach(() => {
  for (const session of sessions.splice(0, sessions.length)) session.dispose();
});

function setup(
  data: PageData = page(),
  replies: Record<string, Reply> = {},
  hooks: {isAskOpen?: () => boolean; onBeforeRebuild?: (next: PageData) => void; isVisible?: () => boolean} = {},
) {
  const {post, calls} = transport(replies);
  const toasts: string[] = [];
  const rebuilt: PageData[] = [];
  let changes = 0;
  const session = createSession({
    initialData: data,
    post,
    isAskOpen: hooks.isAskOpen ?? (() => false),
    onBeforeRebuild: next => {
      rebuilt.push(next);
      hooks.onBeforeRebuild?.(next);
    },
    onChange: () => {
      changes++;
    },
    onToast: msg => {
      toasts.push(msg);
    },
    ...(hooks.isVisible ? {isVisible: hooks.isVisible} : {}),
  });
  sessions.push(session);
  return {session, calls, toasts, rebuilt, changes: () => changes};
}

const aliveCount = (calls: Array<{action: string}>) => calls.filter(call => call.action === 'alive').length;

test('heartbeat: 5 с, пока агент не слушает, 60 с, когда ждать некого, и снова 5 с на ошибке', async (t: TestContext) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  let listening = false;
  let broken = false;
  const {session, calls} = setup(page(), {
    alive: () => {
      if (broken) throw new Error('нет сервера');
      return {listening, delivered: 0};
    },
  });

  session.scheduleHeartbeat();
  await flush();
  assert.equal(aliveCount(calls), 1);
  assert.match(session.agentOff ?? '', /не ждёт/);

  t.mock.timers.tick(5000);
  await flush();
  assert.equal(aliveCount(calls), 2);

  // Агент снова слушает и ждать некого: следующий heartbeat — через минуту
  listening = true;
  t.mock.timers.tick(5000);
  await flush();
  assert.equal(aliveCount(calls), 3);
  assert.equal(session.agentOff, null);
  t.mock.timers.tick(59999);
  await flush();
  assert.equal(aliveCount(calls), 3);
  t.mock.timers.tick(1);
  await flush();
  assert.equal(aliveCount(calls), 4);

  // Сервер страницы молчит: состояние канала не меняется, а быстрый heartbeat повторяет запрос
  broken = true;
  const before = aliveCount(calls);
  t.mock.timers.tick(60000);
  await flush();
  assert.equal(aliveCount(calls), before + 1);
  assert.equal(session.agentOff, null);
  t.mock.timers.tick(5000);
  await flush();
  assert.equal(aliveCount(calls), before + 2);
  session.dispose();
});

test('индикатор: первый ответ молчит, а тост — только при переходе «слушал → перестал»', async () => {
  let listening = false;
  let broken = false;
  const {session, toasts} = setup(page(), {
    alive: () => {
      if (broken) throw new Error('нет сервера');
      return {listening, delivered: 0};
    },
  });

  // Загрузка без слушателя: мягкое состояние есть, тоста нет
  assert.equal(session.agentKnown, false);
  session.scheduleHeartbeat();
  await flush();
  assert.equal(session.agentKnown, true);
  assert.match(session.agentOff ?? '', /не ждёт/);
  assert.deepEqual(toasts, []);

  // Агент начал слушать: индикатор зеленеет без тоста
  listening = true;
  session.scheduleHeartbeat();
  await flush();
  assert.equal(session.agentOff, null);
  assert.deepEqual(toasts, []);

  // Слушал и перестал: один мягкий тост, повторный жёлтый его не дублирует
  listening = false;
  session.scheduleHeartbeat();
  await flush();
  assert.deepEqual(toasts, ['Агент сейчас не ждёт сообщений: написанное сохранится и дойдёт, когда он вернётся']);
  session.scheduleHeartbeat();
  await flush();
  assert.equal(toasts.length, 1);

  // Сервер пропал из зелёного: отдельного SERVER_OFF больше нет — состояние и тосты не меняются
  listening = true;
  session.scheduleHeartbeat();
  await flush();
  broken = true;
  session.scheduleHeartbeat();
  await flush();
  assert.equal(session.agentOff, null);
  assert.deepEqual(toasts.slice(1), []);
  session.dispose();
});

test('первый зелёный ответ alive перерисовывает страницу, хотя agentOff не менялся', async () => {
  const {session, changes} = setup(page(), {alive: () => ({listening: true, delivered: 0})});
  assert.equal(session.agentKnown, false);
  assert.equal(changes(), 0);
  session.scheduleHeartbeat();
  await flush();
  assert.equal(session.agentKnown, true);
  assert.equal(session.agentOff, null);
  assert.ok(changes() >= 1);
  session.dispose();
});

test('heartbeat: недоставленное сообщение и повторный анализ держат 5 с до доставки', async (t: TestContext) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  let delivered = 0;
  const {session, calls} = setup(page(), {
    alive: () => ({listening: true, delivered}),
    message: () => ({id: 5, delivered: false}),
  });

  const picked = session.talk.select({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x'});
  const sending = session.sendMessage(picked, 'вопрос', []);
  await flush();
  assert.equal(session.talk.hasLate(), true);
  await sending;
  // Отправка сама назначила быстрый heartbeat, и до доставки он остаётся быстрым
  await session.reanalyze();
  assert.equal(session.reask?.state, 'late');
  session.scheduleHeartbeat(5000);
  await flush();
  const before = aliveCount(calls);
  t.mock.timers.tick(5000);
  await flush();
  assert.equal(aliveCount(calls), before + 1);

  // Агент получил #5: late → ok у сообщения и просьбы, следующий heartbeat — через минуту
  delivered = 5;
  t.mock.timers.tick(5000);
  await flush();
  assert.equal(session.talk.hasLate(), false);
  assert.equal(session.reask?.state, 'ok');
  const after = aliveCount(calls);
  t.mock.timers.tick(59999);
  await flush();
  assert.equal(aliveCount(calls), after);
  t.mock.timers.tick(1);
  await flush();
  assert.equal(aliveCount(calls), after + 1);
  session.dispose();
});

test('long-poll events: данные применяются, ошибка повторяется через 5 с, dispose останавливает', async (t: TestContext) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  const waits: Array<ReturnType<typeof deferred<unknown>>> = [];
  let askOpen = false;
  const {session, calls} = setup(
    page(),
    {
      alive: () => ({listening: true, delivered: 0}),
      events: () => {
        const next = deferred<unknown>();
        waits.push(next);
        return next.promise;
      },
    },
    {isAskOpen: () => askOpen},
  );

  session.start();
  await flush();
  assert.equal(calls.filter(call => call.action === 'events').length, 1);
  const eventCall = calls.find(call => call.action === 'events');
  assert.ok(eventCall);
  assert.deepEqual((eventCall.body as {keys: string[]}).keys, ['k1']);

  // Открытый поповер откладывает данные, но version уже новая: long-poll не просит ту же версию и не крутится
  askOpen = true;
  waits[0].resolve({data: page({version: 'v2', files: [{key: 'k2', old: 'b.py', new: 'b.py', patch: 'p2'}]})});
  await flush();
  assert.equal(session.data.version, 'v1');
  const deferredCall = calls.filter(call => call.action === 'events')[1];
  assert.equal((deferredCall.body as {version: string}).version, 'v2');
  askOpen = false;
  session.flushPending();
  assert.equal(session.data.version, 'v2');
  assert.equal(calls.filter(call => call.action === 'events').length, 2);

  // Пустой ответ {} — изменений нет: данные прежние, цикл сразу просит снова
  waits[1].resolve({});
  await flush();
  assert.equal(session.data.version, 'v2');
  assert.equal(calls.filter(call => call.action === 'events').length, 3);

  // Ошибка long-poll: повтор через 5 секунд, а не сразу
  waits[2].reject(new Error('нет сервера'));
  await flush();
  const failed = calls.filter(call => call.action === 'events').length;
  t.mock.timers.tick(4999);
  await flush();
  assert.equal(calls.filter(call => call.action === 'events').length, failed);
  t.mock.timers.tick(1);
  await flush();
  assert.equal(calls.filter(call => call.action === 'events').length, failed + 1);

  session.dispose();
  waits.at(-1)?.resolve({});
  await flush();
  const disposed = calls.filter(call => call.action === 'events').length;
  t.mock.timers.tick(60000);
  await flush();
  assert.equal(calls.filter(call => call.action === 'events').length, disposed);
});

test('dispose не оживляет старый long-poll: после нового start его ответ никого не будит', async (t: TestContext) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  const waits: Array<ReturnType<typeof deferred<unknown>>> = [];
  const {session, calls} = setup(page(), {
    alive: () => ({listening: true, delivered: 0}),
    events: () => {
      const next = deferred<unknown>();
      waits.push(next);
      return next.promise;
    },
  });
  const events = () => calls.filter(call => call.action === 'events').length;

  session.start();
  await flush();
  assert.equal(events(), 1);
  session.dispose();
  session.start();
  await flush();
  // Старый цикл ещё висит в своём post('events'), новый уже держит второй
  assert.equal(events(), 2);

  // Ответ старого поколения не применяется и не запускает следующий запрос
  waits[0].resolve({data: page({version: 'v-old'})});
  await flush();
  assert.equal(events(), 2);
  assert.equal(session.data.version, 'v1');

  // Новое поколение работает как обычно
  waits[1].resolve({data: page({version: 'v-new'})});
  await flush();
  assert.equal(session.data.version, 'v-new');
  assert.equal(events(), 3);
  session.dispose();
  waits[2]?.resolve({});
  await flush();
});

test('applyData сливает файлы по key и переносит раскрытый view при том же patch', () => {
  const seenBeforeRebuild: {old?: string | null; view?: string}[] = [];
  const {session} = setup(
    page({files: [{key: 'k1', old: 'a.py', new: 'a.py', patch: 'p1', view: 'раскрытое'}]}),
    {},
    {
      onBeforeRebuild: next => {
        seenBeforeRebuild.push({old: next.files[0]?.old, view: next.files[0]?.view});
      },
    },
  );
  // Сервер по /events присылает неизменившийся файл сокращённой заглушкой {key}:
  // слияние должно произойти до onBeforeRebuild, иначе mergeOpenState не узнает путь файла
  session.applyData(page({version: 'v2', files: [{key: 'k1'} as PageData['files'][number]]}));
  assert.equal(session.data.files[0].old, 'a.py');
  assert.equal(session.data.files[0].view, 'раскрытое');
  assert.equal(session.data.version, 'v2');
  assert.deepEqual(seenBeforeRebuild, [{old: 'a.py', view: 'раскрытое'}]);

  // Файл без key узнаётся по пути: ключ сменился, patch тот же — view переезжает
  session.applyData(page({version: 'v3', files: [{old: 'a.py', new: 'a.py', patch: 'p1'}]}));
  assert.equal(session.data.files[0].view, 'раскрытое');

  // Новый patch — новый текст строк: прежний view к нему не относится
  session.applyData(page({version: 'v4', files: [{old: 'a.py', new: 'a.py', patch: 'p2'}]}));
  assert.equal(session.data.files[0].view, undefined);
});

test('applyData ждёт закрытия поповера, flushPending применяет последние данные', () => {
  let askOpen = true;
  const {session, rebuilt} = setup(page(), {}, {isAskOpen: () => askOpen});

  session.applyData(page({version: 'v2'}));
  assert.equal(session.data.version, 'v1');
  assert.deepEqual(rebuilt, []);

  askOpen = false;
  session.flushPending();
  assert.equal(session.data.version, 'v2');
  assert.equal(rebuilt.length, 1);

  // Явный defer откладывает и при закрытой форме
  session.applyData(page({version: 'v3'}), {defer: true});
  assert.equal(session.data.version, 'v2');
  session.flushPending();
  assert.equal(session.data.version, 'v3');
});

test('sendMessage: гонка с events узнаёт своё сообщение по client_id и не дублирует его', async () => {
  const answer = deferred<unknown>();
  const {session, calls, toasts} = setup(page(), {message: () => answer.promise});

  const picked = session.talk.select({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x'});
  const sending = session.sendMessage(picked, 'почему?', []);
  await flush();
  const body = calls.at(-1)?.body as {client_id: string; snapshot: string; text: string};
  assert.equal(body.snapshot, HEAD);
  assert.equal(body.text, 'почему?');

  // Long-poll приносит то же сообщение раньше ответа на POST: по client_id оно не удваивается
  session.applyData(
    page({
      version: 'v2',
      delivered: 1,
      discussions: [human({id: 1, text: 'почему?', client_id: body.client_id})],
    }),
  );
  answer.resolve({id: 1, delivered: true});
  await sending;
  assert.equal(session.talk.fileThreads(0).length, 1);
  assert.deepEqual(
    session.talk.fileThreads(0)[0].items.map(item => [item.type, item.type === 'wait' ? undefined : item.text]),
    [
      ['sent', 'почему?'],
      ['wait', undefined],
    ],
  );
  assert.deepEqual(toasts, []);

  // Сервер не принял сообщение: тред остаётся с ошибкой отправки и тостом
  const broken = setup(page(), {message: () => new Error('нет сервера')});
  await broken.session.sendMessage(picked, 'не дошло', []);
  const failed = broken.session.talk.fileThreads(0)[0];
  assert.equal(failed.failed, true);
  assert.match(broken.toasts[0], /Комментарий не отправлен: нет сервера/);
  broken.session.dispose();
});

test('sendMessage: тред файла целиком уходит с путём и пустыми строками', async () => {
  const {session, calls} = setup(page(), {message: () => ({id: 1, delivered: true})});
  const picked = session.talk.select({file: 0, side: 'new', start: null, end: null});
  await session.sendMessage(picked, 'файл целиком', []);
  const body = calls.find(call => call.action === 'message')?.body as {
    path: string;
    side: string;
    start: number | null;
    end: number | null;
  };
  assert.deepEqual(
    {path: body.path, side: body.side, start: body.start, end: body.end},
    {
      path: 'a.py',
      side: 'new',
      start: null,
      end: null,
    },
  );
  const [thread] = session.talk.fileThreads(0);
  assert.equal(thread.line, null);
  assert.equal(thread.path, 'a.py');
  session.dispose();
});

test('editMessage и cancelMessage: отказ сервера оставляет сообщение, успех убирает его', async () => {
  const {session, calls, toasts} = setup(page(), {
    message: () => ({id: 1, delivered: false}),
    edit: () => new Error('агент уже получил'),
    cancel: () => ({}),
  });
  const picked = session.talk.select({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x'});
  await session.sendMessage(picked, 'вопос', []);
  const key = session.talk.fileThreads(0)[0].key;

  await session.editMessage(1, 'исправлено');
  const item = session.talk.thread(key)?.items[0];
  assert.equal(item?.type === 'sent' ? item.text : null, 'вопос');
  assert.match(toasts[0], /Сообщение не изменено: агент уже получил/);
  assert.deepEqual(calls.find(call => call.action === 'edit')?.body, {id: 1, text: 'исправлено'});

  await session.cancelMessage(1);
  assert.equal(session.talk.thread(key), null);
  session.dispose();
});

test('setStatus меняет статус сразу и откатывает его, если сервер ответил ошибкой', async () => {
  const {session, toasts, changes} = setup(page({discussions: [agent()]}), {
    resolve: () => new Error('нет сервера'),
  });
  const [thread] = session.talk.fileThreads(0);
  const pending = session.setStatus(thread.key, 'resolved');
  assert.equal(session.talk.thread(thread.key)?.resolved, true);

  await pending;
  assert.equal(session.talk.thread(thread.key)?.resolved, false);
  assert.match(toasts[0], /Статус не сохранён: нет сервера/);
  assert.ok(changes() >= 2);
});

test('фидбек уходит без слушающего агента: action и черновик, тост ведёт на форму', async () => {
  const {session, calls, toasts} = setup(page({feedback: 'https://github.com/o/r/issues/new'}), {
    message: () => ({id: 4, delivered: false}),
  });

  const issueRoot = await session.sendFeedback('сразу в issue', [], 'create_issue');
  const issue = calls.at(-1)?.body as {
    kind: string | undefined;
    action: string | undefined;
    path: string | null;
  };
  assert.equal(typeof issueRoot, 'number');
  assert.deepEqual([issue.kind, issue.action, issue.path], ['feedback', 'create_issue', null]);

  const draftRoot = await session.sendFeedback('сначала черновик', [], 'write_draft');
  assert.equal(typeof draftRoot, 'number');
  const draftCall = calls.at(-1);
  assert.ok(draftCall);
  assert.equal((draftCall.body as {action?: string}).action, 'write_draft');

  assert.deepEqual(toasts, [
    'Агент сейчас не ждёт — https://github.com/o/r/issues/new',
    'Агент сейчас не ждёт — https://github.com/o/r/issues/new',
  ]);
  assert.deepEqual(
    session.talk.general().map(t => t.text),
    ['сразу в issue', 'сначала черновик'],
  );
  session.dispose();
});

test('toReview и toIssue: фиксированные просьбы в подходящий тред, в том числе пока агент не ждёт', async () => {
  const {session, calls, toasts} = setup(
    page({review: {kind: 'pr', number: 1}, delivered: 2, discussions: [feedback()]}),
    {
      alive: () => ({listening: false, delivered: 2}),
      message: () => ({id: 10, delivered: false}),
    },
  );
  // Агент не ждёт — просьба всё равно уходит: сообщение сохраняется и дождётся его возвращения
  session.scheduleHeartbeat();
  await flush();
  const [reviewThread] = session.talk.general();
  await session.toIssue(reviewThread.key);
  assert.equal(calls.filter(call => call.action === 'message').length, 1);
  assert.deepEqual(toasts, []);

  // Агент слушает: «Создать issue» отвечает в корень фидбека мягкой просьбой и действием create_issue
  const listening = setup(
    page({feedback: 'https://github.com/o/r/issues/new', delivered: 2, discussions: [feedback()]}),
    {
      alive: () => ({listening: true, delivered: 2}),
      message: () => ({id: 10, delivered: true}),
    },
  );
  listening.session.scheduleHeartbeat();
  await flush();
  const [feedbackThread] = listening.session.talk.general();
  await listening.session.toIssue(feedbackThread.key);
  const issue = listening.calls.at(-1)?.body as {text: string; thread: number; kind?: string; action?: string};
  assert.deepEqual(
    [issue.text, issue.thread, issue.kind, issue.action],
    ['Создать issue из черновика.', 2, undefined, 'create_issue'],
  );

  // «В PR/MR» — в тред с якорем в диффе, тоже обычным сообщением
  const review = setup(page({review: {kind: 'pr', number: 1}, discussions: [agent()]}), {
    alive: () => ({listening: true, delivered: 0}),
    message: () => ({id: 11, delivered: true}),
  });
  review.session.scheduleHeartbeat();
  await flush();
  const [line] = review.session.talk.fileThreads(0);
  await review.session.toReview(line.key);
  const publish = review.calls.at(-1)?.body as {text: string; thread: number; action?: string};
  assert.deepEqual([publish.text, publish.thread, publish.action], ['Отправить итог треда в PR/MR.', 1, 'publish']);

  // Тред без строки в диффе и без внешней ветки не публикуется
  const off = setup(
    page({
      review: {kind: 'pr', number: 1},
      discussions: [human({id: 5, anchor: {path: 'gone.py', side: 'new', start: 1, end: 1, lost: false}})],
    }),
    {alive: () => ({listening: true, delivered: 0})},
  );
  off.session.scheduleHeartbeat();
  await flush();
  const [plain] = off.session.talk.outOfDiff();
  await off.session.toReview(plain.key);
  assert.equal(off.calls.filter(call => call.action === 'message').length, 0);
  session.dispose();
  listening.session.dispose();
  review.session.dispose();
  off.session.dispose();
});

test('reanalyze: просьба, отказ от второй, очистка черновиков, late → ok и fail', async () => {
  const answer = deferred<unknown>();
  const {session, calls, toasts} = setup(page(), {message: () => answer.promise});
  const draft = session.talk.send({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x', text: 'не дошло'});
  session.talk.fail(draft.key, 'нет сервера');
  assert.equal(session.talk.fileThreads(0).length, 1);

  const pending = session.reanalyze();
  await flush();
  assert.equal(session.reask?.state, 'sending');
  // Пока просьба в пути, вторая не уходит
  await session.reanalyze();
  assert.equal(toasts.at(-1), 'Повторный анализ уже отправлен');
  assert.deepEqual((calls[0].body as {kind: string}).kind, 'reanalyze');

  answer.resolve({id: 7, delivered: false});
  await pending;
  assert.equal(session.reask?.state, 'late');
  // Сервер уже очистил журнал: неотправленный черновик страницы её не переживает
  assert.deepEqual(session.talk.fileThreads(0), []);
  session.talk.deliver(7);
  assert.equal(session.reask?.state, 'ok');

  // Ошибка сервера: просьба помечается fail и не висит
  const broken = setup(page(), {message: () => new Error('нет сервера')});
  await broken.session.reanalyze();
  assert.deepEqual(broken.session.reask, {state: 'fail', analyzed: 'a1', err: 'нет сервера'});

  // Агент не ждёт: просьба всё равно уходит и ждёт возвращения агента в состоянии late
  const off = setup(page(), {
    alive: () => ({listening: false, delivered: 0}),
    message: () => ({id: 8, delivered: false}),
  });
  off.session.scheduleHeartbeat();
  await flush();
  await off.session.reanalyze();
  assert.equal(off.session.reask?.state, 'late');
  assert.equal(off.calls.filter(call => call.action === 'message').length, 1);
  session.dispose();
  broken.session.dispose();
  off.session.dispose();
});

test('завершение разбора событиями до ответа POST показывает тост один раз', async () => {
  const answer = deferred<unknown>();
  const {session, toasts} = setup(page({delivered: 0, discussions: []}), {message: () => answer.promise});
  try {
    const pending = session.reanalyze();
    assert.equal(session.reask?.state, 'sending');
    session.applyData(page({version: 'v2', delivered: 10, reanalyzing: false, discussions: []}));
    assert.equal(session.reask?.state, 'sending');
    assert.deepEqual(toasts, []);

    answer.resolve({id: 10, delivered: true});
    await pending;
    assert.equal(session.reask, null);
    assert.deepEqual(toasts, ['Разбор обновлён']);
  } finally {
    session.dispose();
  }
});

test('тост «Разбор обновлён»: после новой аннотации, один раз и после возвращения скрытой вкладки', async () => {
  let visible = true;
  let nextId = 5;
  const {session, toasts} = setup(
    page(),
    {message: () => ({id: nextId++, delivered: true})},
    {isVisible: () => visible},
  );

  await session.reanalyze();
  assert.equal(session.reask?.state, 'ok');
  // Сервер очистил журнал и сообщает, что повторный разбор ещё идёт
  session.applyData(page({version: 'v2', reanalyzing: true}));
  assert.equal(session.reask?.state, 'ok');
  assert.deepEqual(toasts, []);

  // Новая аннотация завершила повторный разбор: признак снят, разбор обновлён
  session.applyData(
    page({
      version: 'v3',
      reanalyzing: false,
      discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})],
    }),
  );
  assert.deepEqual(toasts, ['Разбор обновлён']);
  assert.equal(session.reask, null);

  // Та же аннотация в следующих данных тост не повторяет
  session.applyData(
    page({
      version: 'v4',
      reanalyzing: false,
      discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})],
    }),
  );
  assert.deepEqual(toasts, ['Разбор обновлён']);

  // Скрытая вкладка: тост ждёт возвращения и показывается один раз
  visible = false;
  await session.reanalyze();
  session.applyData(page({version: 'v5', reanalyzing: true}));
  session.applyData(
    page({
      version: 'v6',
      reanalyzing: false,
      discussions: [agent({id: 12, origin: 'annotation', text: 'ещё'})],
    }),
  );
  assert.deepEqual(toasts, ['Разбор обновлён']);
  assert.equal(session.reask, null);

  visible = true;
  session.flushPendingToast();
  assert.deepEqual(toasts, ['Разбор обновлён', 'Разбор обновлён']);
  session.flushPendingToast();
  assert.deepEqual(toasts, ['Разбор обновлён', 'Разбор обновлён']);
  session.dispose();
});

test('тост «Разбор обновлён» не появляется без просьбы о повторном анализе', () => {
  const {session, toasts} = setup(page());
  session.applyData(page({version: 'v2', discussions: [agent({id: 3})]}));
  assert.deepEqual(toasts, []);
  session.dispose();
});

test('тост «Разбор обновлён» не повторяется после перезагрузки и приходит даже после смены снимка', async () => {
  // Перезагрузка без активного разбора: новая аннотация сама по себе не показывает тост
  const reloaded = setup(
    page({reanalyzing: false, discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})]}),
  );
  assert.deepEqual(reloaded.toasts, []);
  assert.equal(reloaded.session.reask, null);

  // Перезагрузка посреди повторного разбора восстанавливает ожидание, и тост приходит на снятие признака
  const active = setup(
    page({analyzed: 'a1', reanalyzing: true, discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})]}),
  );
  assert.equal(active.session.reask?.state, 'ok');
  assert.deepEqual(active.toasts, []);
  active.session.applyData(page({version: 'v2', analyzed: 'a2', reanalyzing: true, discussions: []}));
  assert.equal(active.session.reask?.state, 'ok');
  assert.deepEqual(active.toasts, []);
  active.session.applyData(
    page({
      version: 'v3',
      analyzed: 'a2',
      reanalyzing: false,
      discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})],
    }),
  );
  assert.deepEqual(active.toasts, ['Разбор обновлён']);
  assert.equal(active.session.reask, null);

  // Повторный --prepare после правок меняет снимок (analyzed) до --annotate: признак reanalyzing держит
  // ожидание, а тост появляется один раз при снятии признака даже с прежней аннотацией
  let nextId = 5;
  const {session, toasts} = setup(page(), {message: () => ({id: nextId++, delivered: true})});
  await session.reanalyze();
  session.applyData(page({version: 'v2', analyzed: 'a2', reanalyzing: true, discussions: []}));
  assert.equal(session.reask?.state, 'ok');
  assert.deepEqual(toasts, []);

  session.applyData(
    page({
      version: 'v3',
      analyzed: 'a2',
      reanalyzing: false,
      discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})],
    }),
  );
  assert.deepEqual(toasts, ['Разбор обновлён']);
  session.applyData(
    page({
      version: 'v4',
      analyzed: 'a2',
      reanalyzing: false,
      discussions: [agent({id: 9, origin: 'annotation', text: 'новое'})],
    }),
  );
  assert.deepEqual(toasts, ['Разбор обновлён']);

  session.dispose();
  reloaded.session.dispose();
  active.session.dispose();
});

test('refreshThreads: счётчики, warning и ошибка — тостами, флаг виден во время запроса', async () => {
  const answer = deferred<unknown>();
  const {session, toasts} = setup(page(), {'refresh-threads': () => answer.promise});
  const pending = session.refreshThreads();
  assert.equal(session.refreshingThreads, true);
  answer.resolve({total: 3, added: 1, resolved: 2});
  await pending;
  assert.equal(session.refreshingThreads, false);
  assert.equal(toasts[0], 'Обсуждения обновлены: всего 3, новых 1, решено в PR/MR 2');

  const warn = setup(page(), {'refresh-threads': () => ({warning: 'нет gh'})});
  await warn.session.refreshThreads();
  assert.equal(warn.toasts[0], 'Обсуждения не обновлены: нет gh');

  const broken = setup(page(), {'refresh-threads': () => new Error('нет сети')});
  await broken.session.refreshThreads();
  assert.equal(broken.toasts[0], 'Обсуждения не обновлены: нет сети');
  assert.equal(broken.session.refreshingThreads, false);
});

test('bye шлёт keepalive и глотает ошибку, resume возвращает heartbeat', async (t: TestContext) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  const {session, calls} = setup(page(), {
    alive: () => ({listening: true, delivered: 0}),
    bye: () => new Error('нет сервера'),
  });
  session.bye();
  await flush();
  assert.deepEqual([calls[0].action, calls[0].extra?.keepalive], ['bye', true]);

  session.scheduleHeartbeat(60000);
  session.resume();
  await flush();
  assert.equal(aliveCount(calls), 1);
  session.dispose();
});

test('в состоянии «не ждёт» отправка сообщений и действий не блокируется', async () => {
  const {session, calls} = setup(
    page({
      review: {kind: 'pr', number: 1},
      feedback: 'https://github.com/o/r/issues/new',
      delivered: 2,
      discussions: [agent(), feedback()],
    }),
    {
      alive: () => ({listening: false, delivered: 2}),
      message: () => ({id: 99, delivered: false}),
    },
  );

  session.scheduleHeartbeat();
  await flush();
  assert.ok(session.agentOff);

  const picked = session.talk.select({path: 'a.py', side: 'new', start: 1, end: 1, code: 'x'});
  await session.sendMessage(picked, 'сообщение при не ждёт', []);
  await session.toReview(session.talk.fileThreads(0)[0].key);
  await session.toIssue(session.talk.general()[0].key);
  await session.reanalyze();

  const sent = calls.filter(c => c.action === 'message');
  assert.equal(sent.length, 4);
  session.dispose();
});

test('Переход Агента в состояние «не ждёт» во время повторного разбора разблокирует Кнопку «Заново»', async () => {
  let listening = true;
  const {session, toasts} = setup(page(), {
    alive: () => ({listening, delivered: 5}),
    message: () => ({id: 5, delivered: true}),
  });
  try {
    session.scheduleHeartbeat();
    await flush();
    await session.reanalyze();
    assert.equal(session.reask?.state, 'ok');
    assert.equal(isReanalyzeBlocked(session.reask, session.agentOff), true);

    listening = false;
    session.scheduleHeartbeat();
    await flush();
    assert.ok(session.agentOff);
    assert.equal(isReanalyzeBlocked(session.reask, session.agentOff), false);
    assert.equal(toasts.includes('Разбор обновлён'), false);
  } finally {
    session.dispose();
  }
});

test('Сессия из setup() освобождается после завершения теста без ручного dispose()', async (t: TestContext) => {
  let disposeCalls = 0;
  let origDispose: (() => void) | undefined;
  await t.test('создание сессии через setup() без ручного dispose()', () => {
    const {session} = setup();
    origDispose = session.dispose.bind(session);
    session.dispose = () => {
      disposeCalls++;
      origDispose?.();
    };
  });
  try {
    assert.equal(disposeCalls, 1);
    // Повторное завершение теста без setup() не вызывает dispose() у сессии из предыдущего теста
    await t.test('следующий тест без setup()', () => {});
    assert.equal(disposeCalls, 1);
  } finally {
    origDispose?.();
  }
});

test('Несколько сессий из setup() освобождаются после завершения теста без ручного dispose()', async (t: TestContext) => {
  const disposeCalls = [0, 0];
  const origDisposes: Array<() => void> = [];
  await t.test('создание двух сессий через setup() без ручного dispose()', () => {
    for (let i = 0; i < 2; i++) {
      const {session} = setup();
      const orig = session.dispose.bind(session);
      origDisposes.push(orig);
      session.dispose = () => {
        disposeCalls[i]++;
        orig();
      };
    }
  });
  try {
    assert.deepEqual(disposeCalls, [1, 1]);
  } finally {
    for (const orig of origDisposes) orig();
  }
});

test('Одна сессия с активным таймером heartbeat освобождается при завершении теста без ручного dispose()', async (t: TestContext) => {
  t.mock.timers.enable({apis: ['setTimeout']});
  let disposeCalls = 0;
  let origDispose: (() => void) | undefined;
  let capturedCalls: Array<{action: string}> = [];
  await t.test('сессия с запланированным heartbeat на 60 с без ручного dispose()', () => {
    const {session, calls} = setup(page(), {alive: () => ({listening: true, delivered: 0})});
    capturedCalls = calls;
    origDispose = session.dispose.bind(session);
    session.dispose = () => {
      disposeCalls++;
      origDispose?.();
    };
    session.scheduleHeartbeat(60000);
  });
  try {
    assert.equal(disposeCalls, 1);
    t.mock.timers.tick(60000);
    await flush();
    assert.equal(aliveCount(capturedCalls), 0);
  } finally {
    origDispose?.();
  }
});
