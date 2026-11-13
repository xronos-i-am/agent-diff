// Markdown комментариев и ответов: рендер markdown-it и подсветка блоков кода. markdown-it приходит с CDN отдельным
// <script> раньше; build_page встраивает этот файл в page.html, на странице его имя — общий глобальный
// biome-ignore lint/correctness/noUnusedVariables: глобальное имя, его вызывает page.js в том же <script>
const createMarkup = (() => {
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);

  // markdownit — конструктор с CDN. Сырой HTML не исполняется, голые URL становятся ссылками,
  // одиночный перевод строки — <br>, как в чате; картинка — внешний запрос к чужому серверу, поэтому правило
  // image выключено. Опасные схемы ссылок (javascript:, vbscript:, data:, file:) отсекает validateLink самой библиотеки
  function createMarkup(markdownit) {
    const md = markdownit({html: false, linkify: true, breaks: true}).disable('image');
    const openLink =
      md.renderer.rules.link_open || ((tokens, i, options, _env, self) => self.renderToken(tokens, i, options));
    md.renderer.rules.link_open = (tokens, i, options, env, self) => {
      tokens[i].attrSet('rel', 'noopener noreferrer');
      return openLink(tokens, i, options, env, self);
    };

    // Ошибка рендера: текст экранируется, переводы строк сохраняются
    const plain = text => `<div class="md" style="white-space:pre-wrap">${esc(text ?? '')}</div>`;

    function render(text) {
      try {
        return `<div class="md">${md.render(String(text ?? ''))}</div>`;
      } catch {
        return plain(text);
      }
    }

    // Подсвечивает блоки кода под root, у которых язык указан и известен hljs; автоопределения языка нет
    function highlight(root, hljs) {
      for (const code of root.querySelectorAll('.md pre code:not([data-highlighted])')) {
        const lang = /(?:^|\s)language-(\S+)/.exec(code.className)?.[1];
        if (!lang || !hljs.getLanguage(lang)) continue;
        try {
          hljs.highlightElement(code);
        } catch {
          // Блок остаётся без подсветки
        }
      }
    }

    // Блоки верхнего уровня документа для вычитки: у каждого номера первой и последней строки исходника (с 1) из
    // token.map и своя разметка. Блок рендерится отдельно, а не весь документ разом: страница ставит его напротив
    // первой строки блока. Front matter (--- в начале файла) — не markdown: он показывается как код
    function blocks(text) {
      const lines = String(text ?? '').split('\n');
      const result = [];
      let skip = 0;
      if (lines[0] === '---') {
        const close = lines.indexOf('---', 1);
        if (close > 0) {
          skip = close + 1;
          result.push({
            start: 1,
            end: skip,
            html: `<div class="md"><pre><code>${esc(lines.slice(0, skip).join('\n'))}</code></pre></div>`,
          });
        }
      }
      // Строки front matter заменены пустыми: номера token.map остаются номерами исходника
      const body = [...lines.slice(0, skip).map(() => ''), ...lines.slice(skip)].join('\n');
      let tokens;
      try {
        tokens = md.parse(body, {});
      } catch {
        return [...result, {start: skip + 1, end: lines.length, html: plain(lines.slice(skip).join('\n'))}];
      }
      let from = null;
      let depth = 0;
      tokens.forEach((t, i) => {
        if (depth === 0) from = i;
        depth += t.nesting;
        if (depth !== 0) return;
        const first = tokens[from];
        if (!first.map) return;
        result.push({
          start: first.map[0] + 1,
          end: first.map[1],
          html: `<div class="md">${md.renderer.render(tokens.slice(from, i + 1), md.options, {})}</div>`,
        });
      });
      return result;
    }

    return {render, highlight, blocks};
  }

  // Только для тестов node: на странице module нет
  if (typeof module !== 'undefined') module.exports = {createMarkup};
  return createMarkup;
})();
