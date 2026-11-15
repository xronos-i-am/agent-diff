// Код страницы с DOM: build_page встраивает файл в page.html вместо заглушки после hunks.js, talk.js и toc.js,
// в один <script>, поэтому их имена здесь — общие глобальные. Отдельным файлом он лежит ради линтера
let D = JSON.parse(document.getElementById('data').textContent);
let A = D.ann;
const ic = x => `<span class="ic">${x}</span>`;
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
// Однострочный fmt — для заметки в шапке файла: ей нужна строка без блоков, а blockKey ключуется сырым текстом заметки.
// Остальной текст идёт через md
const fmt = s => esc(s).replace(/`([^`]+)`/g, '<code>$1</code>');
const markup = createMarkup(window.markdownit);
const md = markup.render;
const label = f => (f.old && f.new && f.old !== f.new ? `${f.old} → ${f.new}` : f.new || f.old);
// Ключ блока меняется вместе с файлом или комментариями агента к нему: блок с прежним ключом перерисовка переносит как есть.
// Ветки человека в ключ не входят: они рисуются сразу и обновляются по ключу ветки
const blockKey = (i, role, note) =>
  D.files[i].key +
  JSON.stringify([
    role,
    note,
    talk
      .fileThreads(i)
      .filter(t => t.author === 'agent')
      .map(t => [t.discussion, t.side, t.line, t.text]),
  ]);
// Номер файла блока — из его id: перерисовка переносит блок под новым номером
const fileOf = d => +d.id.slice(1);

const ROLE = {read: 'читать', same: 'то же самое', differs: 'отличается'};
const CATEGORY = {
  renamed: 'Переименованы',
  nocontent: 'Без содержимого',
  deleted: 'Удалены',
  binary: 'Бинарные',
  generated: 'Lock-файлы',
  read: 'Остальное',
};

function stat(f) {
  let s = `+${f.add} −${f.del}`;
  if (f.moved_add || f.moved_del) s += ` · перенесено +${f.moved_add} −${f.moved_del}`;
  if (f.status === 'A') s += ' · новый';
  if (f.status === 'R' && f.old !== f.new) s += ` · переименован, сходство ${f.sim}%`;
  if (f.detail) s += ` · ${f.detail}`;
  return s;
}

// Открытые файлы рисуются, когда подходят к окну: 200 файлов диффа сразу — миллион элементов DOM и десятки секунд.
// Пока файл не нарисован, его место держит оценка высоты — строка патча на строку таблицы, — а Ctrl+F находит
// копию патча. Замер: make bench
const LAZY_MARGIN = '1500px 0px';
const ROW_PX = 20;
const lazy =
  typeof IntersectionObserver === 'undefined'
    ? null
    : new IntersectionObserver(
        entries =>
          entries.forEach(en => {
            if (!en.isIntersecting) return;
            lazy.unobserve(en.target);
            en.target.draw?.();
          }),
        {rootMargin: LAZY_MARGIN},
      );

function fileBlock(i, role, note, open) {
  const f = D.files[i];
  const d = document.createElement('details');
  d.className = 'file';
  d.id = `f${i}`;
  d.dataset.key = blockKey(i, role, note);
  d.dataset.path = f.new || f.old;
  d.open = open;
  d.innerHTML =
    `<summary><span class="path">${esc(label(f))}</span>` +
    `<button type="button" class="copy-path" title="скопировать путь файла" aria-label="скопировать путь файла">📋</button><span class="stat">${esc(stat(f))}</span>` +
    (role ? `<span class="badge ${role}">${ROLE[role] || esc(role)}</span>` : '') +
    (note ? `<span class="note">${fmt(note)}</span>` : '') +
    `<label class="viewed-box" onclick="event.stopPropagation()"><input type="checkbox" ${open ? '' : 'checked'}> просмотрен</label></summary>` +
    `<div class="file-cmts"></div><div class="diff"></div>`;
  // Путь без абсолютной части и номера строки; клик по кнопке не сворачивает и не раскрывает файл
  const copyBtn = d.querySelector('.copy-path');
  copyBtn.addEventListener('click', async e => {
    e.preventDefault();
    e.stopPropagation();
    if (!(await copyText(d.dataset.path))) {
      showToast('Буфер обмена недоступен: путь не скопирован');
      return;
    }
    // Новый путь переименованного файла и старый путь удалённого — тот же d.dataset.path
    copyBtn.textContent = '✓';
    setTimeout(() => {
      copyBtn.textContent = '📋';
    }, 1500);
  });
  // Галочка — то же, что свёрнутый файл: отметить файл значит свернуть его
  const box = d.querySelector('.viewed-box input');
  box.addEventListener('change', () => {
    d.open = !box.checked;
  });
  // Обсуждения шапки и потерявшие строку стоят над диффом файла
  const header = talk.fileThreads(i).filter(t => t.line === null);
  const fc = d.querySelector('.file-cmts');
  if (header.length) fc.innerHTML = header.map(boxThread).join('');
  else fc.remove();
  const draw = () => {
    if (!d.dataset.drawn) {
      d.dataset.drawn = '1';
      // Копия патча нужна поиску, пока дифф не нарисован: у нарисованного файла она нашлась бы второй раз
      d.querySelector('.find-copy')?.remove();
      const diff = d.querySelector('.diff');
      diff.style.minHeight = '';
      drawDiff(fileOf(d), diff);
    }
  };
  // Переход к перенесённому блоку рисует файл сразу: событие toggle приходит позже, чем нужна прокрутка
  d.draw = draw;
  d.addEventListener('toggle', () => {
    box.checked = !d.open;
    // Событие приходит и при создании открытого блока: рисует его observer, когда блок подойдёт к окну
    if (d.open) lazy ? lazy.observe(d) : draw();
  });
  if (d.open) {
    if (lazy) {
      const patch = f.patch || '';
      if (patch.includes('@@')) d.querySelector('.diff').style.minHeight = `${patch.split('\n').length * ROW_PX}px`;
      lazy.observe(d);
    } else requestAnimationFrame(draw);
  }
  return d;
}

// Штатный Ctrl+F не видит дифф свёрнутого файла: его рисуют при раскрытии. Поэтому в простое после загрузки
// у каждого ненарисованного свёрнутого файла лежит копия патча — по div hidden="until-found" на строку патча, —
// которую браузер находит, но не рисует. Без поддержки until-found (не Chrome) копии не создаются
const CAN_FIND = 'onbeforematch' in document.body;
let copiesQueued = false;

function addCopy(d) {
  d.dataset.copy = '1';
  const patch = D.files[fileOf(d)].patch;
  // Без ханков drawDiff рисует заглушку: строки патча на странице не будет, и поиск нашёл бы то, чего не видно
  if (!patch?.includes('@@')) return;
  const box = document.createElement('div');
  box.className = 'find-copy';
  const rows = document.createDocumentFragment();
  patch.split('\n').forEach((text, n) => {
    if (!text) return;
    const row = document.createElement('div');
    row.hidden = 'until-found';
    row.dataset.line = n;
    row.textContent = text;
    rows.appendChild(row);
  });
  box.appendChild(rows);
  d.appendChild(box);
}

// По файлу за раз: первая отрисовка страницы не тяжелеет. Блоки, перенесённые перерисовкой, копию уже имеют
function queueCopies() {
  if (!CAN_FIND || copiesQueued) return;
  copiesQueued = true;
  const idle = window.requestIdleCallback || (fn => setTimeout(fn, 50));
  const step = () => {
    const d = document.querySelector('details.file:not([data-drawn]):not([data-copy])');
    if (!d) {
      copiesQueued = false;
      return;
    }
    addCopy(d);
    idle(step);
  };
  idle(step);
}

// Совпадение в копии: файл раскрывается и рисуется сразу, копия уходит, а к строке диффа страница ведёт сама
document.addEventListener(
  'beforematch',
  e => {
    const row = e.target.closest?.('.find-copy > [data-line]');
    const d = row?.closest('details.file');
    if (!d) return;
    const n = +row.dataset.line;
    d.open = true;
    d.draw();
    requestAnimationFrame(() => showMatch(d, n));
  },
  true,
);

function showMatch(d, n) {
  const t = lineTargets(D.files[fileOf(d)].patch)[n] || {kind: 'head'};
  const panes = [...d.querySelectorAll('.d2h-file-side-diff')].map(p => [...p.querySelectorAll('tbody tr')]);
  let k = -1;
  if (panes.length === 2 && panes[0].length === panes[1].length) {
    const rows = panes[t.kind === 'old' ? 0 : 1];
    if (t.kind === 'hunk') k = rows.indexOf(rows.filter(tr => tr.querySelector('.d2h-info'))[t.hunk]);
    else if (t.kind !== 'head') k = rows.findIndex(tr => lineNum(tr) === t.n);
  }
  if (k < 0) {
    d.scrollIntoView({block: 'start'});
    flash(d.querySelector('summary'));
    return;
  }
  const row = panes.map(rows => rows[k]);
  row[0].scrollIntoView({block: 'center'});
  for (const tr of row) tr.classList.add('jump');
  setTimeout(() => {
    for (const tr of row) tr.classList.remove('jump');
  }, 1500);
}

// Путь и строки блока переноса на стороне old (откуда) или new (куда)
const pairSide = (p, side) => (side === 'old' ? [p.from, p.from_start, p.from_end] : [p.to, p.to_start, p.to_end]);
const sidePath = (f, side) => (side === 'old' ? f.old : f.new);

function movedTitle(side, path, n) {
  for (const p of D.pairs) {
    if (side === 'old' && p.from === path && p.from_start <= n && n <= p.from_end)
      return `перенесено в ${p.to}:${p.to_start}–${p.to_end}`;
    if (side === 'new' && p.to === path && p.to_start <= n && n <= p.to_end)
      return `перенесено из ${p.from}:${p.from_start}–${p.from_end}`;
  }
  return side === 'old' ? 'перенесено (строка ушла в другое место)' : 'перенесено (строка пришла из другого места)';
}

const EXPAND_STEP = 20;

function expandControls(i, el) {
  const f = D.files[i];
  const p = parsePatch(f.view);
  if (!expandable(f, p)) return;
  const sides = [...el.querySelectorAll('.d2h-file-side-diff tbody')];
  const info = sides.map(tb => [...tb.querySelectorAll('tr')].filter(tr => tr.querySelector('td.d2h-info')));
  if (info.some(rows => rows.length !== p.hunks.length)) return;
  const tail = gap(p, f.lines.length, p.hunks.length);
  if (tail[1] >= tail[0])
    sides.forEach((tb, s) => {
      tb.insertAdjacentHTML(
        'beforeend',
        '<tr><td class="d2h-code-side-linenumber d2h-info"></td>' +
          '<td class="d2h-info"><div class="d2h-code-side-line"></div></td></tr>',
      );
      info[s].push(tb.lastElementChild);
    });
  // Сверху вниз, как промежуток лежит на странице: ↓ дописывает его к ханку выше, ↑ — к ханку ниже
  info[0].forEach((_, k) => {
    const [from, to] = gap(p, f.lines.length, k);
    const left = to - from + 1;
    if (left <= 0) return;
    const btn = (dir, size, icon, title) =>
      `<button data-dir="${dir}" data-size="${size}" title="${title}">${icon}</button>`;
    const all = btn(k ? 'down' : 'up', left, '↕', `все ${left} стр.`);
    const btns =
      left <= 2 * EXPAND_STEP
        ? [all]
        : [
            k ? btn('down', EXPAND_STEP, '↓', `${EXPAND_STEP} стр. ниже`) : '',
            all,
            k < p.hunks.length ? btn('up', EXPAND_STEP, '↑', `${EXPAND_STEP} стр. выше`) : '',
          ].filter(Boolean);
    for (const rows of info) {
      const tr = rows[k];
      tr.querySelector('.d2h-code-side-line').style.minHeight = `${btns.length * 20}px`;
      const td = tr.querySelector('.d2h-code-side-linenumber');
      td.classList.add('expand');
      td.innerHTML = btns.join('');
      td.addEventListener('click', e => {
        const b = e.target.closest('button');
        if (!b) return;
        closeAsk();
        expand(f, k, b.dataset.dir, +b.dataset.size);
        el.innerHTML = '';
        drawDiff(fileOf(el.closest('details.file')), el);
      });
    }
  });
}

function drawDiff(i, el) {
  const f = D.files[i];
  if (!f.patch?.includes('@@')) {
    el.innerHTML = `<div class="file-cmts muted">${f.binary ? 'бинарный файл' : 'текст не изменился'}</div>`;
    return;
  }
  f.view = f.view || f.patch;
  // Diff2Html режет патч и по \r: обломки строки сбили бы номера, и комментарий агента встал бы не на свою строку
  const ui = new Diff2HtmlUI(el, f.view.replaceAll('\r', '␍'), {
    outputFormat: 'side-by-side',
    drawFileList: false,
    matching: 'lines',
    diffStyle: 'word',
    highlight: true,
    colorScheme: 'auto',
    fileContentToggle: false,
    stickyFileHeaders: false,
  });
  ui.draw();
  ui.highlightCode();
  if (isDoc(f)) renderDoc(f, el);
  decorate(i, el);
  expandControls(i, el);
  alignRows(el);
  if (f.truncated)
    el.insertAdjacentHTML(
      'beforeend',
      `<div class="file-cmts muted">Показано не всё: ещё ${f.truncated.hunks} ханков, ${f.truncated.lines} строк патча — ` +
        'файл сгенерирован, остальное смотрите в git diff</div>',
    );
}

// Вычитка: файл markdown, а не правка. Слева у него не пустота «старой версии», а отрендеренный текст, справа — исходник
const isDoc = f => D.live?.doc != null && /\.(md|markdown)$/i.test(f.new || '') && f.lines?.length > 0;

// Каждый блок markdown встаёт в левую колонку напротив первой строки своего исходника; короткая сторона добивается
// пустотой выравниванием строк. Строка слева помнит строки исходника блока: по ним выделение в рендере
// становится фрагментом на new:-строки
function renderDoc(f, el) {
  const sides = el.querySelectorAll('.d2h-file-side-diff');
  if (sides.length < 2) return;
  const L = [...sides[0].querySelectorAll('tbody tr')];
  const R = [...sides[1].querySelectorAll('tbody tr')];
  if (L.length !== R.length) return;
  const rowOf = new Map();
  R.forEach((tr, k) => {
    const n = lineNum(tr);
    if (n !== null) rowOf.set(n, k);
  });
  for (const b of markup.blocks(f.lines.join('\n'))) {
    const k = rowOf.get(b.start);
    if (k === undefined) continue;
    const tr = L[k];
    tr.classList.add('doc-row');
    tr.dataset.from = b.start;
    tr.dataset.to = b.end;
    tr.lastElementChild.innerHTML = `<div class="doc-cell">${b.html}</div>`;
  }
  // hljs вшит в бандл diff2html и глобально не выставлен: берётся из экземпляра, как ниже у комментариев
  const h = new Diff2HtmlUI(document.createElement('div'), '').hljs;
  if (h) markup.highlight(sides[0], h);
}

// Колонки — две таблицы, и перенесённая строка одной выше своей пары в другой: пара встаёт на высоту большей
function alignRows(el) {
  const sides = el.querySelectorAll('.d2h-file-side-diff tbody');
  if (sides.length < 2) return;
  const [L, R] = [...sides].map(tb => [...tb.rows]);
  if (L.length !== R.length) return;
  [...L, ...R].forEach(tr => {
    tr.style.height = '';
  });
  // Высота строки дробная, а offsetHeight округляет её: разница копилась бы по пикселю на строку
  const height = tr => tr.getBoundingClientRect().height;
  const hl = L.map(height),
    hr = R.map(height);
  L.forEach((tr, k) => {
    if (hl[k] < hr[k]) tr.style.height = `${hr[k]}px`;
    else if (hr[k] < hl[k]) R[k].style.height = `${hl[k]}px`;
  });
}
// Ширина колонки меняется вместе с окном, а у свёрнутого файла строки не измерить: выравнивание — заново
let alignQueued = false;
addEventListener('resize', () => {
  setBarHeight();
  if (alignQueued) return;
  alignQueued = true;
  requestAnimationFrame(() => {
    alignQueued = false;
    document.querySelectorAll('details.file[open] .diff').forEach(alignRows);
  });
});
document.addEventListener(
  'toggle',
  e => {
    const d = e.target.closest?.('details.file');
    if (d?.open) alignRows(d.querySelector('.diff'));
  },
  true,
);

function lineNum(tr) {
  if (tr.classList.contains('cmt-row') || tr.querySelector('.d2h-info')) return null;
  const td = tr.querySelector('.d2h-code-side-linenumber');
  const n = td ? parseInt(td.textContent.trim(), 10) : NaN;
  return Number.isNaN(n) ? null : n;
}

// Строка под строкой диффа; невидимая копия на другой стороне держит строки обеих таблиц на одной высоте
function addRow(tr, other, inner, cls, before) {
  const make = ghost => {
    const r = document.createElement('tr');
    r.className = `cmt-row ${cls}${ghost ? ' ghost' : ''}`;
    r.innerHTML = `<td colspan="2"><div class="cmt-body">${inner}</div></td>`;
    return r;
  };
  const rows = [make(false), make(true)];
  tr[before ? 'before' : 'after'](rows[0]);
  other[before ? 'before' : 'after'](rows[1]);
  return rows;
}

function decorate(i, el) {
  const f = D.files[i];
  const sides = el.querySelectorAll('.d2h-file-side-diff');
  if (sides.length < 2) return;
  const L = [...sides[0].querySelectorAll('tbody tr')];
  const R = [...sides[1].querySelectorAll('tbody tr')];
  const num = lineNum;
  const mo = new Set(f.moved_old),
    mn = new Set(f.moved_new);
  // Строки, которых не было в разобранном снимке: агент их ещё не разбирал
  const fr = new Set(f.fresh || []);
  if (fr.size)
    R.forEach(tr => {
      const n = num(tr);
      if (n !== null && fr.has(n)) tr.querySelector('.d2h-code-side-linenumber').classList.add('fresh');
    });
  L.forEach(tr => {
    const n = num(tr);
    if (n !== null && mo.has(n) && tr.querySelector('.d2h-del')) {
      tr.classList.add('mv');
      tr.title = movedTitle('old', f.old, n);
    }
  });
  R.forEach(tr => {
    const n = num(tr);
    if (n !== null && mn.has(n) && tr.querySelector('.d2h-ins')) {
      tr.classList.add('mv');
      tr.title = movedTitle('new', f.new, n);
    }
  });
  // Над первой строкой перенесённого блока — ссылка на парный блок: подсказку при наведении никто не замечает
  D.pairs.forEach((p, k) => {
    for (const side of ['old', 'new']) {
      const [path, start, end] = pairSide(p, side);
      if (sidePath(f, side) !== path) continue;
      const other = side === 'old' ? 'new' : 'old';
      const [opath, ostart, oend] = pairSide(p, other);
      const [rows, others] = side === 'old' ? [L, R] : [R, L];
      // Первая строка блока бывает пустой или контекстной: метка встаёт над первой подсвеченной
      const idx = rows.findIndex(tr => num(tr) >= start && num(tr) <= end && tr.classList.contains('mv'));
      const label = `${side === 'old' ? '↳ в' : '↰ из'} ${opath}:${ostart}–${oend}`;
      if (idx >= 0)
        addRow(
          rows[idx],
          others[idx],
          `<a href="#" data-jump="${k}" data-side="${other}">${esc(label)}</a>`,
          'mv-link',
          true,
        );
    }
  });
  // Комментарии агента и ветки человека — одни обсуждения: каждое встаёт под своей строкой.
  // Перерисовка после раскрытия строк иначе сотрёт отметки
  let lost = '';
  for (const t of talk.fileThreads(i)) {
    // У шапки файла своё место — над диффом, его рисует fileBlock
    if (t.line === null) continue;
    const rows = t.side === 'old' ? L : R;
    const idx = rows.findIndex(tr => num(tr) === t.line);
    if (idx >= 0) drawThread(t, below(rows[idx]), below((t.side === 'old' ? R : L)[idx]));
    // Строку из раскрытого контекста после перезагрузки не видно, а удалённой правкой строки нет вовсе:
    // ветка встаёт над диффом файла
    else lost += lostThread(t, `${t.side}:${t.line}`);
  }
  if (lost) el.insertAdjacentHTML('afterbegin', lost);
}

// Последняя строка комментариев под строкой диффа: новая ветка встаёт после аннотации и прежних веток
function below(tr) {
  // Ссылка на перенесённый блок стоит над следующей строкой диффа и относится к ней
  const next = r => r.nextElementSibling;
  while (next(tr)?.classList.contains('cmt-row') && !next(tr).classList.contains('mv-link')) tr = next(tr);
  return tr;
}

// Панель: вкладки «Обсуждения», «Порядок чтения» и «Дерево»; список обсуждений строит talk.js, оглавление — toc.js.
// Открытие, вкладка и свёрнутость дерева в памяти страницы, а не в localStorage: после загрузки панель закрыта на обсуждениях
const panelEl = document.getElementById('panel');
const wide = () => matchMedia('(min-width: 1280px)').matches;
let panelOpen = false;
let panelTab = 'talk';
// Свёрнутые каталоги дерева по пути: новый каталог раскрыт; прокрутка списка у каждой вкладки своя
const folded = new Set();
const tabScroll = {};
// Файл, к которому перешли последним: помечен в списке по пути
let curPath = null;
// Ветка, к которой перешли последней: помечена в списке
let lastOpened = null;

// Под тулбаром: его высота меняется вместе с переносом кнопок на узком окне
function setBarHeight() {
  const bar = document.querySelector('.toolbar');
  if (bar) document.documentElement.style.setProperty('--bar-h', `${bar.offsetHeight}px`);
}

function setPanel(open) {
  panelOpen = open;
  panelEl.hidden = !open;
  panelEl.setAttribute('aria-label', TABS[panelTab]);
  const btn = document.getElementById('count-btn');
  if (btn) btn.setAttribute('aria-expanded', String(open));
  drawPanel();
  // Ширина колонок диффа изменилась: строки выравниваются заново
  requestAnimationFrame(() => document.querySelectorAll('details.file[open] .diff').forEach(alignRows));
}

const TABS = {talk: 'Обсуждения', order: 'Порядок чтения', tree: 'Дерево'};

function setTab(tab) {
  const list = panelEl.querySelector('.plist');
  tabScroll[panelTab] = list.scrollTop;
  panelTab = tab;
  panelEl.setAttribute('aria-label', TABS[tab]);
  drawPanel();
}

// Файлы в порядке чтения: группы аннотации, потом механика
function readingOrder() {
  const placed = A.groups.flatMap(g => g.files.map(x => x.file));
  const rest = D.files.map((_f, i) => i).filter(i => !placed.includes(i) && D.files[i].category in CATEGORY);
  return [...placed, ...Object.keys(CATEGORY).flatMap(key => rest.filter(i => D.files[i].category === key))];
}

const plural = n =>
  n % 10 === 1 && n % 100 !== 11
    ? 'ответ'
    : [2, 3, 4].includes(n % 10) && ![12, 13, 14].includes(n % 100)
      ? 'ответа'
      : 'ответов';

// :12, :30–34, −:12 для стороны old, «шапка» у файла без строки; у общего обсуждения места нет
function lineLabel(t) {
  if (t.path === null) return '';
  if (t.start === null) return 'шапка';
  return `${t.side === 'old' ? '−' : ''}:${t.start}${t.end !== null && t.end !== t.start ? `–${t.end}` : ''}`;
}

function panelItem(t, withPath) {
  const mark = t.failed
    ? '<span class="st bad" title="не отправлено">✗</span>'
    : t.waiting && !VIEW
      ? '<span title="ждёт ответа">⏳</span>'
      : '';
  const meta = [
    t.replies ? `↳ ${t.replies} ${plural(t.replies)} · последний ${t.last === 'agent' ? '🤖' : '👤'}` : '',
    t.lost ? '⚠ строка изменилась' : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const where = (withPath && t.path !== null ? t.path : '') + lineLabel(t);
  return (
    `<button class="pitem${t.resolved ? ' pres' : ''}${t.key === lastOpened ? ' cur' : ''}" data-key="${t.key}">` +
    `<span class="pl1"><span>${t.author === 'agent' ? '🤖' : '👤'}</span>` +
    (where ? `<span class="pwhere">${esc(where)}</span>` : '') +
    `<span class="ptext">${esc(t.text)}</span>${mark}</span>` +
    (meta ? `<span class="pmeta">${meta}</span>` : '') +
    `</button>`
  );
}

function drawPanel() {
  const c = talk.counts();
  const btn = document.getElementById('count-btn');
  if (btn) {
    // В копии ответа ждать не от кого: только число обсуждений
    btn.textContent = VIEW ? `💬 ${c.total}` : `💬 ${c.total} · ⏳ ${c.waiting}`;
    btn.title = VIEW ? `Обсуждений: ${c.total}` : `Обсуждений: ${c.total}; ждут ответа: ${c.waiting}`;
  }
  if (!panelOpen) return;
  const list = panelEl.querySelector('.plist');
  for (const b of panelEl.querySelectorAll('.ptab'))
    b.setAttribute('aria-selected', String(b.dataset.tab === panelTab));
  // Живое обновление перерисовывает список целиком, а читающий остаётся на своём месте
  const top = list.scrollTop;
  if (panelTab === 'talk') drawTalkList(list);
  else if (panelTab === 'order') drawOrderList(list);
  else drawTreeList(list);
  list.scrollTop = panelTab === drawPanel.shown ? top : tabScroll[panelTab] || 0;
  drawPanel.shown = panelTab;
}

function drawTalkList(list) {
  const groups = talk.listing(readingOrder());
  const title = g => (g.kind === 'general' ? 'Общие' : g.kind === 'out' ? 'Вне диффа' : label(D.files[g.file]));
  list.innerHTML = groups.length
    ? groups
        .map(
          g =>
            `<section class="pgroup"><h4 title="${esc(title(g))}"><bdi>${esc(title(g))}</bdi></h4>` +
            g.threads.map(t => panelItem(t, g.kind === 'out')).join('') +
            `</section>`,
        )
        .join('')
    : '<div class="muted pempty">Обсуждений пока нет</div>';
}

// Строка файла в оглавлении: только путь; длинный обрезается слева, полный — в title
function tocFile(i, text, depth) {
  const f = D.files[i];
  const cur = curPath !== null && (f.new === curPath || f.old === curPath);
  const full = label(f);
  return (
    `<button class="pitem tfile${cur ? ' cur' : ''}" data-file="${i}" title="${esc(full)}" style="padding-left:${12 + depth * 14}px">` +
    `<span class="tpath"><bdi>${esc(text)}</bdi></span></button>`
  );
}

// «Порядок чтения» на странице: список групп, а у групп с темой — вложенный список под номером темы (1, 1.1, 1.2)
function readingList(mech) {
  const numbers = fileToc.outline(A.groups);
  const item = (g, k) => `<li><a href="#g${k}">${esc(g.title)}</a> <span class="muted">(${g.files.length})</span></li>`;
  let h = '<ol>';
  let k = 0;
  while (k < A.groups.length) {
    const theme = numbers[k].theme;
    if (!theme) {
      h += item(A.groups[k], k);
      k += 1;
      continue;
    }
    h += `<li>${esc(theme)}<ol>`;
    do {
      h += item(A.groups[k], k);
      k += 1;
    } while (k < A.groups.length && !numbers[k].theme && A.groups[k].theme);
    h += '</ol></li>';
  }
  return `${h}${mech ? '<li><a href="#mech">Механика</a></li>' : ''}</ol>`;
}

function drawOrderList(list) {
  const sections = fileToc.reading(D.files, A.groups, Object.keys(CATEGORY));
  list.innerHTML = sections.length
    ? sections
        .map(sec => {
          const title = sec.title || CATEGORY[sec.key];
          return (
            (sec.theme ? `<div class="ptheme">${esc(sec.theme)}</div>` : '') +
            `<section class="pgroup${sec.nested ? ' psub' : ''}"><h4><button class="thead" data-target="${sec.target}" title="${esc(title)}">${esc(title)}</button></h4>` +
            sec.files.map(i => tocFile(i, label(D.files[i]), sec.nested ? 2 : 1)).join('') +
            `</section>`
          );
        })
        .join('')
    : '<div class="muted pempty">Файлов нет</div>';
}

function drawTreeList(list) {
  const rows = (nodes, depth) =>
    nodes
      .map(n => {
        if (n.type === 'file') return tocFile(n.file, n.label, depth);
        const shut = folded.has(n.path);
        return (
          `<button class="tdir" data-dir="${esc(n.path)}" aria-expanded="${!shut}" title="${esc(n.path)}" style="padding-left:${12 + depth * 14}px">` +
          `<span class="tarrow">${shut ? '▸' : '▾'}</span><span class="tpath"><bdi>${esc(n.name)}/</bdi></span></button>` +
          (shut ? '' : rows(n.children, depth + 1))
        );
      })
      .join('');
  list.innerHTML = D.files.length ? rows(fileToc.tree(D.files), 0) : '<div class="muted pempty">Файлов нет</div>';
}

// Подсветка цели перехода на 1,5 с: у файла — его шапка, у раздела — заголовок, у строки диффа — jump
function flash(el) {
  const cls = el.tagName === 'TR' ? 'jump' : 'flash';
  el.classList.add(cls);
  setTimeout(() => el.classList.remove(cls), 1500);
}

// Переход из оглавления: прокрутка к шапке файла или заголовку раздела без раскрытия файла
function openToc(target, file) {
  const el = file !== undefined ? document.getElementById(`f${file}`) : document.getElementById(target);
  if (file !== undefined) curPath = D.files[file].new || D.files[file].old;
  if (el) {
    el.scrollIntoView({block: 'start'});
    flash(file !== undefined ? el.querySelector('summary') : el.querySelector('h2, h3') || el);
  }
  if (!wide()) setPanel(false);
  else drawPanel();
}

// Файл раскрывается, блок обсуждения встаёт на экран и 1,5 с подсвечивается вместе со строкой кода
function openDiscussion(key) {
  const t = talk.thread(key);
  if (!t) return;
  lastOpened = key;
  const lit = [];
  let target = null;
  let at = 'center';
  if (t.file >= 0) {
    const d = document.getElementById(`f${t.file}`);
    if (d) {
      d.open = true;
      d.draw();
      const rows = [...d.querySelectorAll(`tr[data-sent="${key}"]`)];
      const first = rows.find(tr => !tr.classList.contains('ghost'));
      const box = d.querySelector(`[data-sent-file="${key}"]`);
      if (first) {
        let code = first.previousElementSibling;
        while (code?.classList.contains('cmt-row')) code = code.previousElementSibling;
        lit.push(...rows, ...(code ? [code] : []));
        target = first;
      } else {
        // Шапка и потерявшие строку ведут к шапке файла
        if (box) lit.push(box);
        target = d;
        at = 'start';
      }
    }
  } else {
    const box = document.querySelector(`#${t.path === null ? 'general' : 'out'} [data-sent-file="${key}"]`);
    if (box) lit.push(box);
    target = document.getElementById(t.path === null ? 'general' : 'out');
    at = 'start';
  }
  if (target) target.scrollIntoView({block: at});
  for (const el of lit) flash(el);
  // На узком экране панель закрывает диффа: после перехода она уходит сама
  if (!wide()) setPanel(false);
  else drawPanel();
}

