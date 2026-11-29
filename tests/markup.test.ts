// Markdown комментариев и ответов: что рендерится, что нет и чем кончается ошибка рендера.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
  createMarkup,
  type DiagramCodeElement,
  type DiagramPreElement,
  type HljsCodeElement,
  type MarkdownItLike,
  type MarkdownToken,
} from '../frontend/src/markup.ts';

const {render, highlight, blocks} = createMarkup();

const tick = () => new Promise(resolve => setTimeout(resolve, 0));

class FakePre implements DiagramPreElement {
  tagName = 'PRE';
  isConnected = true;
  inserted: Array<{position: string; html: string}> = [];
  removed = false;
  insertAdjacentHTML(position: string, html: string) {
    this.inserted.push({position, html});
  }
  remove() {
    this.removed = true;
  }
}

const fakeCode = (
  source: string,
  pre: DiagramPreElement | null,
  className = 'language-mermaid',
  inMarkdown = true,
): DiagramCodeElement & {inMarkdown: boolean} => ({
  className,
  textContent: source,
  parentElement: pre,
  inMarkdown,
});

// Как браузер по селектору: нужен и предок data-md (комментарий — не вычитка), и язык mermaid
const MATCHES = /\[data-md\][^,]*code\.language-mermaid/;

const fakeRoot = (
  codes: Array<DiagramCodeElement & {inMarkdown: boolean}>,
  seen: string[] = [],
): {querySelectorAll(selector: string): DiagramCodeElement[]} => ({
  querySelectorAll: (selector: string) => {
    seen.push(selector);
    return codes.filter(
      code => MATCHES.test(selector) && code.inMarkdown && code.className.split(/\s+/).includes('language-mermaid'),
    );
  },
});

test('блок кода несёт язык в классе, код внутри экранирован', () => {
  const html = render('```python\nprint("<b>")\n```');
  assert.match(html, /<pre><code data-md-code="1" class="language-python">/);
  assert.match(html, /&lt;b&gt;/);
  assert.doesNotMatch(html, /<b>/);
});

test('списки, таблицы, выделение, цитаты и заголовки', () => {
  assert.match(render('- a\n  - b'), /<ul>[\s\S]*<ul>/);
  assert.match(render('| a | b |\n|---|---|\n| 1 | 2 |'), /<table>/);
  assert.match(render('**ж** *к* ~~з~~'), /<strong>ж<\/strong> <em>к<\/em> <s>з<\/s>/);
  assert.match(render('> цитата'), /<blockquote>/);
  assert.match(render('# заголовок'), /<h1>/);
  assert.match(render('`код`'), /<code>код<\/code>/);
});

test('одиночный перевод строки — <br>, пустая строка — абзац', () => {
  assert.match(render('a\nb'), /a<br>\nb/);
  assert.equal(render('a\n\nb').match(/<p>/g)?.length, 2);
});

test('голые URL становятся ссылками с rel noopener noreferrer', () => {
  const html = render('см. https://example.com/x и [док](https://example.org)');
  assert.equal(html.match(/<a [^>]*rel="noopener noreferrer"/g)?.length, 2);
  assert.match(html, /href="https:\/\/example\.com\/x"/);
});

test('опасные схемы ссылок не пропускаются', () => {
  for (const url of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', 'vbscript:x', 'data:text/html,x']) {
    assert.doesNotMatch(render(`[x](${url})`), /<a /, url);
  }
});

test('сырой HTML показывается текстом, а не исполняется', () => {
  const html = render('<script>alert(1)</script> <img src=x onerror=alert(1)>');
  assert.doesNotMatch(html, /<script|<img/);
  assert.match(html, /&lt;script&gt;/);
});

test('картинка не грузится: тега img нет', () => {
  assert.doesNotMatch(render('![alt](https://example.com/a.png)'), /<img/);
});

test('ошибка рендера даёт экранированный текст', () => {
  const broken = createMarkup(() => ({
    disable() {
      return this;
    },
    renderer: {rules: {}},
    render() {
      throw new Error('boom');
    },
  }));
  assert.equal(
    broken.render('<b>a</b> & "q"'),
    '<div class="__ad-md" data-md="1" style="white-space:pre-wrap">&lt;b&gt;a&lt;/b&gt; &amp; &quot;q&quot;</div>',
  );
});

