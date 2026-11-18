// Компоненты рендеринга веток обсуждений и статусов реплик.
import {plural} from '../format.ts';
import type {Thread, ThreadItem} from '../talk.ts';
import type {ReplyState} from '../types.ts';
import {Markdown} from './Markdown.tsx';

export interface EntryStatusProps {
  state: ReplyState;
  text: string;
  id?: number;
  err?: string;
  view: boolean;
  rich?: boolean;
}

const STATUS_MARK_CLS = 'inline-block w-4 text-center font-bold';
const ICON_COL_CLS = 'inline-block w-6 text-center';
const THREAD_BTN_CLS = 'btn btn-xs h-7 text-[15px]';

function StatusIcon({state, err, view}: {state: ReplyState; err?: string; view: boolean}) {
  if (state === 'sending' && !view) {
    return <span class="loading loading-spinner loading-xs text-primary align-middle" title="отправляется" />;
  }
  const [tone, title, glyph] =
    view && state !== 'fail'
      ? ['text-success', 'отправлено', '✓']
      : state === 'ok'
        ? ['text-success', 'агент получил', '✓']
        : state === 'late'
          ? [
              'text-base-content/60 cursor-help',
              'агент пока не получил — дойдёт, когда он снова начнёт ждать фрагментов',
              '⏳',
            ]
          : ['text-error cursor-help', `сервер не принял комментарий (${err ?? ''})`, '✗'];
  return (
    <span class={`${STATUS_MARK_CLS} ${tone}`} title={title}>
      {glyph}
    </span>
  );
}

export function StatusEntry({state, text, id, err, view, rich = false}: EntryStatusProps) {
  const prefix = id ? `#${id} ` : '';
  const errNode = state === 'fail' ? <span class="text-error"> ({err ?? ''})</span> : null;
  if (rich) {
    return (
      <div class="flex items-start">
        <span class={`flex-none ${ICON_COL_CLS}`}>
          <StatusIcon state={state} err={err} view={view} />
        </span>{' '}
        <div class="min-w-0 flex-1">
          {prefix}
          <Markdown text={text} />
          {errNode}
        </div>
      </div>
    );
  }
  return (
    <>
      <span class={ICON_COL_CLS}>
        <StatusIcon state={state} err={err} view={view} />
      </span>{' '}
      {prefix}
      {text}
      {errNode}
    </>
  );
}

export interface ThreadActions {
  onReply: (threadKey: number, anchorEl: HTMLElement) => void;
  onResolve: (threadKey: number) => void;
  onReopen: (threadKey: number) => void;
  // Правка и отмена отправленного, но не полученного агентом фрагмента
  onEditNote: (threadKey: number, note: number, anchorEl: HTMLElement) => void;
  onCancelNote: (note: number) => void;
  // Публикация ветки комментарием в PR/MR; undefined у разборов не по PR/MR — кнопки нет
  onToReview?: (threadKey: number) => void;
  // Создание issue из черновика фидбека; undefined — кнопки нет
  onToIssue?: (threadKey: number) => void;
}

export type ThreadSliceKind = 'sent' | 'agent' | 'wait' | 'resolved-note';

export interface ThreadSlice {
  kind: ThreadSliceKind;
  resolved: boolean;
  item?: ThreadItem;
  isFirst: boolean;
  isLast: boolean;
  resolvedNote?: number;
}

export function buildThreadSlices(t: Thread): ThreadSlice[] {
  if (t.resolved) {
    const first = t.items[0];
    const kind: ThreadSliceKind = first?.type === 'sent' ? 'sent' : first?.type === 'agent' ? 'agent' : 'wait';
    return [
      {kind, resolved: true, item: first, isFirst: true, isLast: false},
      {kind: 'resolved-note', resolved: true, isFirst: false, isLast: true, resolvedNote: t.replies},
    ];
  }
  return t.items.map((item, i) => ({
    kind: item.type === 'sent' ? 'sent' : item.type === 'agent' ? 'agent' : 'wait',
    resolved: false,
    item,
    isFirst: i === 0,
    isLast: i === t.items.length - 1,
  }));
}

