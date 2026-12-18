// Верхняя закреплённая панель управления: счётчик тредов, массовое сворачивание, повторный анализ и экспорт.
import {Fragment} from 'preact';
import {useEffect, useRef} from 'preact/hooks';
import {isReanalyzeBlocked, type PageMode} from '../format.ts';
import type {ReaskState} from '../talk.ts';
import type {PageData} from '../types.ts';

export function setBarHeight(el?: HTMLElement | null) {
  const bar = el ?? document.querySelector<HTMLElement>('[data-toolbar]');
  if (bar) document.documentElement.style.setProperty('--bar-h', `${bar.offsetHeight}px`);
}

export interface ToolbarProps {
  view: boolean;
  // Режим разбора: local — рабочее дерево, remote — фиксированная ревизия
  mode: PageMode;
  // Был ли ответ alive: до него канал неизвестен и бейдж не показывается
  agentKnown: boolean;
  panelOpen: boolean;
  counts: {total: number; waiting: number};
  // Непрочитанные сообщения агента: счётчик живёт и после того, как агент закончил думать
  unreadCount: number;
  thinkingIds: number[];
  reask: ReaskState | null;
  agentOff: string | null;
  // Разбор по PR/MR: кнопка «Комменты» сама перечитывает открытые обсуждения через сервер
  review?: PageData['review'];
  refreshingThreads: boolean;
  // Адрес формы фидбека из данных страницы: в экспорте кнопка — ссылка на неё
  feedback?: string;
  // Репозиторий скилла: рядом с фидбеком стоит кнопка-ссылка на него
  repo?: string;
  // Запущенная версия agent-diff: показывается рядом с иконкой репозитория
  appVersion?: string;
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
const ACTION_BTN_CLS = `${TOOLBAR_BTN_CLS} gap-1.5`;
const SAVE_TITLE = 'Сохранить страницу в HTML-файл';
const FEEDBACK_TITLE = 'Претензия или пожелание о работе скилла agent-diff';
const REPO_TITLE = 'Репозиторий agent-diff на GitHub';
// Подсказка бейджа, пока канал жив: слово показывает режим, причина — состояние канала
const MODE_TITLES: Record<PageMode, string> = {
  local: 'Страница следит за правками рабочего дерева; агент слушает',
  remote: 'Разбор фиксированной ревизии; агент слушает',
};
// Кнопки в стиле GitHub Primer: зелёная New issue и серая квадратная со значком репозитория
const GITHUB_FOCUS_CLS = 'focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#0969da]';
const MODE_BADGE_CLS = 'badge badge-sm shrink-0 whitespace-nowrap font-semibold';
// Тем же зелёным GitHub красится бейдж режима: рядом с New issue они обозначают «работает» и «действие»
const MODE_BADGE_ON_CLS = `${MODE_BADGE_CLS} border-transparent bg-[var(--gh-green)] text-white`;
// Потеря канала видна словом «не ждёт», а не только жёлтым цветом: сообщения при этом не теряются
const MODE_BADGE_OFF_CLS = `${MODE_BADGE_CLS} badge-warning`;
const FEEDBACK_BTN_CLS =
  'h-8 shrink-0 inline-flex items-center rounded-md border border-[rgba(31,35,40,0.15)] bg-[var(--gh-green)] px-4 text-sm font-medium text-white whitespace-nowrap cursor-pointer hover:bg-[var(--gh-green-hover)] dark:border-[rgba(240,246,252,0.1)]';
const REPO_BTN_CLS =
  'h-8 w-8 shrink-0 inline-flex items-center justify-center rounded-md border border-[#d0d7de] bg-[#f6f8fa] text-[#24292f] cursor-pointer hover:bg-[#f3f4f6] dark:border-[#30363d] dark:bg-[#21262d] dark:text-[#c9d1d9] dark:hover:bg-[#30363d]';

// Значок GitHub рисуется в самой странице: внешних картинок у неё нет
function GitHubIcon({size = 16}: {size?: number}) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} aria-hidden="true" fill="currentColor" class="inline-block">
      <path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.012 8.012 0 0 0 16 8c0-4.42-3.58-8-8-8z" />
    </svg>
  );
}

// Значок GitLab — тот же встроенный монохромный контур, что и у GitHub
function GitLabIcon({size = 14}: {size?: number}) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true" fill="currentColor" class="inline-block">
      <path d="m23.6004 9.5927-.0337-.0862L20.3.9814a.851.851 0 0 0-.3362-.405.8748.8748 0 0 0-.9997.0539.8748.8748 0 0 0-.29.4399l-2.2055 6.748H7.5375l-2.2057-6.748a.8573.8573 0 0 0-.29-.4412.8748.8748 0 0 0-.9997-.0537.8585.8585 0 0 0-.3362.4049L.4332 9.5015l-.0325.0862a6.0657 6.0657 0 0 0 2.0119 7.0105l.0113.0087.03.0213 4.976 3.7264 2.462 1.8633 1.4995 1.1321a1.0085 1.0085 0 0 0 1.2197 0l1.4995-1.1321 2.4619-1.8633 5.006-3.7489.0125-.01a6.0682 6.0682 0 0 0 2.0094-7.003z" />
    </svg>
  );
}

