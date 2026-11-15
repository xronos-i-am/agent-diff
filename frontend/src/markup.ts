// Markdown комментариев и ответов: рендер markdown-it и подсветка блоков кода.
import markdownit from 'markdown-it';

export interface MarkdownToken {
  nesting: number;
  map: [number, number] | null;
  attrSet(name: string, value: string): void;
}

export type LinkOpenRule = (
  tokens: MarkdownToken[],
  idx: number,
  options: Record<string, unknown>,
  env: unknown,
  self: {renderToken(tokens: MarkdownToken[], idx: number, options: Record<string, unknown>): string},
) => string;

export interface MarkdownItLike {
  options?: Record<string, unknown>;
  renderer: {
    rules: {
      link_open?: LinkOpenRule;
    };
    render?(tokens: MarkdownToken[], options: Record<string, unknown>, env: unknown): string;
  };
  disable(rules: string | string[]): this;
  render(src: string, env?: unknown): string;
  parse?(src: string, env: unknown): MarkdownToken[];
}

export type MarkdownItFactory = (options: {html: boolean; linkify: boolean; breaks: boolean}) => MarkdownItLike;

export interface HljsCodeElement {
  className: string;
}

export interface HljsRoot {
  querySelectorAll(selector: string): Iterable<HljsCodeElement>;
}

export interface HljsLike {
  getLanguage(lang: string): unknown;
  highlightElement(code: HljsCodeElement): void;
}

export interface MarkupBlock {
  start: number;
  end: number;
  html: string;
}

export interface MarkupApi {
  render(text: unknown): string;
  highlight(root: HljsRoot, hljs: HljsLike): void;
  blocks(text: unknown): MarkupBlock[];
}

export const esc = (s: unknown): string =>
  String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c] || c);

// Сырой HTML не исполняется, голые URL становятся ссылками, одиночный перевод строки — <br>, как в чате;
// картинка — внешний запрос к чужому серверу, поэтому правило image выключено.
// Опасные схемы ссылок (javascript:, vbscript:, data:, file:) отсекает validateLink самой библиотеки.
export function createMarkup(factory: MarkdownItFactory = markdownit as unknown as MarkdownItFactory): MarkupApi {
  const md = factory({html: false, linkify: true, breaks: true}).disable('image');
  const openLink: LinkOpenRule =
    md.renderer.rules.link_open || ((tokens, i, options, _env, self) => self.renderToken(tokens, i, options));
  md.renderer.rules.link_open = (tokens, i, options, env, self) => {
    tokens[i].attrSet('rel', 'noopener noreferrer');
    return openLink(tokens, i, options, env, self);
  };

  // Ошибка рендера: текст экранируется, переводы строк сохраняются
  const plain = (text: unknown): string => `<div class="md" style="white-space:pre-wrap">${esc(text ?? '')}</div>`;

  function render(text: unknown): string {
    try {
      return `<div class="md">${md.render(String(text ?? ''))}</div>`;
    } catch {
      return plain(text);
    }
  }

  // Подсвечивает блоки кода под root, у которых язык указан и известен hljs; автоопределения языка нет
  function highlight(root: HljsRoot, hljs: HljsLike): void {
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
  function blocks(text: unknown): MarkupBlock[] {
    const lines = String(text ?? '').split('\n');
    const result: MarkupBlock[] = [];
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
    let tokens: MarkdownToken[];
    try {
      if (!md.parse) throw new Error('parse unavailable');
      tokens = md.parse(body, {});
    } catch {
      return [...result, {start: skip + 1, end: lines.length, html: plain(lines.slice(skip).join('\n'))}];
    }
    let from = 0;
    let depth = 0;
    tokens.forEach((t, i) => {
      if (depth === 0) from = i;
      depth += t.nesting;
      if (depth !== 0) return;
      const first = tokens[from];
      if (!first.map) return;
      const rendered = md.renderer.render ? md.renderer.render(tokens.slice(from, i + 1), md.options || {}, {}) : '';
      result.push({
        start: first.map[0] + 1,
        end: first.map[1],
        html: `<div class="md">${rendered}</div>`,
      });
    });
    return result;
  }

  return {render, highlight, blocks};
}