panelEl.addEventListener('click', e => {
  if (e.target.closest('[data-a=close-panel]')) {
    setPanel(false);
    return;
  }
  const tab = e.target.closest('.ptab');
  if (tab) {
    setTab(tab.dataset.tab);
    return;
  }
  const dir = e.target.closest('.tdir');
  if (dir) {
    const path = dir.dataset.dir;
    if (!folded.delete(path)) folded.add(path);
    drawPanel();
    return;
  }
  const head = e.target.closest('.thead');
  if (head) {
    openToc(head.dataset.target);
    return;
  }
  const file = e.target.closest('.tfile');
  if (file) {
    openToc(null, +file.dataset.file);
    return;
  }
  const item = e.target.closest('.pitem');
  if (item) openDiscussion(+item.dataset.key);
});
// Клик мимо и Esc закрывают только выдвижную панель: на широком экране она часть страницы
document.addEventListener('click', e => {
  if (panelOpen && !wide() && !panelEl.contains(e.target) && !e.target.closest('#count-btn')) setPanel(false);
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && panelOpen && !wide() && !ask.contains(e.target)) setPanel(false);
});

// Сохранённая копия страницы (D.exported): только чтение, без сервера, обсуждения — на момент сохранения
const VIEW = !!D.exported;

// Выделение в панели диффа → фрагмент с привязкой к файлу, стороне и строкам
const askBtn = document.getElementById('ask-btn');
const ask = document.getElementById('ask');
const toast = document.getElementById('toast');
let picked = null;
const talk = createTalk(D);
let version = D.version;
let pendingData = null;
// Просьба о повторном анализе: такой же фрагмент для агента, только без строк, с тем же значком ожидания
let reask = null;
const TAB = Math.random().toString(36).slice(2);
const AGENT_OFF = 'Агент не слушает: комментарии не дойдут';
let agentOff = null;

