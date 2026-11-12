// Логика Переписки страницы без DOM: build_page встраивает файл в page.html вместо заглушки, а тесты node импортируют его.
// На странице наружу виден один createTalk: путь стороны и форма выделения остаются внутри модуля
const createTalk = (() => {
  const pathOf = (f, side) => (side === 'old' ? f.old || f.new : f.new || f.old);

  // Выделение Фрагмента: где он стоит и какой код захвачен; остальное (текст, ветка, состояние) к выделению не относится
  const SELECTION_FIELDS = ['path', 'side', 'start', 'end', 'code'];
  const selectionOf = src => Object.fromEntries(SELECTION_FIELDS.map(field => [field, src[field]]));

  function createTalk(initial) {
    let files = [];
    const notes = [];
    const replies = {};
    let cur = 0;
    let nextKey = 1;

    const fileFor = note => files.findIndex(f => pathOf(f, note.side) === note.path);
    const byKey = key => notes.find(note => note.key === key);
    const byId = id => notes.find(note => note.id === id);
    const rootOf = note => (note && note.thread ? byId(note.thread) : note);
    const rootKey = note => { const root = rootOf(note); return root ? root.key : (note ? note.key : null); };

    function thread(key) {
      const root = rootOf(byKey(key));
      if (!root) return null;
      const items = [];
      for (const note of [root, ...(root.id ? notes.filter(other => other.thread === root.id) : [])]) {
        items.push({type: 'sent', state: note.state, id: note.id, text: note.text, err: note.err});
        (replies[note.id] || []).forEach(text => items.push({type: 'agent', text}));
        if (note.id && note.state === 'ok' && !replies[note.id]) items.push({type: 'wait'});
      }
      const canReply = items.length > 0 && items[items.length - 1].type === 'agent';
      return {
        key: root.key, id: root.id, file: root.file, ...selectionOf(root), line: root.line, canReply, items,
      };
    }

    // Выделение с путём: из страницы приходит индекс файла и сторона, из ветки — уже путь
  function select(src) {
    const file = src.file !== undefined ? src.file : fileFor(src);
    const path = src.path !== undefined ? src.path : pathOf(files[file], src.side);
    return {file, ...selectionOf({...src, path})};
  }

  function send(note, opts = {}) {
      const key = nextKey++;
      const client_id = opts.copied ? undefined : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${key}`;
      const item = {
        key, client_id, file: fileFor(note), ...selectionOf(note), line: note.end, text: note.text,
        thread: note.thread || null, state: opts.copied ? 'copied' : 'sending', id: undefined, err: undefined,
      };
      notes.push(item);
      // payload — то, что страница отправляет серверу: форму записи фрагмента знает только модуль
    const payload = {...selectionOf(item), text: item.text, thread: item.thread, client_id};
    return {key, rootKey: rootKey(item), client_id, payload};
    }

    function sent(key, res) {
      const note = byKey(key);
      if (!note) return null;
      note.id = res.id;
      note.state = res.delivered ? 'ok' : 'late';
      return rootKey(note);
    }

    function fail(key, err) {
      const note = byKey(key);
      if (!note) return null;
      note.state = 'fail';
      note.err = err;
      return rootKey(note);
    }

    function deliver(delivered) {
      const changed = [];
      for (const note of notes) {
        if (note.state === 'late' && note.id <= delivered) {
          note.state = 'ok';
          const root = rootKey(note);
          if (root && !changed.includes(root)) changed.push(root);
        }
      }
      return changed;
    }

    function reply(answer, nextCursor) {
      (replies[answer.id] = replies[answer.id] || []).push(answer.text);
      if (nextCursor !== undefined) cur = nextCursor;
      else cur++;
      return rootKey(byId(answer.id));
    }

    function place(data) {
      files = data.files || [];
      for (const incoming of data.notes || []) {
        if (incoming.kind) continue;
        // Путь тоже: после переименования ответ в ветке иначе ушёл бы агенту со старым путём
        const pos = {file: fileFor(incoming), path: incoming.path, start: incoming.start, end: incoming.end, line: incoming.end};
        const known = (incoming.client_id && notes.find(note => note.client_id === incoming.client_id))
          || byId(incoming.id);
        if (known) {
          Object.assign(known, pos, {id: incoming.id});
        } else {
          notes.push({
            key: nextKey++, client_id: incoming.client_id, ...pos, side: incoming.side, code: incoming.code, text: incoming.text,
            id: incoming.id, thread: incoming.thread || null, state: 'late', err: undefined,
          });
        }
      }
      notes.forEach(note => { if (!note.id) note.file = fileFor(note); });
      return deliver(data.delivered || 0);
    }

    const fileThreads = file => notes.filter(note => !note.thread && note.file === file).map(note => thread(note.key));
    const outOfDiff = () => notes.filter(note => !note.thread && note.file < 0).map(note => thread(note.key));
    const thinking = () => notes.filter(note => note.id && note.state === 'ok' && !replies[note.id]).map(note => note.id);
    const hasLate = () => notes.some(note => note.state === 'late');
    const cursor = () => cur;

    if (initial) {
      place(initial);
      for (const answer of initial.replies || []) reply(answer);
    }

    return {select, send, sent, fail, deliver, reply, place, thread, fileThreads, outOfDiff, thinking, hasLate, cursor};
  }

  // Только для тестов node: на странице module нет
  if (typeof module !== 'undefined') module.exports = {createTalk, pathOf, selectionOf};
  return createTalk;
})();
