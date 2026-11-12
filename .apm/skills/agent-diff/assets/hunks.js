// Логика ханков страницы без DOM: build_page встраивает файл в page.html вместо заглушки, а тесты node импортируют его.
// Карта строк патча для поиска браузера по свёрнутым файлам (lineTargets).
// Раскрытие скрытых строк: страница держит патч файла ханками и дописывает в них контекст из f.lines.
// Текста новой версии хватает обеим сторонам: при --ignore-space-change строки вне ханков могут различаться отступом,
// но git и в контексте ханка показывает новый текст на обеих сторонах, и раскрытие ведёт себя так же.
// Флаг s: хвост заголовка — строка файла, и точка должна пройти одиночный \r в ней
const HUNK_HEAD = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/s;

function parsePatch(patch) {
  const head = [],
    hunks = [];
  for (const l of patch.split('\n')) {
    const m = l.match(HUNK_HEAD);
    if (m) hunks.push({o: +m[1], n: +m[3], tail: m[5], body: []});
    else if (hunks.length) {
      if (l) hunks[hunks.length - 1].body.push(l);
    } else head.push(l);
  }
  return {head, hunks};
}

const counts = h =>
  h.body.reduce((c, l) => [c[0] + (l[0] !== '+' && l[0] !== '\\'), c[1] + (l[0] !== '-' && l[0] !== '\\')], [0, 0]);

function printPatch(p) {
  return `${p.head
    .concat(
      p.hunks.flatMap(h => {
        const [co, cn] = counts(h);
        return [`@@ -${h.o},${co} +${h.n},${cn} @@${h.tail}`, ...h.body];
      }),
    )
    .join('\n')}\n`;
}

// Новый файл, удалённый и патч из двух diff --git целиком видны или не сводятся к одной паре версий
function expandable(f, p) {
  return (
    f.lines.length &&
    p.head.filter(l => l.startsWith('diff --git ')).length === 1 &&
    p.hunks.every(h => counts(h).every(c => c > 0))
  );
}

// Промежуток k — строки новой версии перед ханком k, а k = hunks.length — после последнего: [from, to]
function gap(p, total, k) {
  const prev = p.hunks[k - 1];
  const from = prev ? prev.n + counts(prev)[1] : 1;
  const to = k < p.hunks.length ? p.hunks[k].n - 1 : total;
  return [from, to];
}

function expand(f, k, dir, size) {
  const p = parsePatch(f.view);
  const [from, to] = gap(p, f.lines.length, k);
  const n = Math.min(size, to - from + 1);
  const ctx = (a, b) => f.lines.slice(a - 1, b).map(l => ` ${l}`);
  if (dir === 'down') p.hunks[k - 1].body.push(...ctx(from, from + n - 1));
  else {
    const h = p.hunks[k];
    h.body.unshift(...ctx(to - n + 1, to));
    h.o -= n;
    h.n -= n;
  }
  if (n === to - from + 1 && k > 0 && k < p.hunks.length) {
    p.hunks[k - 1].body.push(...p.hunks[k].body);
    p.hunks.splice(k, 1);
  }
  f.view = printPatch(p);
}

// Только для тестов node: на странице module нет
// Куда в диффе ведёт каждая строка патча (по номеру строки патча): шапка файла, заголовок ханка k, строка старой
// стороны (-) или новой (+ и контекст) с номером в файле. Поиск браузера находит строку патча, а страница по этой
// карте находит нарисованную строку диффа
function lineTargets(patch) {
  let o = 0,
    n = 0,
    hunk = -1;
  const out = [];
  for (const l of patch.split('\n')) {
    const m = l.match(HUNK_HEAD);
    const prev = out[out.length - 1] || {kind: 'head'};
    if (m) {
      hunk++;
      o = +m[1];
      n = +m[3];
      out.push({kind: 'hunk', hunk});
    } else if (hunk < 0) out.push({kind: 'head'});
    else if (l === '' || l[0] === '\\') out.push(prev);
    else if (l[0] === '-') out.push({kind: 'old', n: o++, hunk});
    else {
      if (l[0] !== '+') o++;
      out.push({kind: 'new', n: n++, hunk});
    }
  }
  return out;
}

if (typeof module !== 'undefined') module.exports = {parsePatch, printPatch, expandable, gap, expand, lineTargets};
