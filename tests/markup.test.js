// Markdown комментариев и ответов: что рендерится, что нет и чем кончается ошибка рендера.
const assert = require('node:assert/strict');
const {test} = require('node:test');
const markdownit = require('./vendor/markdown-it.min.js');
const {createMarkup} = require('../.apm/skills/agent-diff/assets/markup.js');

const {render, highlight} = createMarkup(markdownit);

test('блок кода несёт язык в классе, код внутри экранирован', () => {
  const html = render('```python\nprint("<b>")\n```');
  assert.match(html, /<pre><code class="language-python">/);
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
  assert.equal(render('a\n\nb').match(/<p>/g).length, 2);
});

test('голые URL становятся ссылками с rel noopener noreferrer', () => {
  const html = render('см. https://example.com/x и [док](https://example.org)');
  assert.equal(html.match(/<a [^>]*rel="noopener noreferrer"/g).length, 2);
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
    '<div class="md" style="white-space:pre-wrap">&lt;b&gt;a&lt;/b&gt; &amp; &quot;q&quot;</div>',
  );
});

test('подсвечиваются только блоки с известным языком', () => {
  const mk = className => ({className, attrs: {}, hasAttribute: () => false});
  const blocks = [mk('language-js'), mk('language-nope'), mk('')];
  const done = [];
  const hljs = {getLanguage: l => (l === 'js' ? {} : undefined), highlightElement: el => done.push(el)};
  highlight({querySelectorAll: () => blocks}, hljs);
  assert.deepEqual(done, [blocks[0]]);
});

test('без markdown-it (CDN не загрузился) текст экранируется, страница не падает', () => {
  const offline = createMarkup(undefined);
  assert.match(offline.render('<b>x</b>'), /&lt;b&gt;x&lt;\/b&gt;/);
});