async function post(action, body, extra) {
  let r;
  try {
    r = await fetch(action, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
      ...extra,
    });
  } catch (_err) {
    throw new Error('сервер страницы не отвечает — закройте окно и откройте страницу заново');
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error([data.error || `ошибка сервера (${r.status})`, data.hint].filter(Boolean).join('; '));
  return data;
}

// Реплика человека начинается иконкой, она меняется на месте: отправляется → ✓ получил или ⏳ в очереди
// rich: ответ человека в ветке рендерится как Markdown, а короткий вопрос в строке ветки остаётся текстом
function markEntry(s, rich) {
  const icon =
    VIEW && s.state !== 'fail'
      ? '<span class="st ok" title="отправлено">✓</span>'
      : {
          sending: '<span class="st spin" title="отправляется"></span>',
          ok: '<span class="st ok" title="агент получил">✓</span>',
          late: '<span class="st queued" title="агент пока не получил — дойдёт, когда он снова начнёт ждать фрагментов">⏳</span>',
          fail: `<span class="st bad" title="сервер не принял комментарий (${esc(s.err)})">✗</span>`,
        }[s.state];
  const err = s.state === 'fail' ? ` <span class="err">(${esc(s.err)})</span>` : '';
  const id = s.id ? `#${s.id} ` : '';
  if (rich) return `<div class="reply">${ic(icon)} <div>${id}${md(s.text)}${err}</div></div>`;
  return `${ic(icon)} ${id}${esc(s.text)}${err}`;
}

