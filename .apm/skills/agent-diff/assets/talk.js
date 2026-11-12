// Логика Переписки страницы без DOM: build_page встраивает файл в page.html вместо заглушки, а тесты node импортируют его.
// Источник — список обсуждений страницы (D.discussions, схема в docs/discussions.md): модуль сам добавляет в него
// свежие фрагменты и ответы агента, и из его списка рисуются и панель, и обсуждения под строками.
// На странице наружу виден один createTalk: путь стороны и форма выделения остаются внутри модуля
// biome-ignore lint/correctness/noUnusedVariables: глобальное имя, его вызывает page.js в том же <script>
const createTalk = (() => {
  const pathOf = (f, side) => (side === 'old' ? f.old || f.new : f.new || f.old);

  // Выделение Фрагмента: где он стоит и какой код захвачен; остальное (текст, ветка, состояние) к выделению не относится
  const SELECTION_FIELDS = ['path', 'side', 'start', 'end', 'code'];
  const selectionOf = src => Object.fromEntries(SELECTION_FIELDS.map(field => [field, src[field]]));

  // Состояния фрагмента, при которых человек ждёт ответа: copied и fail ответа не ждут
  const WAITING = ['sending', 'late', 'ok'];
  const orNull = value => (value === undefined ? null : value);

  function createTalk(initial) {
    let files = [];
    // Обсуждение: {key, id, author, origin, path, side, start, end, lost, code, text, status, entries}.
    // status — open или resolved, на стороне сервера он хранится по id обсуждения.
    // text — слово агента, с которого начат комментарий аннотации; entries — реплики человека по порядку
    // ({key, note, client_id, text, state, err}), у вопроса человека первая из них — сам вопрос.
    // Сначала идут обсуждения с сервера, за ними — отправленные здесь и ещё не вернувшиеся с него
    let discs = [];
    // Ответы агента по номеру фрагмента, на который он ответил: ответ приходит раньше номера и раньше новых данных
    const answers = {};
    let cur = 0;
    let nextKey = 1;

    const fileOfSelection = sel => files.findIndex(f => pathOf(f, sel.side) === sel.path);
    const fileFor = disc => (disc.path === null ? -1 : fileOfSelection(disc));
    const byKey = key => discs.find(disc => disc.key === key);
    const byId = id => discs.find(disc => disc.id === id);
    const rootNote = disc => (disc.author === 'agent' || !disc.entries.length ? undefined : disc.entries[0].note);
    // Ссылка на ветку в запросе сервера: id обсуждения агента (комментарий `a:…` или вопрос `q:…`) или номер корневого фрагмента человека
    const refOf = disc => (disc.author === 'agent' ? disc.id : rootNote(disc));
    const byRef = ref =>
      typeof ref === 'string' ? byId(ref) : discs.find(disc => ref !== undefined && rootNote(disc) === ref);
    const entryByKey = key => {
      for (const disc of discs) {
        const entry = disc.entries.find(item => item.key === key);
        if (entry) return {disc, entry};
      }
      return null;
    };
    const discOfNote = note => discs.find(disc => note !== undefined && disc.entries.some(item => item.note === note));

    function thread(key) {
      const disc = byKey(key);
      if (!disc) return null;
      const items = [];
      if (disc.author === 'agent') items.push({type: 'agent', text: disc.text});
      for (const entry of disc.entries) {
        items.push({type: 'sent', state: entry.state, id: entry.note, text: entry.text, err: entry.err});
        const said = entry.note === undefined ? undefined : answers[entry.note];
        for (const text of said || []) items.push({type: 'agent', text});
        if (entry.note !== undefined && entry.state === 'ok' && !said) items.push({type: 'wait'});
      }
      const last = items[items.length - 1];
      const spoken = items.filter(item => item.type !== 'wait');
      const lastSpoken = spoken[spoken.length - 1];
      return {
        key: disc.key,
        discussion: disc.id,
        id: refOf(disc),
        author: disc.author,
        origin: disc.origin,
        file: fileFor(disc),
        ...selectionOf(disc),
        lost: disc.lost,
        line: disc.end,
        // Продолжать разговор не на что, пока агент не ответил; на слово агента без реплик человека ответить можно сразу
        canReply: items.length > 0 && last.type === 'agent' && disc.status !== 'resolved',
        resolved: disc.status === 'resolved',
        text: spoken.length ? spoken[0].text : '',
        replies: Math.max(spoken.length - 1, 0),
        last: lastSpoken && lastSpoken.type === 'agent' ? 'agent' : 'human',
        // Ветка ждёт ответа, чьего бы то ни было: последнее слово за человеком, и он не получил ответа, или открытый
        // вопрос агента, где последнее слово за агентом; упавшая отправка — отдельный признак
        waiting:
          last !== undefined &&
          (last.type === 'wait' ||
            (last.type === 'sent' && WAITING.includes(last.state)) ||
            (disc.origin === 'agent_question' && disc.status !== 'resolved' && last.type === 'agent')),
        failed: last !== undefined && last.type === 'sent' && last.state === 'fail',
        items,
      };
    }

    // Выделение с путём: из страницы приходит индекс файла и сторона, из ветки — уже путь
    function select(src) {
      const file = src.file !== undefined ? src.file : fileOfSelection(src);
      const path = src.path !== undefined ? src.path : pathOf(files[file], src.side);
      return {file, ...selectionOf({...src, path})};
    }

    function send(note, opts = {}) {
      const key = nextKey++;
      const client_id = opts.copied
        ? undefined
        : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}-${key}`;
      const entry = {
        key,
        note: undefined,
        client_id,
        text: note.text,
        state: opts.copied ? 'copied' : 'sending',
        err: undefined,
      };
      let disc = note.thread ? byRef(note.thread) : null;
      if (!disc) {
        disc = {
          key: nextKey++,
          id: undefined,
          author: 'human',
          origin: 'human_question',
          ...selectionOf(note),
          lost: false,
          entries: [],
        };
        discs.push(disc);
      }
      disc.entries.push(entry);
      // Новая реплика человека возвращает решённое обсуждение в открытые: сервер делает то же при записи фрагмента
      disc.status = 'open';
      // payload — то, что страница отправляет серверу: форму записи фрагмента знает только модуль
      const payload = {...selectionOf(note), text: note.text, thread: note.thread || null, client_id};
      return {key, rootKey: disc.key, client_id, payload};
    }

    function sent(key, res) {
      const found = entryByKey(key);
      if (!found) return null;
      found.entry.note = res.id;
      found.entry.state = res.delivered ? 'ok' : 'late';
      if (found.disc.id === undefined && found.disc.entries[0] === found.entry) found.disc.id = `h:${res.id}`;
      return found.disc.key;
    }

    function fail(key, err) {
      const found = entryByKey(key);
      if (!found) return null;
      found.entry.state = 'fail';
      found.entry.err = err;
      return found.disc.key;
    }

    function deliver(delivered) {
      const changed = [];
      for (const disc of discs) {
        for (const entry of disc.entries) {
          if (entry.state === 'late' && entry.note <= delivered) {
            entry.state = 'ok';
            if (!changed.includes(disc.key)) changed.push(disc.key);
          }
        }
      }
      return changed;
    }

    function reply(answer, nextCursor) {
      answers[answer.id] = answers[answer.id] || [];
      answers[answer.id].push(answer.text);
      if (nextCursor !== undefined) cur = nextCursor;
      else cur++;
      const disc = discOfNote(answer.id);
      // Ответ агента, как и реплика человека, возвращает решённое обсуждение в открытые
      if (disc) disc.status = 'open';
      return disc ? disc.key : null;
    }

    // Статус обсуждения: меняется здесь сразу, а страница шлёт серверу {id, status} из ответа.
    // Обсуждение без id сервер ещё не знает: статус ему не ставится — null
    function setStatus(key, status) {
      const disc = byKey(key);
      if (!disc || disc.id === undefined) return null;
      const was = disc.status;
      disc.status = status;
      return {id: disc.id, status, was};
    }

    // Реплики человека обсуждения с сервера и ответы агента на них: ответ стоит после реплики, на которую он дан
    function incomingEntries(inc) {
      const entries = [];
      const said = {};
      let last = null;
      if (inc.author !== 'agent') {
        const raw = inc.id ? +String(inc.id).slice(2) : Number.NaN;
        last = Number.isNaN(raw) ? undefined : raw;
        entries.push({note: last, client_id: inc.client_id, text: inc.text, state: inc.state});
      }
      for (const item of inc.replies || []) {
        if (item.author === 'human') {
          last = item.note;
          entries.push({note: item.note, client_id: item.client_id, text: item.text, state: item.state});
        } else if (last !== null && last !== undefined) {
          said[last] = said[last] || [];
          said[last].push(item.text);
        }
      }
      return {entries, said};
    }

    function place(data) {
      files = data.files || [];
      const fromServer = [];
      // Обсуждения, у которых статус пришёл другой: страница перерисует их ветки, ключ блока файла от статуса не зависит
      const statusChanged = [];
      for (const inc of data.discussions || []) {
        const first = inc.client_id;
        const disc = byId(inc.id) ||
          (first &&
            discs.find(item => item.id === undefined && item.entries[0] && item.entries[0].client_id === first)) || {
            key: nextKey++,
            entries: [],
          };
        const anchor = inc.anchor || {};
        Object.assign(disc, {
          id: inc.id,
          author: inc.author,
          origin: inc.origin,
          path: orNull(anchor.path),
          side: orNull(anchor.side),
          start: orNull(anchor.start),
          end: orNull(anchor.end),
          lost: !!anchor.lost,
        });
        if (inc.code !== undefined) disc.code = inc.code;
        if (inc.author === 'agent') disc.text = inc.text;
        if ((disc.status || 'open') !== (inc.status || 'open')) statusChanged.push(disc.key);
        disc.status = inc.status || 'open';
        const {entries, said} = incomingEntries(inc);
        const merged = entries.map(item => {
          // Номер или client_id: фрагмент, отправленный отсюда, узнаётся и до того, как POST note вернул номер
          const known = disc.entries.find(
            old =>
              (old.note !== undefined && old.note === item.note) ||
              (item.client_id && old.client_id === item.client_id),
          );
          if (known) {
            known.note = item.note;
            return known;
          }
          return {
            key: nextKey++,
            note: item.note,
            client_id: item.client_id,
            text: item.text,
            state: item.state || (item.note !== undefined ? 'late' : 'copied'),
            err: undefined,
          };
        });
        disc.entries = [...merged, ...disc.entries.filter(old => !merged.includes(old))];
        // Ответы только дописываются: событие могло принести ответ позже, чем собраны эти данные
        for (const [note, texts] of Object.entries(said)) {
          if (!answers[note] || answers[note].length < texts.length) answers[note] = texts;
        }
        fromServer.push(disc);
      }
      // Комментарий агента, которого нет в новых данных, ушёл после повторного анализа; ветки человека не уходят
      discs = [...fromServer, ...discs.filter(disc => !fromServer.includes(disc) && disc.origin === 'human_question')];
      const changed = deliver(data.delivered || 0);
      return [...changed, ...statusChanged.filter(key => !changed.includes(key))];
    }

    // Страница рисует ветки — обсуждения с ответами и состоянием, а не внутренние записи
    const threadsOf = list => list.map(disc => thread(disc.key));
    const fileThreads = file => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) === file));
    const outOfDiff = () => threadsOf(discs.filter(disc => disc.path !== null && fileFor(disc) < 0));
    const general = () => threadsOf(discs.filter(disc => disc.path === null));
    const thinking = () =>
      discs
        .flatMap(disc => disc.entries)
        .filter(entry => entry.note !== undefined && entry.state === 'ok' && !answers[entry.note])
        .map(entry => entry.note);
    const hasLate = () => discs.some(disc => disc.entries.some(entry => entry.state === 'late'));
    const cursor = () => cur;

    // Шапка файла и потерявшие строку — раньше остальных, остальные — по номеру строки; равные номера — как пришли
    const lineOrder = list =>
      list
        .map((item, at) => [item, at])
        .sort(
          ([a, i], [b, j]) =>
            (a.start === null ? -Infinity : a.start) - (b.start === null ? -Infinity : b.start) || i - j,
        )
        .map(([item]) => item);

    // Список панели: «Общие», файлы в заданном порядке чтения, «Вне диффа»; пустые группы не попадают.
    // order — номера файлов в порядке чтения, файлы вне него идут следом
    function listing(order) {
      const all = [...order, ...files.map((_, i) => i)].filter((file, at, list) => list.indexOf(file) === at);
      const groups = [];
      const common = general();
      if (common.length) groups.push({kind: 'general', threads: lineOrder(common)});
      for (const file of all) {
        const threads = fileThreads(file);
        if (threads.length) groups.push({kind: 'file', file, threads: lineOrder(threads)});
      }
      const out = outOfDiff();
      if (out.length) groups.push({kind: 'out', threads: lineOrder(out)});
      return groups;
    }

    // Счётчик тулбара: сколько обсуждений всего и сколько ветвей ждут ответа
    const counts = () => {
      const all = discs.map(disc => thread(disc.key));
      return {total: all.length, waiting: all.filter(item => item.waiting).length};
    };

    // Снимок Переписки в формате D для сохранения автономной страницы
    function snapshot() {
      const allNotes = [];
      const allReplies = [];
      let maxDelivered = 0;

      function formatEntries(entries, threadId) {
        const result = [];
        for (const entry of entries) {
          const h = {author: 'human', text: entry.text};
          if (entry.note !== undefined) h.note = entry.note;
          if (entry.client_id !== undefined) h.client_id = entry.client_id;
          if (entry.state) h.state = entry.state;
          result.push(h);

          const noteRecord = {text: entry.text};
          if (entry.note !== undefined) noteRecord.id = entry.note;
          if (entry.client_id !== undefined) noteRecord.client_id = entry.client_id;
          if (threadId !== undefined) noteRecord.thread = threadId;
          allNotes.push(noteRecord);

          if (entry.note !== undefined && (entry.state === 'ok' || answers[entry.note]?.length)) {
            if (entry.note > maxDelivered) maxDelivered = entry.note;
          }

          for (const text of answers[entry.note] || []) {
            result.push({author: 'agent', text});
            if (entry.note !== undefined) {
              allReplies.push({id: entry.note, text});
            }
          }
        }
        return result;
      }

      const discussions = discs.map(disc => {
        const anchor = {
          path: orNull(disc.path),
          side: orNull(disc.side),
          start: orNull(disc.start),
          end: orNull(disc.end),
          lost: !!disc.lost,
        };
        if (disc.author === 'agent') {
          return {
            id: disc.id,
            author: disc.author,
            origin: disc.origin,
            anchor,
            text: disc.text,
            replies: formatEntries(disc.entries, disc.id),
            status: disc.status || 'open',
          };
        }
        // Human question
        const first = disc.entries[0];
        const replies = [];
        if (first) {
          const rootRecord = {
            text: first.text,
            ...selectionOf(disc),
          };
          if (first.note !== undefined) rootRecord.id = first.note;
          if (first.client_id !== undefined) rootRecord.client_id = first.client_id;
          allNotes.push(rootRecord);

          if (first.note !== undefined && (first.state === 'ok' || answers[first.note]?.length)) {
            if (first.note > maxDelivered) maxDelivered = first.note;
          }

          for (const text of answers[first.note] || []) {
            replies.push({author: 'agent', text});
            if (first.note !== undefined) {
              allReplies.push({id: first.note, text});
            }
          }
        }
        const threadRef = disc.id || (first?.note !== undefined ? first.note : undefined);
        replies.push(...formatEntries(disc.entries.slice(1), threadRef));

        const item = {
          author: 'human',
          origin: 'human_question',
          anchor,
          text: first ? first.text : '',
          replies,
          status: disc.status || 'open',
        };
        if (disc.id !== undefined) item.id = disc.id;
        else if (first?.note !== undefined) item.id = `h:${first.note}`;
        if (disc.code !== undefined) item.code = disc.code;
        if (first && first.client_id !== undefined) item.client_id = first.client_id;
        return item;
      });

      return {
        discussions,
        delivered: maxDelivered,
        notes: allNotes,
        replies: allReplies,
      };
    }

    if (initial) {
      place(initial);
      cur = (initial.replies || []).length;
    }

    return {
      select,
      send,
      sent,
      fail,
      deliver,
      reply,
      setStatus,
      place,
      thread,
      fileThreads,
      outOfDiff,
      general,
      listing,
      counts,
      thinking,
      hasLate,
      cursor,
      snapshot,
    };
  }

  // Только для тестов node: на странице module нет
  if (typeof module !== 'undefined') module.exports = {createTalk, pathOf, selectionOf};
  return createTalk;
})();
