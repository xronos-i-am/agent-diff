// Схемы mermaid для страницы вычитки: библиотека с CDN из import map грузится лениво, при первой схеме.
// Серверной части нет, схема рисуется в браузере и заменяет свой блок кода.
import type {DiagramTheme} from './markup.ts';

interface MermaidApi {
  initialize(config: Record<string, unknown>): void;
  render(id: string, text: string): Promise<{svg: string}>;
}

// Тема запекается в цвета SVG, поэтому берётся при отрисовке, а не при загрузке страницы
export function diagramTheme(): DiagramTheme {
  return typeof matchMedia === 'function' && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'default';
}

let load: Promise<MermaidApi | null> | null = null;
let theme: DiagramTheme | null = null;
let seq = 0;

function initialize(api: MermaidApi, next: DiagramTheme): void {
  // strict: подписи не становятся HTML; suppressErrorRendering: v11 не дописывает служебный блок ошибки в body
  api.initialize({startOnLoad: false, securityLevel: 'strict', suppressErrorRendering: true, theme: next});
  theme = next;
}

function api(): Promise<MermaidApi | null> {
  load ??= import('mermaid').then(
    module => {
      initialize(module.default, diagramTheme());
      return module.default;
    },
    // Нет CDN — схемы остаются кодом молча, страница работает дальше
    () => null,
  );
  return load;
}

// SVG схемы или null, когда библиотека недоступна; ошибка разбора DSL отклоняет промис и её покажет markup.ts
export async function renderDiagram(source: string, next: DiagramTheme): Promise<string | null> {
  const mermaid = await api();
  if (!mermaid) return null;
  if (theme !== next) initialize(mermaid, next);
  seq += 1;
  const {svg} = await mermaid.render(`__ad-mermaid-${seq}`, source);
  return svg;
}