// Ветка — первый фрагмент, ответы человека в ней и ответы агента по порядку, все под одной строкой диффа.
// Для человека ответ агента — то же, что комментарий аннотации, поэтому и выглядит так же
function threadItems(t) {
  const items = t.items.map((x, i) => {
    if (x.type === 'sent') return ['sent-row', markEntry(x, i > 0)];
    if (x.type === 'agent') return ['agent', `<div class="reply">${ic('🤖')} ${md(x.text)}</div>`];
    return ['agent-wait', `${ic('🤖')} <span class="st spin"></span> <span class="muted">думает…</span>`];
  });
  // Вопрос агента отличает от комментария пометка перед текстом
  if (t.origin === 'agent_question')
    items[0][1] = items[0][1].replace('</span> ', '</span> <span class="badge">вопрос</span> ');
  // Решённое свёрнуто до первого сообщения; пометка и приглушённое сообщение раскрываются кликом, и статус снимается
  if (t.resolved) {
    const [cls, inner] = items[0];
    return [
      [`${cls} resolved`, inner],
      ['resolved resolved-note', `✓ решено · ${t.replies} ${plural(t.replies)} ▸`],
    ];
  }
  // Отвечают на ответ агента: пока его нет, продолжать разговор не на что
  const acts = [];
  if (!VIEW && t.canReply) acts.push(`<button class="reply-btn" data-thread="${t.key}">↩ ответить</button>`);
  // Обсуждению без id сервер ещё не знает: отметить его решённым можно, когда он ответит
  if (!VIEW && t.discussion !== undefined)
    acts.push(`<button class="resolve-btn" data-thread="${t.key}">✓ решено</button>`);
  if (acts.length) items[items.length - 1][1] += `<div>${acts.join(' ')}</div>`;
  return items;
}

