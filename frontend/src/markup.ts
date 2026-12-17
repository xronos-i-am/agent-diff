// Markdown комментариев и ответов: рендер markdown-it и подсветка блоков кода.
import markdownit from 'markdown-it';

export interface MarkdownToken {
  type: string;
  nesting: number;
  map: [number, number] | null;
  attrGet(name: string): string | null;
  attrSet(name: string, value: string): void;
}

export type TokenRenderRule = (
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
      link_open?: TokenRenderRule;
      fence?: TokenRenderRule;
    };
    render?(tokens: MarkdownToken[], options: Record<string, unknown>, env: unknown): string;
  };
  disable(rules: string | string[]): this;
  render(src: string, env?: unknown): string;
  parse?(src: string, env: unknown): MarkdownToken[];
}

export const MD_CODE_PENDING = '[data-md] [data-md-code]:not([data-highlighted])';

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

export const MD_DIAGRAM_CODE = '[data-md] code.language-mermaid';

// Открывающие токены списков: их пункты вычитка разбивает на отдельные блоки
const LIST_OPEN: Record<string, 'ul' | 'ol'> = {bullet_list_open: 'ul', ordered_list_open: 'ol'};

export interface DiagramPreElement {
  tagName: string;
  isConnected: boolean;
  insertAdjacentHTML(position: string, html: string): void;
  remove(): void;
}

export interface DiagramCodeElement {
  className: string;
  textContent: string | null;
  parentElement: DiagramPreElement | null;
}

export interface DiagramRoot {
  querySelectorAll(selector: string): Iterable<DiagramCodeElement>;
}

// Схемы mermaid рисует в двух темах: тема запекается в цвета SVG, поэтому она часть ключа кэша
export type DiagramTheme = 'dark' | 'default';

// SVG схемы; null — рендерер недоступен (нет CDN), и блок молча остаётся кодом
export type DiagramRenderer = (source: string, theme: DiagramTheme) => Promise<string | null>;

export interface DiagramOptions {
  theme: DiagramTheme;
  onRendered?: () => void;
}

export interface MarkupApi {
  render(text: unknown): string;
  highlight(root: HljsRoot, hljs: HljsLike): void;
  diagrams(root: DiagramRoot, render: DiagramRenderer, opts: DiagramOptions): void;
  blocks(text: unknown): MarkupBlock[];
}

export const esc = (s: unknown): string =>
  String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c] || c);