export function Toolbar({
  view,
  mode,
  agentKnown,
  panelOpen,
  counts,
  unreadCount,
  thinkingIds,
  reask,
  agentOff,
  review,
  refreshingThreads,
  feedback,
  repo,
  appVersion,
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

  const hasThinking = thinkingIds.length > 0;
  const reanalyzeBlocked = isReanalyzeBlocked(reask, agentOff);
  const showThinking = !view && (hasThinking || reanalyzeBlocked);
  const counterText = view ? `💬 ${counts.total}` : `💬 ${counts.total} · ⏳ ${counts.waiting}`;
  const counterTitle = view
    ? `Тредов: ${counts.total}`
    : `Тредов: ${counts.total}; ждут ответа: ${counts.waiting}; непрочитанных сообщений агента: ${unreadCount}`;
  // Слово показывает режим разбора, а «не ждёт» — состояние слушателя; цвет только повторяет состояние
  const modeTitle = agentOff ?? MODE_TITLES[mode];
  const modeBadge = agentOff
    ? {cls: MODE_BADGE_OFF_CLS, text: `${mode} · не ждёт`}
    : {cls: MODE_BADGE_ON_CLS, text: mode};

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
        <button type="button" class={ACTION_BTN_CLS} data-a="open" title="Развернуть все файлы" onClick={onExpandAll}>
          <span aria-hidden="true">▾▾</span> Развернуть
        </button>
        <button type="button" class={ACTION_BTN_CLS} data-a="close" title="Свернуть все файлы" onClick={onCollapseAll}>
          <span aria-hidden="true">▴▴</span> Свернуть
        </button>
        {review && !view && (
          <button
            type="button"
            class={ACTION_BTN_CLS}
            data-a="refresh-threads"
            data-loading={refreshingThreads ? '1' : undefined}
            disabled={refreshingThreads}
            title="Перечитать открытые обсуждения PR/MR без агента"
            onClick={onRefreshThreads}
          >
            {refreshingThreads ? (
              <span class="loading loading-spinner loading-xs" />
            ) : (
              <>
                {review.kind === 'mr' ? <GitLabIcon /> : <GitHubIcon size={14} />}
                <span aria-hidden="true">⇣</span>
              </>
            )}{' '}
            Комменты
          </button>
        )}
        {mode === 'local' && !view && (
          <>
            <button
              type="button"
              class={ACTION_BTN_CLS}
              data-a="reanalyze"
              title="Разобрать текущее рабочее дерево заново"
              disabled={reanalyzeBlocked}
              onClick={() => confirmRef.current?.showModal()}
            >
              <span aria-hidden="true">↻</span> Заново
            </button>
            <dialog ref={confirmRef} class="modal" data-a="reanalyze-confirm">
              <div class="modal-box">
                <h3 class="text-lg font-bold">Очистить страницу и разобрать заново?</h3>
                <p class="py-3 text-sm">
                  Треды и текстовая часть аннотации исчезнут сразу: summary, описания групп, комментарии к строкам,
                  вопросы агента, ответы и пометки «решено». Группы чтения останутся на странице до прихода новых.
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
          </>
        )}
        {!view && (
          <button
            type="button"
            class="btn btn-sm w-8 px-0 shrink-0"
            data-a="save-html"
            title={SAVE_TITLE}
            aria-label={SAVE_TITLE}
            onClick={onSaveHtml}
          >
            <span aria-hidden="true">💾</span>
          </button>
        )}
        <span class="flex flex-nowrap gap-1.5 text-sm text-base-content/60 flex-1 min-w-0 overflow-hidden whitespace-nowrap">
          {!view && (
            <span class="inline-block px-1.5 rounded truncate min-w-0" style={{background: 'var(--mine)'}}>
              выделите строки — 💬 агенту
            </span>
          )}
        </span>
        {(Boolean(feedback) || Boolean(repo) || Boolean(appVersion) || !view) && (
          <div class="ml-auto flex items-center gap-2 flex-nowrap justify-end min-w-0 shrink">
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
                  {hasThinking && reanalyzeBlocked ? ' и ' : null}
                  {reanalyzeBlocked ? 'разбирает заново' : null}
                </span>
              </span>
            )}
            {!view && agentKnown && (
              <span
                data-mode-indicator={mode}
                data-listening={agentOff ? '0' : '1'}
                class={modeBadge.cls}
                title={modeTitle}
              >
                {modeBadge.text}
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
            {appVersion && (
              <span
                data-app-version={appVersion}
                class="text-xs font-mono text-base-content/60 shrink-0 whitespace-nowrap select-text"
                title={`Запущенная версия agent-diff: v${appVersion}`}
              >
                {`v${appVersion}`}
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