// С конца: каждая строка встаёт сразу под строкой диффа
function drawThread(t, tr, other) {
  threadItems(t)
    .reverse()
    .forEach(([cls, inner]) => {
      addRow(tr, other, inner, cls).forEach(row => {
        row.dataset.sent = t.key;
      });
    });
}

const fileThread = t =>
  threadItems(t)
    .map(([cls, inner]) => `<div class="cmt-file ${cls.replace(/\bsent-row\b/, 'sent-file')}">${inner}</div>`)
    .join('');

// Ветка в блоке без строки диффа — шапка файла, «Общие», «Вне диффа»: refresh находит её по ключу;
// summary сохраняет внешний размер шрифта и ширину, а обёртка снаружи data-sent-file не затирается в refresh
const boxThread = t => {
  const box = `<div data-sent-file="${t.key}">${fileThread(t)}</div>`;
  return t.discussion === 'a:summary' ? `<div class="summary">${box}</div>` : box;
};

// Ветка без своей строки диффа: подпись говорит, где фрагмент был
const lostThread = (t, label) =>
  `<div class="muted sent-file-where">${esc(label)}</div><div data-sent-file="${t.key}">${fileThread(t)}</div>`;

// Агент получил фрагмент и ещё не ответил или получил просьбу о повторном анализе: человек ждёт его,
// и панель показывает, что ответ готовится, — иначе после ✓ на странице ничего не происходит
function drawThinking() {
  const el = document.getElementById('thinking');
  if (!el) return;
  const ids = talk.thinking().map(id => `#${id}`);
  const parts = [];
  if (ids.length) parts.push(`думает над ${ids.join(', ')}`);
  if (reask && reask.state === 'ok') parts.push('разбирает заново');
  el.hidden = agentOff !== null || !parts.length;
  el.innerHTML = `<span class="st spin"></span> Агент ${parts.join(' и ')}`;
}

// Ветка перерисовывается целиком и в невидимой копии на другой стороне: высоты строк совпадают
function refresh(key) {
  drawThinking();
  drawPanel();
  const t = talk.thread(key);
  if (!t) return;
  document.querySelectorAll(`[data-sent-file="${t.key}"]`).forEach(el => {
    el.innerHTML = fileThread(t);
  });
  const rows = [...document.querySelectorAll(`tr[data-sent="${t.key}"]`)];
  const mine = rows.find(x => !x.classList.contains('ghost'));
  const ghost = rows.find(x => x.classList.contains('ghost'));
  if (!mine || !ghost) return;
  const [tr, other] = [mine.previousElementSibling, ghost.previousElementSibling];
  for (const x of rows) x.remove();
  drawThread(t, tr, other);
}

