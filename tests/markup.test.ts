// Markdown комментариев и ответов: что рендерится, что нет и чем кончается ошибка рендера.
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {createMarkup, type HljsCodeElement} from '../frontend/src/markup.ts';

const {render, highlight, blocks} = createMarkup();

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
  assert.deepEqual(found, [
    [1, 1],
    [3, 4],
    [6, 8],
    [9, 11],
  ]);
  const [h, p, ul, code] = blocks(text);
  assert.match(h.html, /<h1>Заголовок<\/h1>/);
  assert.match(p.html, /абзац<br>\nвторая строка/);
  assert.match(ul.html, /<ul>[\s\S]*<li>б<\/li>/);
  assert.match(code.html, /language-js/);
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