test('подсвечиваются только блоки с известным языком', () => {
  const mk = (className: string): HljsCodeElement => ({className});
  const nodes = [mk('language-js'), mk('language-nope'), mk('')];
  const done: HljsCodeElement[] = [];
  const hljs = {
    getLanguage: (l: string) => (l === 'js' ? {} : undefined),
    highlightElement: (el: HljsCodeElement) => done.push(el),
  };
  highlight({querySelectorAll: () => nodes}, hljs);
  assert.deepEqual(done, [nodes[0]]);
});

test('blocks: блок несёт строки исходника с 1 и свою разметку', () => {
  const text = '# Заголовок\n\nабзац\nвторая строка\n\n- а\n- б\n\n```js\nx\n```\n';
  const found = blocks(text).map(b => [b.start, b.end]);
  // Пункт списка — свой блок: иначе второй пункт встаёт напротив строки первого
  assert.deepEqual(found, [
    [1, 1],
    [3, 4],
    [6, 6],
    [7, 8],
    [9, 11],
  ]);
  const [h, p, first, second, code] = blocks(text);
  assert.match(h.html, /<h1>Заголовок<\/h1>/);
  assert.match(p.html, /абзац<br>\nвторая строка/);
  assert.match(first.html, /<ul><li>а<\/li>\s*<\/ul>/);
  assert.match(second.html, /<ul><li>б<\/li>\s*<\/ul>/);
  assert.match(code.html, /language-js/);
});

test('blocks: нумерованный пункт помнит свой номер через ol start', () => {
  const found = blocks('3. три\n4. четыре\n5. пять\n');
  assert.deepEqual(
    found.map(b => [b.start, b.end]),
    [
      [1, 1],
      [2, 2],
      [3, 3],
    ],
  );
  assert.deepEqual(
    found.map(b => /<ol start="(\d)">/.exec(b.html)?.[1]),
    ['3', '4', '5'],
  );
  // Номер ставится и первому пункту: иначе каждый блок начинал бы нумерацию с единицы
  const plain = blocks('1. один\n2. два\n');
  assert.deepEqual(
    plain.map(b => /<ol start="(\d)">/.exec(b.html)?.[1]),
    ['1', '2'],
  );
});

test('blocks: вложенный список остаётся внутри блока своего пункта', () => {
  const found = blocks('- а\n  - вложенный\n- б\n');
  assert.deepEqual(
    found.map(b => [b.start, b.end]),
    [
      [1, 2],
      [3, 3],
    ],
  );
  assert.match(found[0].html, /<li>а\s*<ul>\s*<li>вложенный<\/li>\s*<\/ul>\s*<\/li>/);
  assert.match(found[1].html, /<ul><li>б<\/li>\s*<\/ul>/);
});

test('blocks: если у пункта нет map, весь список остаётся одним блоком', () => {
  const tok = (type: string, nesting: number, map: [number, number] | null): MarkdownToken => ({
    type,
    nesting,
    map,
    attrGet: () => null,
    attrSet: () => {},
  });
  const tokens = [
    tok('bullet_list_open', 1, [0, 2]),
    tok('list_item_open', 1, null),
    tok('inline', 0, null),
    tok('list_item_close', -1, null),
    tok('bullet_list_close', -1, null),
  ];
  const fake = {
    options: {},
    renderer: {rules: {}, render: () => 'весь список'},
    disable() {
      return this;
    },
    parse: () => tokens,
    render: () => '',
  } as unknown as MarkdownItLike;
  const found = createMarkup(() => fake).blocks('- а\n- б\n');
  assert.deepEqual(
    found.map(b => [b.start, b.end]),
    [[1, 2]],
  );
  assert.equal(found[0].html, '<div class="__ad-md" data-md="1">весь список</div>');
});

test('blocks: front matter — код, а номера строк после него остаются номерами исходника', () => {
  const found = blocks('---\nname: x\n---\n\nтекст\n');
  assert.deepEqual(
    found.map(b => [b.start, b.end]),
    [
      [1, 3],
      [5, 5],
    ],
  );
  assert.match(found[0].html, /<pre><code>---\nname: x\n---<\/code><\/pre>/);
  assert.doesNotMatch(found[0].html, /<h2>|<hr>/);
});

test('blocks: сырой HTML не исполняется, пустой текст — без блоков', () => {
  assert.doesNotMatch(blocks('<script>x</script>')[0].html, /<script>/);
  assert.deepEqual(blocks(''), []);
});