function setAgent(msg) {
  agentOff = msg;
  const el = document.getElementById('agent-state');
  el.textContent = msg || '';
  el.hidden = !msg;
  askBtn.disabled = !!msg;
  const b = document.querySelector('button[data-a=reanalyze]');
  if (b) b.hidden = !!msg;
  ask.querySelector('[data-a=send]').disabled = !!msg;
  drawThinking();
}

// Сервер гаснет, когда вкладок нет: alive раз в минуту держит его, а ответ говорит, слушает ли агент.
// Пока агент не слушает или фрагмент ждёт в очереди, alive идёт каждые 5 с: страница открывается раньше,
// чем агент зовёт --next, и кнопка оживает, а ⏳ сменяется на ✓ сразу, а не через минуту
async function heartbeat() {
  clearTimeout(heartbeat.t);
  try {
    const st = await post('alive', {tab: TAB});
    setAgent(st.listening ? null : AGENT_OFF);
    talk.deliver(st.delivered).forEach(refresh);
    if (reask && reask.state === 'late' && reask.id <= st.delivered) {
      reask.state = 'ok';
      drawRe();
    }
  } catch (_err) {
    setAgent('Сервер страницы не отвечает: комментарии не дойдут');
  }
  const queued = talk.hasLate() || (reask && reask.state === 'late');
  heartbeat.t = setTimeout(heartbeat, agentOff || queued ? 5000 : 60000);
}

// Фрагмент встал в очередь: alive через 5 с, а не через минуту, сменит ⏳ на ✓, как только агент его получит
function pollSoon() {
  clearTimeout(heartbeat.t);
  heartbeat.t = setTimeout(heartbeat, 5000);
}

// Буфер обмена: navigator.clipboard, а без него — временный textarea; false, если не вышло ни то, ни другое
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_err) {
    const t = document.createElement('textarea');
    t.value = text;
    t.style.cssText = 'position:fixed;opacity:0;top:0';
    document.body.appendChild(t);
    t.select();
    try {
      return document.execCommand('copy');
    } catch (_e) {
      return false;
    } finally {
      t.remove();
    }
  }
}

function showToast(text) {
  toast.textContent = text;
  toast.style.display = 'block';
  clearTimeout(showToast.t);
  showToast.t = setTimeout(() => {
    toast.style.display = 'none';
  }, 3000);
}

function pick() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed) return null;
  const el = n => (n.nodeType === 1 ? n : n.parentElement);
  const a = el(sel.anchorNode).closest('tr'),
    b = el(sel.focusNode).closest('tr');
  const pane = a?.closest('.d2h-file-side-diff');
  if (!pane || !b || b.closest('.d2h-file-side-diff') !== pane) return null;
  const block = pane.closest('details.file');
  const panes = [...block.querySelectorAll('.d2h-file-side-diff')];
  const sideIdx = panes.indexOf(pane);
  const all = [...pane.querySelectorAll('tbody tr')];
  const [i1, i2] = [all.indexOf(a), all.indexOf(b)].sort((x, y) => x - y);
  // Выделение в рендере вычитки — это строки исходника тех блоков, которых оно коснулось: фрагмент встаёт на
  // new:-строки и рисуется под ними справа, а слева остаётся рендер
  if (sideIdx === 0 && block.querySelector('.doc-row')) {
    const hit = all.slice(i1, i2 + 1).filter(tr => tr.dataset.from);
    if (!hit.length) return null;
    const start = +hit[0].dataset.from;
    const end = +hit[hit.length - 1].dataset.to;
    const rall = [...panes[1].querySelectorAll('tbody tr')];
    const rrows = rall.filter(tr => {
      const n = lineNum(tr);
      return n !== null && n >= start && n <= end;
    });
    if (!rrows.length) return null;
    return {
      ...talk.select({
        file: +block.id.slice(1),
        side: 'new',
        start,
        end,
        code: rrows.map(tr => tr.querySelector('.d2h-code-line-ctn')?.textContent || '').join('\n'),
      }),
      rows: [...hit, ...rrows],
      other: pane,
      all: rall,
    };
  }
  const rows = all.slice(i1, i2 + 1).filter(tr => lineNum(tr) !== null);
  if (!rows.length) return null;
  const file = +block.id.slice(1);
  const side = sideIdx === 0 ? 'old' : 'new';
  return {
    ...talk.select({
      file,
      side,
      start: lineNum(rows[0]),
      end: lineNum(rows[rows.length - 1]),
      code: rows.map(tr => tr.querySelector('.d2h-code-line-ctn')?.textContent || '').join('\n'),
    }),
    rows,
    other: panes[1 - sideIdx],
    all,
  };
}

// У фрагмента удалённого файла строк нет: остаются путь и сторона
function where(p) {
  if (p.path === null || p.path === undefined) return 'без строки';
  return `${p.path} ${p.side}${p.start === null ? '' : `:${p.start}${p.end !== p.start ? `–${p.end}` : ''}`}`;
}

function closeAsk() {
  ask.style.display = 'none';
  askBtn.style.display = 'none';
  if (picked) for (const tr of picked.rows) tr.classList.remove('picked');
  picked = null;
  // После текущего обработчика: раскрытие строк сначала допишет f.view, и новая разметка его покажет
  if (pendingData)
    setTimeout(() => {
      if (pendingData) rebuild(pendingData);
    }, 0);
}

// Новые данные без перезагрузки — правка аннотации, новый снимок рабочего дерева или новый разбор.
// Блоки неизменившихся файлов переносятся как есть, с раскрытостью, раскрытыми строками и ветками,
// а место чтения остаётся, где было
function rebuild(data) {
  if (ask.style.display === 'block') {
    pendingData = data;
    return;
  }
  pendingData = null;
  closeAsk();
  const els = [...document.querySelectorAll('details.file')];
  const blocks = new Map(els.map(d => [d.dataset.key, d]));
  const files = new Map(els.map(d => [d.dataset.path, {patch: D.files[fileOf(d)].patch, open: d.open}]));
  const anchor = els.find(d => d.getBoundingClientRect().bottom > 0);
  const top = anchor?.getBoundingClientRect().top;
  // Файл, который у страницы уже есть, сервер присылает одним ключом: прежний объект хранит и раскрытые строки
  const known = new Map(D.files.map(f => [f.key, f]));
  data.files = data.files.map(f => known.get(f.key) || f);
  D = data;
  A = data.ann;
  const changed = talk.place(data);
  build({blocks, files});
  changed.forEach(refresh);
  setAgent(agentOff);
  // Открытые файлы рисуются в requestAnimationFrame из build: прокрутка правится после них
  if (anchor)
    requestAnimationFrame(() => {
      const el = document.querySelector(`details.file[data-path="${CSS.escape(anchor.dataset.path)}"]`);
      if (el) window.scrollBy(0, el.getBoundingClientRect().top - top);
    });
}

// Фрагменты файлов, ушедших из диффа: строки под ветку нет, а вопрос человека и ответ агента остаются на странице.
// Блок рисуется заново с каждой перерисовкой страницы: файл вернулся — ветка уходит к своей строке, ушёл — встаёт сюда
function drawOut() {
  const el = document.getElementById('out');
  if (!el) return;
  const ts = talk.outOfDiff();
  el.hidden = !ts.length;
  el.innerHTML = `<h3>Вне диффа (${ts.length})</h3>${ts.map(t => lostThread(t, where(t))).join('')}`;
}

// Обсуждения без файла: строки под ними нет, как и шапки файла, поэтому они стоят отдельным блоком над диффом
function drawGeneral() {
  const el = document.getElementById('general');
  if (!el) return;
  const ts = talk.general();
  el.hidden = !ts.length;
  el.innerHTML = `<h3>Общие (${ts.length})</h3>${ts.map(boxThread).join('')}`;
}

