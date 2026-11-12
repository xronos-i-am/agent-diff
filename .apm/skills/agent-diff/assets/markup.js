// Markdown комментариев и ответов: рендер markdown-it и подсветка блоков кода. markdown-it приходит с CDN отдельным
// <script> раньше; build_page встраивает этот файл в page.html, на странице его имя — общий глобальный
// biome-ignore lint/correctness/noUnusedVariables: глобальное имя, его вызывает page.js в том же <script>
const createMarkup = (() => {
  const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);

  // markdownit — конструктор с CDN; не загрузился (нет сети) — текст показывается экранированным. Сырой HTML не исполняется, голые URL становятся ссылками,
  // одиночный перевод строки — <br>, как в чате; картинка тянет внешний запрос и ломает офлайн-режим, поэтому правило
  // image выключено. Опасные схемы ссылок (javascript:, vbscript:, data:, file:) отсекает validateLink самой библиотеки
  function createMarkup(markdownit) {
    const md = markdownit?.({html: false, linkify: true, breaks: true}).disable('image');
    if (md) {
      const openLink =
        md.renderer.rules.link_open || ((tokens, i, options, _env, self) => self.renderToken(tokens, i, options));
      md.renderer.rules.link_open = (tokens, i, options, env, self) => {
        tokens[i].attrSet('rel', 'noopener noreferrer');
        return openLink(tokens, i, options, env, self);
      };
    }

    // Нет markdown-it или ошибка рендера: текст экранируется, переводы строк сохраняются
    const plain = text => `<div class="md" style="white-space:pre-wrap">${esc(text ?? '')}</div>`;

    function render(text) {
      if (!md) return plain(text);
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

    return {render, highlight};
  }

  // Только для тестов node: на странице module нет
  if (typeof module !== 'undefined') module.exports = {createMarkup};
  return createMarkup;
})();
