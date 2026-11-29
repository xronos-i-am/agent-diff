// Верхняя закреплённая панель управления: счётчик тредов, массовое сворачивание, повторный анализ и экспорт.
import {Fragment} from 'preact';
import {useEffect, useRef} from 'preact/hooks';
import type {ReaskState} from '../talk.ts';
import {StatusEntry} from './ThreadView.tsx';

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
  // Непрочитанные сообщения агента: счётчик живёт и после того, как агент закончил думать
  unreadCount: number;
  thinkingIds: number[];
  reask: ReaskState | null;
  agentOff: string | null;
  // Разбор по PR/MR: кнопка сама перечитывает открытые обсуждения через сервер
  canRefreshThreads: boolean;
  refreshingThreads: boolean;
  // Адрес формы фидбека из данных страницы: в экспорте кнопка — ссылка на неё
  feedback?: string;
  // Репозиторий скилла: рядом с фидбеком стоит кнопка-ссылка на него
  repo?: string;
  onTogglePanel: () => void;
  onExpandAll: () => void;
  onCollapseAll: () => void;
  onReanalyze: () => void;
  onRefreshThreads: () => void;
  onSaveHtml: () => void;
  onFeedback: (anchorEl: HTMLElement) => void;
  // Клик по номеру в строке «Агент думает над #N» ведёт к сообщению, как ссылка из панели тредов
  onOpenThinking: (message: number) => void;
}

const TOOLBAR_BTN_CLS = 'btn btn-sm text-base shrink-0 whitespace-nowrap';
const FEEDBACK_TITLE = 'Претензия или пожелание о работе скилла agent-diff';
const REPO_TITLE = 'Репозиторий agent-diff на GitHub';
// Кнопки в стиле GitHub Primer: зелёная New issue и серая квадратная со значком репозитория
const GITHUB_FOCUS_CLS = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#0969da]';
const FEEDBACK_BTN_CLS =
  'h-8 shrink-0 inline-flex items-center rounded-md border border-[rgba(31,35,40,0.15)] bg-[#1f883d] px-4 text-sm font-medium text-white whitespace-nowrap cursor-pointer hover:bg-[#1a7f37] dark:border-[rgba(240,246,252,0.1)] dark:bg-[#238636] dark:hover:bg-[#2ea043]';
const REPO_BTN_CLS =
  'h-8 w-8 shrink-0 inline-flex items-center justify-center rounded-md border border-[#d0d7de] bg-[#f6f8fa] text-[#24292f] cursor-pointer hover:bg-[#f3f4f6] dark:border-[#30363d] dark:bg-[#21262d] dark:text-[#c9d1d9] dark:hover:bg-[#30363d]';

// Значок GitHub рисуется в самой странице: внешних картинок у неё нет
function GitHubIcon() {
  return (
    <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" fill="currentColor" class="inline-block">
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.012 8.012 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
    </svg>
  );
}