async function reanalyze() {
  if (agentOff || (reask && reask.state === 'sending')) return;
  reask = {state: 'sending', text: '', analyzed: D.analyzed};
  drawRe();
  try {
    const res = await post('note', {kind: 'reanalyze', snapshot: D.head});
    reask.id = res.id;
    reask.state = res.delivered ? 'ok' : 'late';
    if (!res.delivered) pollSoon();
  } catch (err) {
    reask.state = 'fail';
    reask.err = err.message;
  }
  drawRe();
}

function drawRe() {
  // Пришёл новый разбор: просьба выполнена
  if (reask && reask.analyzed !== D.analyzed) reask = null;
  const el = document.getElementById('re-state');
  if (el) el.innerHTML = reask ? markEntry(reask) : '';
  drawThinking();
}

// Long-poll: сервер отвечает, как только агент ответил на фрагмент или переписал аннотацию
async function listen() {
  try {
    const ev = await post('events', {cursor: talk.cursor(), version, keys: D.files.map(f => f.key)});
    (ev.replies || []).forEach(r => {
      const key = talk.reply(r, ev.cursor);
      if (key) refresh(key);
    });
    if (ev.data) {
      version = ev.data.version;
      rebuild(ev.data);
    }
    listen();
  } catch (_err) {
    // Сервер погас или перезапущен с новым адресом: повтор в ритме alive при молчащем агенте
    setTimeout(listen, 5000);
  }
}

document.addEventListener('mouseup', e => {
  if (VIEW || ask.contains(e.target) || e.target === askBtn) return;
  setTimeout(() => {
    const p = pick();
    if (!p) {
      if (ask.style.display !== 'block') askBtn.style.display = 'none';
      return;
    }
    if (ask.style.display === 'block') return;
    picked = p;
    askBtn.style.left = `${e.pageX + 8}px`;
    askBtn.style.top = `${e.pageY + 8}px`;
    askBtn.style.display = 'block';
  }, 0);
});

function openAsk(left, top, title) {
  ask.querySelector('.where').textContent = title;
  ask.querySelector('pre').textContent = picked.context !== undefined ? picked.context : picked.code;
  ask.style.left = `${Math.min(left, window.scrollX + document.documentElement.clientWidth - 580)}px`;
  ask.style.top = `${top}px`;
  askBtn.style.display = 'none';
  ask.style.display = 'block';
  ask.querySelector('textarea').value = '';
  ask.querySelector('textarea').focus();
}

askBtn.addEventListener('click', () => {
  if (!picked) return;
  for (const tr of picked.rows) tr.classList.add('picked');
  openAsk(parseInt(askBtn.style.left, 10), parseInt(askBtn.style.top, 10), where(picked));
});

// Переход к парному перенесённому блоку: файл раскрывается, блок встаёт в середину экрана и вспыхивает
document.addEventListener('click', e => {
  const a = e.target.closest('a[data-jump]');
  if (!a) return;
  e.preventDefault();
  const side = a.dataset.side;
  const [path, start, end] = pairSide(D.pairs[+a.dataset.jump], side);
  const d = document.getElementById(`f${D.files.findIndex(f => sidePath(f, side) === path)}`);
  if (!d) {
    showToast(`${path} нет на странице`);
    return;
  }
  d.open = true;
  d.draw();
  const pane = d.querySelectorAll('.d2h-file-side-diff')[side === 'old' ? 0 : 1];
  const rows = pane
    ? [...pane.querySelectorAll('tbody tr')].filter(tr => {
        const n = lineNum(tr);
        return n !== null && n >= start && n <= end && tr.classList.contains('mv');
      })
    : [];
  if (!rows.length) {
    d.scrollIntoView();
    showToast(`в диффе ${path} не нашлось строк ${start}–${end}`);
    return;
  }
  rows[0].scrollIntoView({block: 'center'});
  for (const tr of rows) tr.classList.add('jump');
  setTimeout(() => {
    for (const tr of rows) tr.classList.remove('jump');
  }, 1500);
});

// Статус обсуждения меняется на странице сразу; на сервере — по id, и вторая вкладка увидит его в новых данных
async function changeStatus(key, status) {
  const res = talk.setStatus(key, status);
  if (!res) return;
  refresh(key);
  try {
    await post('resolve', {id: res.id, status});
  } catch (err) {
    talk.setStatus(key, res.was || 'open');
    refresh(key);
    showToast(`Статус не сохранён: ${err.message}`);
  }
}

// Клик по свёрнутой ветке раскрывает её и снимает «решено»: раскрыть без смены статуса нельзя
document.addEventListener('click', e => {
  if (VIEW) return;
  const b = e.target.closest('button.resolve-btn');
  if (b) {
    changeStatus(+b.dataset.thread, 'resolved');
    return;
  }
  const folded = e.target.closest('.resolved');
  const holder = folded?.closest('[data-sent], [data-sent-file]');
  if (holder) changeStatus(+(holder.dataset.sent || holder.dataset.sentFile), 'open');
});

// Ответ в ветке берёт фрагмент из её первого комментария: выделять строки заново не нужно

document.addEventListener('click', e => {
  const b = e.target.closest('button.reply-btn');
  if (!b || ask.style.display === 'block') return;
  if (agentOff) {
    showToast(agentOff);
    return;
  }
  const t = talk.thread(+b.dataset.thread);
  picked = {...talk.select(t), thread: t.id, rows: []};
  // Комментарий агента показывается человеку как контекст, а в данные ответа не копируется:
  // агент находит его по id обсуждения
  if (t.author === 'agent') {
    picked.code = undefined;
    picked.context = t.text;
    openAsk(
      e.pageX,
      e.pageY + 8,
      `ответ на ${t.origin === 'agent_question' ? 'вопрос' : 'комментарий'} ${t.id} · ${where(picked)}`,
    );
    return;
  }
  openAsk(e.pageX, e.pageY + 8, `ответ в ветке #${t.id} · ${where(picked)}`);
});

async function send() {
  const text = ask.querySelector('textarea').value.trim();
  if (!picked || !text || agentOff) return;
  const p = picked;
  const {key, rootKey, payload} = talk.send({...p, text});
  if (p.thread) refresh(rootKey);
  else {
    const last = p.rows[p.rows.length - 1];
    drawThread(
      talk.thread(rootKey),
      below(last),
      below([...p.other.querySelectorAll('tbody tr')][p.all.indexOf(last)]),
    );
    drawPanel();
  }
  closeAsk();
  window.getSelection().removeAllRanges();
  // Сервер отвечает, когда --next напечатал фрагмент агенту, но не позже чем через 10 с: агент, занятый
  // ответом на прошлую пачку, получит фрагмент следующим вызовом, а слушает ли он, скажет alive
  try {
    const res = await post('note', {...payload, snapshot: D.head});
    refresh(talk.sent(key, res));
    if (!res.delivered) pollSoon();
  } catch (err) {
    refresh(talk.fail(key, err.message));
    showToast(`Комментарий не отправлен: ${err.message}`);
  }
}

ask.addEventListener('click', e => {
  if (e.target.dataset.a === 'send') send();
  if (e.target.dataset.a === 'cancel') closeAsk();
});
ask.addEventListener('keydown', e => {
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send();
  if (e.key === 'Escape') closeAsk();
});

