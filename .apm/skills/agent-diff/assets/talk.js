// Логика Переписки страницы без DOM: build_page встраивает файл в page.html вместо заглушки, а тесты node импортируют его.
const pathOf = (f, side) => (side === 'old' ? f.old || f.new : f.new || f.old);

function createTalk(initial) {
  let files = [];
  const notes = [];
  const replies = {};
  let cur = 0;
  let nextKey = 1;

  const fileFor = x => files.findIndex(f => pathOf(f, x.side) === x.path);
  const byKey = key => notes.find(x => x.key === key);
  const rootOf = x => (x && x.thread ? notes.find(y => y.id === x.thread) : x);
  const rootKey = s => { const r = rootOf(s); return r ? r.key : (s ? s.key : null); };

  function thread(key) {
    const root = rootOf(byKey(key));
    if (!root) return null;
    const items = [];
    for (const x of [root, ...(root.id ? notes.filter(y => y.thread === root.id) : [])]) {
      items.push({type: 'sent', state: x.state, id: x.id, text: x.text, err: x.err});
      (replies[x.id] || []).forEach(text => items.push({type: 'agent', text}));
      if (x.id && x.state === 'ok' && !replies[x.id]) items.push({type: 'wait'});
    }
    const canReply = items.length > 0 && items[items.length - 1].type === 'agent';
    return {
      key: root.key, id: root.id, file: root.file, path: root.path, side: root.side,
      start: root.start, end: root.end, line: root.line, code: root.code, canReply, items,
    };
  }

  function send(note, opts = {}) {
    const key = nextKey++;
    const client_id = opts.copied ? undefined : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${key}`;
    const item = {
      key, client_id, file: fileFor(note), path: note.path, side: note.side,
      start: note.start, end: note.end, line: note.end, code: note.code, text: note.text,
      thread: note.thread || null, state: opts.copied ? 'copied' : 'sending', id: undefined, err: undefined,
    };
    notes.push(item);
    return {key, rootKey: rootKey(item), client_id};
  }

  function sent(key, res) {
    const s = byKey(key);
    if (!s) return null;
    s.id = res.id;
    s.state = res.delivered ? 'ok' : 'late';
    return rootKey(s);
  }

  function fail(key, err) {
    const s = byKey(key);
    if (!s) return null;
    s.state = 'fail';
    s.err = err;
    return rootKey(s);
  }

  function deliver(delivered) {
    const changed = [];
    for (const s of notes) {
      if (s.state === 'late' && s.id <= delivered) {
        s.state = 'ok';
        const k = rootKey(s);
        if (k && !changed.includes(k)) changed.push(k);
      }
    }
    return changed;
  }

  function reply(r, nextCursor) {
    (replies[r.id] = replies[r.id] || []).push(r.text);
    if (nextCursor !== undefined) cur = nextCursor;
    else cur++;
    const s = notes.find(x => x.id === r.id);
    return rootKey(s);
  }

  function place(data) {
    files = data.files || [];
    for (const n of data.notes || []) {
      if (n.kind) continue;
      // Путь тоже: после переименования ответ в ветке иначе ушёл бы агенту со старым путём
      const at = {file: fileFor(n), path: n.path, start: n.start, end: n.end, line: n.end};
      const s = (n.client_id && notes.find(x => x.client_id === n.client_id))
        || notes.find(x => x.id === n.id);
      if (s) {
        Object.assign(s, at, {id: n.id});
      } else {
        notes.push({
          key: nextKey++, client_id: n.client_id, ...at, side: n.side, code: n.code, text: n.text,
          id: n.id, thread: n.thread || null, state: 'late', err: undefined,
        });
      }
    }
    notes.forEach(s => { if (!s.id) s.file = fileFor(s); });
    return deliver(data.delivered || 0);
  }

  const fileThreads = file => notes.filter(s => !s.thread && s.file === file).map(s => thread(s.key));
  const outOfDiff = () => notes.filter(s => !s.thread && s.file < 0).map(s => thread(s.key));
  const thinking = () => notes.filter(s => s.id && s.state === 'ok' && !replies[s.id]).map(s => s.id);
  const hasLate = () => notes.some(s => s.state === 'late');
  const cursor = () => cur;

  if (initial) {
    place(initial);
    for (const r of initial.replies || []) reply(r);
  }

  return {send, sent, fail, deliver, reply, place, thread, fileThreads, outOfDiff, thinking, hasLate, cursor};
}

// Только для тестов node: на странице module нет
if (typeof module !== 'undefined') module.exports = {createTalk, pathOf};