export function Toolbar({
  view,
  hasLive,
  hasFresh,
  panelOpen,
  counts,
  unreadCount,
  thinkingIds,
  reask,
  agentOff,
  canRefreshThreads,
  refreshingThreads,
  feedback,
  repo,
  onTogglePanel,
  onExpandAll,
  onCollapseAll,
  onReanalyze,
  onRefreshThreads,
  onSaveHtml,
  onFeedback,
  onOpenThinking,
}: ToolbarProps) {
  const barRef = useRef<HTMLDivElement>(null);
  const confirmRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar) return;
    setBarHeight(bar);
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => setBarHeight(bar));
    ro.observe(bar);
    return () => ro.disconnect();
  }, []);

  // Повторный анализ необратимо уносит прежние аннотации и переписку: сначала спрашиваем подтверждение
  const confirmReanalyze = () => {
    confirmRef.current?.close();
    onReanalyze();
  };

  const reasking = Boolean(reask && reask.state === 'ok');
  const hasThinking = thinkingIds.length > 0;
  const showThinking = !view && agentOff === null && (hasThinking || reasking);
  const counterText = view ? `💬 ${counts.total}` : `💬 ${counts.total} · ⏳ ${counts.waiting}`;
  const counterTitle = view
    ? `Тредов: ${counts.total}`
    : `Тредов: ${counts.total}; ждут ответа: ${counts.waiting}; непрочитанных сообщений агента: ${unreadCount}`;

  return (
    <div id="barhost" class="sticky top-0 z-20">
      <div
        data-toolbar="1"
        class="bg-base-100 px-4 py-2 border-b border-base-content/15 flex gap-2 items-center flex-nowrap overflow-hidden"
        ref={barRef}
      >
        {/* Счётчики тредов, ожидающих и непрочитанных — одна кнопка: это числа об одном и том же разговоре */}
        <button
          type="button"
          class={`${TOOLBAR_BTN_CLS}${panelOpen ? ' btn-active' : ''}`}
          data-a="panel"
          id="count-btn"
          aria-controls="panel"
          aria-expanded={panelOpen}
          title={counterTitle}
          onClick={onTogglePanel}
        >
          {counterText}
          {!view && (
            <span data-unread={unreadCount}>
              {' · ✉ '}
              {unreadCount}
            </span>
          )}
        </button>
        <button type="button" class={TOOLBAR_BTN_CLS} data-a="open" onClick={onExpandAll}>
          🔽 Развернуть всё
        </button>
        <button type="button" class={TOOLBAR_BTN_CLS} data-a="close" onClick={onCollapseAll}>
          🔼 Свернуть всё
        </button>
        {canRefreshThreads && !view && (
          <button
            type="button"
            class={`${TOOLBAR_BTN_CLS} gap-1.5`}
            data-a="refresh-threads"
            data-loading={refreshingThreads ? '1' : undefined}
            disabled={refreshingThreads}
            title="Перечитать открытые обсуждения PR/MR прямо через GitHub или GitLab, без агента"
            onClick={onRefreshThreads}
          >
            {refreshingThreads ? (
              <span class="loading loading-spinner loading-xs" />
            ) : (
              <span aria-hidden="true">🔄</span>
            )}{' '}
            Обсуждения PR/MR
          </button>
        )}
        {hasLive && !view && (
          <>
            <button
              type="button"
              class={TOOLBAR_BTN_CLS}
              data-a="reanalyze"
              hidden={Boolean(agentOff)}
              title="Агент разберёт текущее рабочее дерево заново и запишет аннотацию с нуля, очистив прежние"
              onClick={() => confirmRef.current?.showModal()}
            >
              🔄 Повторный анализ
            </button>
            <dialog ref={confirmRef} class="modal" data-a="reanalyze-confirm">
              <div class="modal-box">
                <h3 class="text-lg font-bold">Очистить страницу и разобрать заново?</h3>
                <p class="py-3 text-sm">
                  Прежние аннотации исчезнут: summary, описания групп, комментарии к строкам, вопросы агента, все треды
                  и ответы — вместе с пометками «решено». Агент запишет аннотацию заново с нуля.
                </p>
                <div class="modal-action">
                  <button type="button" class="btn btn-sm" onClick={() => confirmRef.current?.close()}>
                    Отмена
                  </button>
                  <button type="button" class="btn btn-sm btn-error" onClick={confirmReanalyze}>
                    Очистить и разобрать заново
                  </button>
                </div>
              </div>
              <form method="dialog" class="modal-backdrop">
                <button type="submit">закрыть</button>
              </form>
            </dialog>
            <span id="re-state" class="text-sm shrink-0 whitespace-nowrap">
              {reask ? <StatusEntry state={reask.state} text="" id={reask.id} err={reask.err} view={view} /> : null}
            </span>
          </>
        )}
        {!view && (
          <button
            type="button"
            class={TOOLBAR_BTN_CLS}
            data-a="save-html"
            title="Сохранить страницу в HTML-файл для чтения с сетью"
            onClick={onSaveHtml}
          >
            💾 Сохранить HTML
          </button>
        )}
        <span class="flex flex-nowrap gap-1.5 text-sm text-base-content/60 flex-1 min-w-0 overflow-hidden whitespace-nowrap">
          {!view && (
            <span class="inline-block px-1.5 rounded truncate min-w-0" style={{background: 'var(--mine)'}}>
              выделите строки — 💬 агенту
            </span>
          )}
          {hasFresh && (
            <span class="inline-block px-1.5 rounded truncate min-w-0" style={{background: 'var(--fresh)'}}>
              изменено
            </span>
          )}
        </span>
        <span id="agent-state" class="text-error font-semibold text-sm min-w-0 truncate" hidden={!agentOff}>
          {agentOff || ''}
        </span>
        {(Boolean(feedback) || Boolean(repo) || !view) && (
          <div
            class="ml-auto flex items-center gap-2 flex-nowrap justify-end min-w-0 shrink"
            hidden={!showThinking && !feedback && !repo}
          >
            {!view && (
              <span
                id="thinking"
                class="text-primary font-semibold text-sm inline-flex items-center gap-1.5 shrink-0 max-w-full overflow-hidden whitespace-nowrap"
                hidden={!showThinking}
              >
                <span class="loading loading-spinner loading-xs shrink-0" />
                <span class="truncate">
                  Агент{' '}
                  {hasThinking && (
                    <>
                      думает над{' '}
                      {thinkingIds.map((id, at) => (
                        <Fragment key={id}>
                          {at > 0 ? ', ' : null}
                          <button
                            type="button"
                            class="link font-mono border-0 bg-transparent p-0"
                            data-thinking-id={id}
                            title={`перейти к сообщению #${id}`}
                            onClick={() => onOpenThinking(id)}
                          >
                            #{id}
                          </button>
                        </Fragment>
                      ))}
                    </>
                  )}
                  {hasThinking && reasking ? ' и ' : null}
                  {reasking ? 'разбирает заново' : null}
                </span>
              </span>
            )}
            {feedback &&
              (view ? (
                <a
                  class={`${FEEDBACK_BTN_CLS} ${GITHUB_FOCUS_CLS}`}
                  data-a="feedback"
                  href={feedback}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={FEEDBACK_TITLE}
                >
                  New issue
                </a>
              ) : (
                <button
                  type="button"
                  class={`${FEEDBACK_BTN_CLS} ${GITHUB_FOCUS_CLS}`}
                  data-a="feedback"
                  title={FEEDBACK_TITLE}
                  onClick={e => onFeedback(e.currentTarget)}
                >
                  New issue
                </button>
              ))}
            {repo && (
              <a
                class={`${REPO_BTN_CLS} ${GITHUB_FOCUS_CLS}`}
                data-a="repo"
                href={repo}
                target="_blank"
                rel="noopener noreferrer"
                title={REPO_TITLE}
                aria-label={REPO_TITLE}
              >
                <GitHubIcon />
              </a>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