// Сохранение страницы в HTML-файл для чтения: D.exported включает VIEW, и копия не ходит к серверу
async function exportHtml() {
  const data = {...D, exported: true, discussions: talk.snapshot()};
  data.files = D.files.map((f, i) => ({...f, open: document.getElementById(`f${i}`)?.open}));
  // Отрисованное build и drawPanel нарисуют заново при открытии копии: в файл идёт только каркас
  const doc = document.documentElement.cloneNode(true);
  for (const sel of ['#barhost', '#app', '.plist', '#toast']) doc.querySelector(sel).replaceChildren();
  doc.querySelector('#panel').hidden = true;
  for (const sel of ['#ask', '#ask-btn']) doc.querySelector(sel).removeAttribute('style');
  doc.querySelector('#data').textContent = JSON.stringify(data).replace(/<\//g, '<\\/');
  const name = `agent-diff-${D.repo.replace(/^.*[\\/]/, '')}-${D.head.slice(0, 10)}.html`;
  const html = `<!doctype html>\n${doc.outerHTML}`;
  // В окне Chrome --app= нет кнопки загрузок на тулбаре, и пузырь <a download> уезжает за левый край: диалог обходит его
  if (typeof window.showSaveFilePicker === 'function') {
    let handle;
    try {
      handle = await window.showSaveFilePicker({
        suggestedName: name,
        types: [{description: 'HTML', accept: {'text/html': ['.html']}}],
      });
    } catch (err) {
      if (err.name === 'AbortError') return;
    }
    if (handle) {
      try {
        const writable = await handle.createWritable();
        await writable.write(html);
        await writable.close();
        showToast(`Сохранено: ${handle.name}`);
      } catch (err) {
        showToast(`Не удалось сохранить: ${err.message}`);
      }
      return;
    }
  }
  const url = URL.createObjectURL(new Blob([html], {type: 'text/html'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  showToast(`Сохранено в загрузки: ${name}`);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// prev — блоки прежней отрисовки по ключу и раскрытость файлов по пути; без него раскрыто то, что велит аннотация
function build(prev) {
  const take = (i, role, note, open) => {
    const old = prev?.blocks.get(blockKey(i, role, note));
    if (old) {
      prev.blocks.delete(old.dataset.key);
      old.id = `f${i}`;
      return old;
    }
    // Файл с прежним патчем раскрыт, как был, а изменившийся раскрыт: в нём новое
    if (prev) {
      const was = prev.files.get(D.files[i].new || D.files[i].old);
      open = was && was.patch === D.files[i].patch ? was.open : true;
    } else if (D.files[i].open !== undefined) {
      open = D.files[i].open;
    }
    return fileBlock(i, role, note, open);
  };
  const app = document.getElementById('app');
  const total = D.files.reduce((s, f) => [s[0] + f.add, s[1] + f.del], [0, 0]);
  let h =
    `<h1>${esc(D.title)}</h1><div class="meta">${esc(D.repo)} · ${esc(D.range || `${D.old.slice(0, 10)}..${D.head.slice(0, 10)}`)}` +
    ` · файлов ${D.files.length}, +${total[0]} −${total[1]}` +
    (D.rules ? ` · правила: <code>${esc(D.rules)}</code>` : '') +
    `</div><div class="box" id="general" hidden></div>`;
  // Только проблемы: без них блока нет
  if (D.env?.length)
    h +=
      `<div class="box" id="env"><h3>${ic('⚠')} Окружение</h3><ul>` +
      D.env.map(e => `<li>${esc(e.problem)} — ${esc(e.impact)}</li>`).join('') +
      `</ul></div>`;
  const placed = new Set(A.groups.flatMap(g => g.files.map(x => x.file)));
  const unplaced = D.files.map((_f, i) => i).filter(i => !placed.has(i) && D.files[i].category in CATEGORY);
  h += `<div class="box"><h3>${ic('☰')} Порядок чтения</h3>${readingList(unplaced.length)}</div>`;
  app.innerHTML = h;
  queueCopies();

  const bar = document.createElement('div');
  bar.className = 'toolbar';
  bar.innerHTML =
    `<button data-a="panel" id="count-btn" aria-controls="panel" aria-expanded="${panelOpen}"></button>` +
    `<button data-a="open">🔽 Развернуть всё</button><button data-a="close">🔼 Свернуть всё</button>` +
    // Разбор ссылки не меняется, а рабочее дерево — да: заново разбирать есть что только его
    (D.live && !VIEW
      ? `<button data-a="reanalyze" title="Агент разберёт текущее рабочее дерево заново">🔄 Повторный анализ</button>` +
        `<span id="re-state"></span>`
      : '') +
    (VIEW
      ? ''
      : `<button data-a="save-html" title="Сохранить страницу в HTML-файл для чтения">💾 Сохранить HTML</button>`) +
    `<span class="legend muted">` +
    (VIEW ? '' : `<span style="background:var(--mine)">выделите строки — 💬 агенту</span>`) +
    (D.files.some(f => f.fresh?.length) ? `<span style="background:var(--fresh)">изменено</span>` : '') +
    `</span><span id="agent-state" hidden></span>` +
    (VIEW ? '' : `<span id="thinking" hidden></span>`);
  bar.addEventListener('click', e => {
    const a = e.target.dataset.a;
    if (a === 'reanalyze') reanalyze();
    else if (a === 'save-html') exportHtml();
    else if (a === 'panel') {
      // Кнопка с счётчиком обсуждений открывает панель на «Обсуждениях»
      if (!panelOpen) panelTab = 'talk';
      setPanel(!panelOpen);
    } else if (a)
      document.querySelectorAll('details.file').forEach(d => {
        d.open = a === 'open';
      });
  });
  document.getElementById('barhost').replaceChildren(bar);
  if (typeof ResizeObserver !== 'undefined') new ResizeObserver(setBarHeight).observe(bar);
  setBarHeight();
  drawRe();
  app.insertAdjacentHTML('beforeend', '<div class="box" id="out" hidden></div>');
  drawGeneral();
  drawOut();
  drawPanel();

  const numbers = fileToc.outline(A.groups);
  A.groups.forEach((g, k) => {
    if (numbers[k].theme) {
      const head = document.createElement('h2');
      head.className = 'theme';
      head.textContent = `${numbers[k].top}. ${numbers[k].theme}`;
      app.appendChild(head);
    }
    const sec = document.createElement('section');
    sec.id = `g${k}`;
    sec.innerHTML = `<h2>${numbers[k].label}. ${esc(g.title)}</h2>${g.description ? `<div class="summary">${md(g.description)}</div>` : ''}`;
    for (const x of g.files) sec.appendChild(take(x.file, x.role, x.note, x.role !== 'same'));
    app.appendChild(sec);
  });

  if (!unplaced.length) return;

  const mech = document.createElement('section');
  mech.id = 'mech';
  mech.innerHTML = '<h2>Механика — свёрнуто</h2>';
  for (const [key, title] of Object.entries(CATEGORY)) {
    const ids = unplaced.filter(i => D.files[i].category === key);
    if (!ids.length) continue;
    const h3 = document.createElement('h3');
    h3.id = `mech-${key}`;
    h3.textContent = `${title} (${ids.length})`;
    mech.appendChild(h3);
    for (const i of ids) mech.appendChild(take(i, null, null, false));
  }
  app.appendChild(mech);
}

// Блоки кода Markdown подсвечиваются после любой вставки в страницу: ветки и описания рисуются через innerHTML
// из многих мест, а перерисовка заменяет их целиком. Подсвеченный блок получает data-highlighted и повторно не берётся
let highlightQueued = false;
let hljs;
new MutationObserver(() => {
  if (highlightQueued || !document.querySelector('.md pre code:not([data-highlighted])')) return;
  highlightQueued = true;
  queueMicrotask(() => {
    highlightQueued = false;
    // hljs вшит в бандл diff2html и глобально не выставлен: берём его из экземпляра, как делает сам Diff2HtmlUI
    hljs ??= new Diff2HtmlUI(document.createElement('div'), '').hljs;
    if (hljs) markup.highlight(document, hljs);
  });
}).observe(document.body, {childList: true, subtree: true});

build();
if (!VIEW) {
  heartbeat();
  listen();
  // Закрытая вкладка прощается сразу; обновлённая снова шлёт alive при загрузке
  addEventListener('pagehide', () => post('bye', {tab: TAB}, {keepalive: true}).catch(() => {}));
  addEventListener('pageshow', e => {
    if (e.persisted) heartbeat();
  });
}