test('diagrams: успешный рендер заменяет <pre> на SVG в обёртке', async () => {
  const {diagrams} = createMarkup();
  const pre = new FakePre();
  const seen: string[] = [];
  let rendered = 0;
  diagrams(
    fakeRoot([fakeCode('graph TD; A-->B', pre)], seen),
    async () => {
      rendered += 1;
      return '<svg id="d1" viewBox="0 0 752 1519"></svg>';
    },
    {theme: 'default'},
  );
  assert.equal(seen[0], '[data-md] code.language-mermaid');
  await tick();
  assert.equal(rendered, 1);
  assert.equal(pre.inserted.length, 1);
  assert.equal(pre.inserted[0].position, 'beforebegin');
  // Натуральная ширина из viewBox уходит в обёртку: по ней CSS держит предел сжатия схемы
  assert.match(
    pre.inserted[0].html,
    /^<div class="__ad-mermaid" data-mermaid="1" style="--ad-mermaid-w:752px"><svg id="d1" viewBox="0 0 752 1519"><\/svg><\/div>$/,
  );
  assert.equal(pre.removed, true);
});

test('diagrams: ошибка разбора оставляет <pre> и добавляет текст ошибки под ним', async () => {
  const {diagrams} = createMarkup();
  const pre = new FakePre();
  let aligned = 0;
  diagrams(
    fakeRoot([fakeCode('graph TD; A-->', pre)]),
    async () => {
      throw new Error('Parse error on line 1');
    },
    {theme: 'default', onRendered: () => (aligned += 1)},
  );
  await tick();
  assert.equal(pre.removed, false);
  assert.equal(pre.inserted.length, 1);
  assert.equal(pre.inserted[0].position, 'afterend');
  assert.match(pre.inserted[0].html, /data-mermaid-error="1"/);
  assert.match(pre.inserted[0].html, /Схема не отрисована: Parse error on line 1/);
  assert.equal(aligned, 1);
});

test('diagrams: селектор берёт только mermaid внутри markdown вычитки', async () => {
  const {diagrams} = createMarkup();
  let rendered = 0;
  const seen: string[] = [];
  const inline = new FakePre();
  inline.tagName = 'DIV';
  diagrams(
    fakeRoot(
      [
        fakeCode('const a = 1', new FakePre(), 'language-js'),
        fakeCode('просто текст', new FakePre(), ''),
        fakeCode('graph TD', inline),
        fakeCode('без родителя', null),
        // Блок mermaid в markdown комментария — не вычитка: его не выбирает [data-md]-селектор
        fakeCode('graph TD', new FakePre(), 'language-mermaid', false),
      ],
      seen,
    ),
    async () => {
      rendered += 1;
      return '<svg></svg>';
    },
    {theme: 'default'},
  );
  await tick();
  assert.equal(rendered, 0);
  assert.match(seen[0], /\[data-md\][^,]*code\.language-mermaid/);
});

test('diagrams: кэш по теме и тексту схемы заменяет <pre> без повторного рендера', async () => {
  const {diagrams} = createMarkup();
  let rendered = 0;
  const renderer = async () => {
    rendered += 1;
    return '<svg id="cached"></svg>';
  };
  const first = new FakePre();
  diagrams(fakeRoot([fakeCode('graph TD; A-->B', first)]), renderer, {theme: 'default'});
  await tick();
  assert.equal(rendered, 1);
  // Прошлая тема — другой ключ: кэш от неё не спасает
  const other = new FakePre();
  diagrams(fakeRoot([fakeCode('graph TD; A-->B', other)]), renderer, {theme: 'dark'});
  await tick();
  assert.equal(rendered, 2);
  // Та же тема и текст — SVG из кэша встаёт синхронно, без ожидания промиса
  const second = new FakePre();
  diagrams(fakeRoot([fakeCode('graph TD; A-->B', second)]), renderer, {theme: 'default'});
  assert.equal(rendered, 2);
  assert.equal(second.removed, true);
  assert.match(second.inserted[0].html, /<svg id="cached"><\/svg>/);
});

test('diagrams: недоступный CDN (рендерер вернул null) оставляет <pre> без сообщения', async () => {
  const {diagrams} = createMarkup();
  const pre = new FakePre();
  diagrams(fakeRoot([fakeCode('graph TD', pre)]), async () => null, {theme: 'default'});
  await tick();
  assert.equal(pre.removed, false);
  assert.equal(pre.inserted.length, 0);
});

test('diagrams: результат устаревшей перерисовки в отвязанный блок не пишется', async () => {
  const {diagrams} = createMarkup();
  const pre = new FakePre();
  pre.isConnected = false;
  diagrams(fakeRoot([fakeCode('graph TD', pre)]), async () => '<svg></svg>', {theme: 'default'});
  await tick();
  assert.equal(pre.inserted.length, 0);
  assert.equal(pre.removed, false);
});