export function ThreadItemContent({
  thread,
  slice,
  view,
  actions,
}: {
  thread: Thread;
  slice: ThreadSlice;
  view: boolean;
  actions: ThreadActions;
}) {
  if (slice.resolvedNote !== undefined) {
    return <>{`✓ решено · ${slice.resolvedNote} ${plural(slice.resolvedNote)} ▸`}</>;
  }
  const item = slice.item;
  if (!item) return null;

  const isQuestion = slice.isFirst && thread.origin === 'agent_question';
  const actionable = !view && slice.isLast && !thread.resolved;
  const showReply = actionable && thread.canReply;
  const showResolve = actionable && thread.discussion !== undefined;
  // Фрагмент в очереди: номер уже есть, а агент его ещё не напечатал — текст и судьба ещё за человеком.
  // В очереди может стоять не только последняя реплика ветки, поэтому кнопки не зависят от slice.isLast
  const pendingNote = !view && !thread.resolved && item.type === 'sent' && item.state === 'late' ? item.id : undefined;
  // Публикация итога в PR/MR: у ветки должна быть строка в диффе, и разбор — по PR/MR
  const onToReview = actions.onToReview;
  const showToReview =
    actionable && thread.canReply && thread.start !== null && thread.file >= 0 && onToReview !== undefined;
  // Фидбек-ветка строк в диффе не имеет: кнопка смотрит на её вид, а не на якорь
  const onToIssue = actions.onToIssue;
  const showToIssue = actionable && thread.canReply && thread.kind === 'feedback' && onToIssue !== undefined;

  return (
    <>
      {item.type === 'sent' ? (
        <StatusEntry
          state={item.state}
          text={item.text}
          id={item.id}
          err={item.err}
          view={view}
          rich={!slice.isFirst}
        />
      ) : item.type === 'agent' ? (
        <div class="flex items-start">
          <span class={`flex-none ${ICON_COL_CLS}`}>🤖</span>{' '}
          {isQuestion && (
            <>
              <span class="badge badge-sm badge-outline text-base-content/70 border-base-content/20 mr-1.5 self-center">
                вопрос
              </span>{' '}
            </>
          )}
          <div class="min-w-0 flex-1">
            <Markdown text={item.text} />
          </div>
        </div>
      ) : (
        <>
          <span class={ICON_COL_CLS}>🤖</span>{' '}
          <span class="loading loading-spinner loading-xs text-primary align-middle" />{' '}
          <span class="text-base-content/60">думает…</span>
        </>
      )}
      {(showReply || showResolve || showToReview || showToIssue || pendingNote !== undefined) && (
        <div class="mt-1.5 flex gap-1.5">
          {showReply && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="reply"
              data-thread={thread.key}
              onClick={e => actions.onReply(thread.key, e.currentTarget)}
            >
              ↩ ответить
            </button>
          )}
          {showToReview && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="to-review"
              data-thread={thread.key}
              onClick={() => onToReview(thread.key)}
            >
              В PR/MR
            </button>
          )}
          {showToIssue && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="to-issue"
              data-thread={thread.key}
              title="Агент создаст issue из последнего черновика"
              onClick={() => onToIssue(thread.key)}
            >
              Создать issue
            </button>
          )}
          {pendingNote !== undefined && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="edit-note"
              data-note={pendingNote}
              onClick={e => actions.onEditNote(thread.key, pendingNote, e.currentTarget)}
            >
              ✎ изменить
            </button>
          )}
          {pendingNote !== undefined && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="cancel-note"
              data-note={pendingNote}
              onClick={() => actions.onCancelNote(pendingNote)}
            >
              ✕ отменить
            </button>
          )}
          {showResolve && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="resolve"
              data-thread={thread.key}
              onClick={() => actions.onResolve(thread.key)}
            >
              ✓ решено
            </button>
          )}
        </div>
      )}
    </>
  );
}

function boxSliceClass(slice: ThreadSlice, isResolved: boolean, isSummary: boolean, view: boolean): string {
  const isSent = slice.kind === 'sent';
  const tone = isSent ? 'bg-[var(--mine)] border-l-[var(--mine-edge)]' : 'bg-[var(--cmt)] border-l-[var(--cmt-edge)]';
  const spacing = isSummary ? 'px-2.5 my-0' : 'px-2.5 my-1';
  const padAndText =
    slice.resolvedNote !== undefined
      ? 'pt-0 pb-0.5 text-sm text-base-content/60'
      : isResolved
        ? 'py-1.5 opacity-60'
        : 'py-1.5';
  const cursor = !view && isResolved ? ' cursor-pointer' : '';
  return `border-l-[3px] ${tone} ${spacing} ${padAndText}${cursor}`;
}

export function ThreadBox({thread, view, actions}: {thread: Thread; view: boolean; actions: ThreadActions}) {
  const slices = buildThreadSlices(thread);
  const isSummary = thread.discussion === 'a:summary';
  const content = (
    <div data-sent-file={thread.key}>
      {slices.map((slice, idx) => {
        const cls = boxSliceClass(slice, thread.resolved, isSummary, view);
        if (!view && thread.resolved) {
          return (
            // biome-ignore lint/a11y/useSemanticElements: ветка содержит блочный markdown, поэтому button не подходит
            <div
              key={idx}
              class={cls}
              role="button"
              tabIndex={0}
              onClick={() => actions.onReopen(thread.key)}
              onKeyDown={e => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  actions.onReopen(thread.key);
                }
              }}
            >
              <ThreadItemContent thread={thread} slice={slice} view={view} actions={actions} />
            </div>
          );
        }
        return (
          <div key={idx} class={cls}>
            <ThreadItemContent thread={thread} slice={slice} view={view} actions={actions} />
          </div>
        );
      })}
    </div>
  );
  return isSummary ? <div class="my-1">{content}</div> : content;
}
