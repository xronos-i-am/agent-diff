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
  const bar = el ?? document.querySelector<HTMLElement>('.toolbar');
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
    <div id="barhost">
      <div class="toolbar" ref={barRef}>
        <button
          type="button"
          data-a="panel"
          id="count-btn"
          aria-controls="panel"
          aria-expanded={panelOpen}
          title={view ? `Обсуждений: ${counts.total}` : `Обсуждений: ${counts.total}; ждут ответа: ${counts.waiting}`}
          onClick={onTogglePanel}
        >
          {view ? `💬 ${counts.total}` : `💬 ${counts.total} · ⏳ ${counts.waiting}`}
        </button>
        <button type="button" data-a="open" onClick={onExpandAll}>
          🔽 Развернуть всё
        </button>
        <button type="button" data-a="close" onClick={onCollapseAll}>
          🔼 Свернуть всё
        </button>
        {hasLive && !view && (
          <>
            <button
              type="button"
              data-a="reanalyze"
              hidden={Boolean(agentOff)}
              title="Агент разберёт текущее рабочее дерево заново"
              onClick={onReanalyze}
            >
              🔄 Повторный анализ
            </button>
            <span id="re-state">
              {reask ? <StatusEntry state={reask.state} text="" id={reask.id} err={reask.err} view={view} /> : null}
            </span>
          </>
        )}
        {!view && (
          <button
            type="button"
            data-a="save-html"
            title="Сохранить страницу в HTML-файл для чтения"
            onClick={onSaveHtml}
          >
            💾 Сохранить HTML
          </button>
        )}
        <span class="legend muted">
          {!view && <span style={{background: 'var(--mine)'}}>выделите строки — 💬 агенту</span>}
          {hasFresh && <span style={{background: 'var(--fresh)'}}>изменено</span>}
        </span>
        <span id="agent-state" hidden={!agentOff}>
          {agentOff || ''}
        </span>
        {!view && (
          <span id="thinking" hidden={agentOff !== null || !thinkingParts.length}>
            <span class="st spin" /> Агент {thinkingParts.join(' и ')}
          </span>
        )}
      </div>
    </div>
  );
}
