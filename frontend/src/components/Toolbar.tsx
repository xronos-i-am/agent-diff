// Верхняя закреплённая панель управления: счётчик обсуждений, массовое сворачивание, повторный анализ и экспорт.
import {useEffect, useRef} from 'preact/hooks';
import type {ReplyState} from '../types.ts';
import {StatusEntry} from './ThreadView.tsx';

export interface ReaskState {
  state: ReplyState;
  analyzed: string | undefined;
  id?: number;
  err?: string;
}

export function setBarHeight(el?: HTMLElement | null) {
  const bar = el ?? document.querySelector<HTMLElement>('[data-toolbar]');
  if (bar) document.documentElement.style.setProperty('--bar-h', `${bar.offsetHeight}px`);
}

export interface ToolbarProps {
  view: boolean;
  hasLive: boolean;
  hasFresh: boolean;
  panelOpen: boolean;
  counts: {total: number; waiting: number};
  thinkingIds: number[];
  reask: ReaskState | null;
  agentOff: string | null;
  onTogglePanel: () => void;
  onExpandAll: () => void;
  onCollapseAll: () => void;
  onReanalyze: () => void;
  onSaveHtml: () => void;
}

const TOOLBAR_BTN_CLS = 'btn btn-sm text-base';

export function Toolbar({
  view,
  hasLive,
  hasFresh,
  panelOpen,
  counts,
  thinkingIds,
  reask,
  agentOff,
  onTogglePanel,
  onExpandAll,
  onCollapseAll,
  onReanalyze,
  onSaveHtml,
}: ToolbarProps) {
  const barRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar) return;
    setBarHeight(bar);
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => setBarHeight(bar));
    ro.observe(bar);
    return () => ro.disconnect();
  }, []);

  const thinkingParts: string[] = [];
  if (thinkingIds.length) thinkingParts.push(`думает над ${thinkingIds.map(id => `#${id}`).join(', ')}`);
  if (reask && reask.state === 'ok') thinkingParts.push('разбирает заново');

  return (
    <div id="barhost" class="sticky top-0 z-20">
      <div
        data-toolbar="1"
        class="bg-base-100 px-4 py-2 border-b border-base-content/15 flex gap-2 items-center flex-wrap"
        ref={barRef}
      >
        <button
          type="button"
          class={`${TOOLBAR_BTN_CLS}${panelOpen ? ' btn-active' : ''}`}
          data-a="panel"
          id="count-btn"
          aria-controls="panel"
          aria-expanded={panelOpen}
          title={view ? `Обсуждений: ${counts.total}` : `Обсуждений: ${counts.total}; ждут ответа: ${counts.waiting}`}
          onClick={onTogglePanel}
        >
          {view ? `💬 ${counts.total}` : `💬 ${counts.total} · ⏳ ${counts.waiting}`}
        </button>
        <button type="button" class={TOOLBAR_BTN_CLS} data-a="open" onClick={onExpandAll}>
          🔽 Развернуть всё
        </button>
        <button type="button" class={TOOLBAR_BTN_CLS} data-a="close" onClick={onCollapseAll}>
          🔼 Свернуть всё
        </button>
        {hasLive && !view && (
          <>
            <button
              type="button"
              class={TOOLBAR_BTN_CLS}
              data-a="reanalyze"
              hidden={Boolean(agentOff)}
              title="Агент разберёт текущее рабочее дерево заново"
              onClick={onReanalyze}
            >
              🔄 Повторный анализ
            </button>
            <span id="re-state" class="text-sm">
              {reask ? <StatusEntry state={reask.state} text="" id={reask.id} err={reask.err} view={view} /> : null}
            </span>
          </>
        )}
        {!view && (
          <button
            type="button"
            class={TOOLBAR_BTN_CLS}
            data-a="save-html"
            title="Сохранить страницу в HTML-файл для чтения"
            onClick={onSaveHtml}
          >
            💾 Сохранить HTML
          </button>
        )}
        <span class="flex flex-wrap gap-1.5 text-sm text-base-content/60">
          {!view && (
            <span class="inline-block px-1.5 rounded" style={{background: 'var(--mine)'}}>
              выделите строки — 💬 агенту
            </span>
          )}
          {hasFresh && (
            <span class="inline-block px-1.5 rounded" style={{background: 'var(--fresh)'}}>
              изменено
            </span>
          )}
        </span>
        <span id="agent-state" class="text-error font-semibold text-sm" hidden={!agentOff}>
          {agentOff || ''}
        </span>
        {!view && (
          <span
            id="thinking"
            class="ml-auto text-primary font-semibold text-sm inline-flex items-center gap-1.5"
            hidden={agentOff !== null || !thinkingParts.length}
          >
            <span class="loading loading-spinner loading-xs" /> Агент {thinkingParts.join(' и ')}
          </span>
        )}
      </div>
    </div>
  );
}