// Сырой HTML не исполняется, голые URL становятся ссылками, одиночный перевод строки — <br>, как в чате;
// картинка — внешний запрос к чужому серверу, поэтому правило image выключено.
// Опасные схемы ссылок (javascript:, vbscript:, data:, file:) отсекает validateLink самой библиотеки.
export function createMarkup(factory: MarkdownItFactory = markdownit as unknown as MarkdownItFactory): MarkupApi {
  const md = factory({html: false, linkify: true, breaks: true}).disable('image');
  const openLink: TokenRenderRule =
    md.renderer.rules.link_open || ((tokens, i, options, _env, self) => self.renderToken(tokens, i, options));
  md.renderer.rules.link_open = (tokens, i, options, env, self) => {
    tokens[i].attrSet('rel', 'noopener noreferrer');
    return openLink(tokens, i, options, env, self);
  };
  const fence = md.renderer.rules.fence;
  if (fence) {
    md.renderer.rules.fence = (tokens, i, options, env, self) => {
      tokens[i].attrSet('data-md-code', '1');
      return fence(tokens, i, options, env, self);
    };
  }

  // Обёртка блока markdown: по ней страница узнаёт вычитку и комментарии
  const mdBlock = (html: string): string => `<div class="__ad-md" data-md="1">${html}</div>`;

  // Ошибка рендера: текст экранируется, переводы строк сохраняются
  const plain = (text: unknown): string =>
    `<div class="__ad-md" data-md="1" style="white-space:pre-wrap">${esc(text ?? '')}</div>`;

  // Диапазон токенов [from, to); без renderer.render блок остаётся пустым
  const renderRange = (tokens: MarkdownToken[], from: number, to: number): string =>
    md.renderer.render ? md.renderer.render(tokens.slice(from, to), md.options || {}, {}) : '';

  function render(text: unknown): string {
    try {
      return mdBlock(md.render(String(text ?? '')));
    } catch {
      return plain(text);
    }
  }

  // Подсвечивает блоки кода под root, у которых язык указан и известен hljs; автоопределения языка нет
  function highlight(root: HljsRoot, hljs: HljsLike): void {
    for (const code of root.querySelectorAll(MD_CODE_PENDING)) {
      const lang = /(?:^|\s)language-(\S+)/.exec(code.className)?.[1];
      if (!lang || !hljs.getLanguage(lang)) continue;
      try {
        hljs.highlightElement(code);
      } catch {
        // Блок остаётся без подсветки
      }
    }
  }

  // Схемы mermaid: только блоки markdown под root ([data-md]), чужие языки и обычный код не трогаются.
  // SVG кэшируется по теме и тексту схемы: живой режим перерисовывает файл на каждом обновлении рабочего
  // дерева, и без кэша схемы мигали бы. Рендерер приходит параметром, как hljs в highlight, и грузит
  // библиотеку сам — страница без схем её не тянет. Пока схемы нет в кэше, <pre> остаётся на месте, и после
  // отрисовки заменяется только он же живой: устаревшая перерисовка в отвязанный блок не пишет
  const diagramCache = new Map<string, string>();
  const processedDiagrams = new WeakSet<DiagramPreElement>();
  // Натуральная ширина из viewBox дублируется в --ad-mermaid-w: по ней превью держит схему в натуральную
  // ширину, а большая схема вписывается в колонку
  const diagramHtml = (svg: string): string => {
    const natural = Number.parseFloat(/viewBox="([^"]+)"/.exec(svg)?.[1].trim().split(/\s+/)[2] ?? '');
    const width = Number.isFinite(natural) ? ` style="--ad-mermaid-w:${natural}px"` : '';
    return `<div class="__ad-mermaid" data-mermaid="1"${width}>${svg}</div>`;
  };
  const diagramError = (text: string): string =>
    `<div class="__ad-mermaid-error" data-mermaid-error="1">${esc(`Схема не отрисована: ${text}`)}</div>`;
  // Вставка рядом с живым <pre>; отвязанный блок — устаревшая перерисовка, в неё не пишем
  const place = (pre: DiagramPreElement, position: string, html: string, drop: boolean): boolean => {
    if (!pre.isConnected) return false;
    pre.insertAdjacentHTML(position, html);
    if (drop) pre.remove();
    return true;
  };

  function diagrams(root: DiagramRoot, renderDiagram: DiagramRenderer, opts: DiagramOptions): void {
    for (const code of root.querySelectorAll(MD_DIAGRAM_CODE)) {
      const pre = code.parentElement;
      if (pre?.tagName !== 'PRE' || processedDiagrams.has(pre)) continue;
      processedDiagrams.add(pre);
      const source = code.textContent ?? '';
      const key = `${opts.theme}\n${source}`;
      const cached = diagramCache.get(key);
      if (cached !== undefined) {
        if (place(pre, 'beforebegin', diagramHtml(cached), true)) opts.onRendered?.();
        continue;
      }
      renderDiagram(source, opts.theme).then(
        svg => {
          if (svg === null || !place(pre, 'beforebegin', diagramHtml(svg), true)) return;
          diagramCache.set(key, svg);
          // Живой режим добавляет ключ на каждую правку схемы: старые SVG вытесняются, кэш не растёт бесконечно
          if (diagramCache.size > 64) {
            const oldest = diagramCache.keys().next().value;
            if (oldest !== undefined) diagramCache.delete(oldest);
          }
          opts.onRendered?.();
        },
        (err: unknown) => {
          if (!place(pre, 'afterend', diagramError(err instanceof Error ? err.message : String(err)), false)) return;
          opts.onRendered?.();
        },
      );
    }
  }

  // Пункты верхнеуровневого списка отдельными блоками: страница ставит каждый напротив его первой строки, иначе
  // весь список встаёт напротив первого пункта. Вложенные списки остаются внутри блока своего пункта.
  // null — у пункта нет map (список собран не markdown-it): тогда весь список остаётся одним блоком
  function listItemBlocks(tokens: MarkdownToken[], open: number, close: number): MarkupBlock[] | null {
    const items: Array<{index: number; map: [number, number]}> = [];
    let depth = tokens[open].nesting;
    for (let j = open + 1; j < close; j++) {
      const t = tokens[j];
      if (depth === 1 && t.type === 'list_item_open') {
        if (!t.map) return null;
        items.push({index: j, map: t.map});
      }
      depth += t.nesting;
    }
    if (!items.length) return null;
    const list = tokens[open];
    const parsed = Number.parseInt(list.attrGet('start') ?? '1', 10);
    const base = Number.isFinite(parsed) ? parsed : 1;
    return items.map((item, k) => {
      const rendered = renderRange(tokens, item.index, items[k + 1]?.index ?? close);
      const n = base + k;
      // Номер пункта из ol start: без него каждый блок нумеровался бы с единицы
      const tags = LIST_OPEN[list.type] === 'ol' ? [`<ol start="${n}">`, '</ol>'] : ['<ul>', '</ul>'];
      return {
        start: item.map[0] + 1,
        end: item.map[1],
        html: mdBlock(`${tags[0]}${rendered}${tags[1]}`),
      };
    });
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
          html: mdBlock(`<pre><code>${esc(lines.slice(0, skip).join('\n'))}</code></pre>`),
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
      if (LIST_OPEN[first.type]) {
        const items = listItemBlocks(tokens, from, i);
        if (items) {
          result.push(...items);
          return;
        }
      }
      result.push({
        start: first.map[0] + 1,
        end: first.map[1],
        html: mdBlock(renderRange(tokens, from, i + 1)),
      });
    });
    return result;
  }

  return {render, highlight, diagrams, blocks};
}
