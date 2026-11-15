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

function StatusIcon({state, err, view}: {state: ReplyState; err?: string; view: boolean}) {
  if (view && state !== 'fail') {
    return (
      <span class="st ok" title="отправлено">
        ✓
      </span>
    );
  }
  if (state === 'sending') return <span class="st spin" title="отправляется" />;
  if (state === 'ok') {
    return (
      <span class="st ok" title="агент получил">
        ✓
      </span>
    );
  }
  if (state === 'late') {
    return (
      <span class="st queued" title="агент пока не получил — дойдёт, когда он снова начнёт ждать фрагментов">
        ⏳
      </span>
    );
  }
  return (
    <span class="st bad" title={`сервер не принял комментарий (${err ?? ''})`}>
      ✗
    </span>
  );
}

export function StatusEntry({state, text, id, err, view, rich = false}: EntryStatusProps) {
  const prefix = id ? `#${id} ` : '';
  const errNode = state === 'fail' ? <span class="err"> ({err ?? ''})</span> : null;
  if (rich) {
    return (
      <div class="reply">
        <span class="ic">
          <StatusIcon state={state} err={err} view={view} />
        </span>{' '}
        <div>
          {prefix}
          <Markdown text={text} />
          {errNode}
        </div>
      </div>
    );
  }
  return (
    <>
      <span class="ic">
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
}

export interface ThreadSlice {
  cls: string;
  item?: ThreadItem;
  isFirst: boolean;
  isLast: boolean;
  resolvedNote?: number;
}

export function buildThreadSlices(t: Thread): ThreadSlice[] {
  if (t.resolved) {
    const first = t.items[0];
    const baseCls = first?.type === 'sent' ? 'sent-row' : first?.type === 'agent' ? 'agent' : 'agent-wait';
    return [
      {cls: `${baseCls} resolved`, item: first, isFirst: true, isLast: false},
      {cls: 'resolved resolved-note', isFirst: false, isLast: true, resolvedNote: t.replies},
    ];
  }
  return t.items.map((item, i) => ({
    cls: item.type === 'sent' ? 'sent-row' : item.type === 'agent' ? 'agent' : 'agent-wait',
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
  const showReply = !view && slice.isLast && !thread.resolved && thread.canReply;
  const showResolve = !view && slice.isLast && !thread.resolved && thread.discussion !== undefined;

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
        <div class="reply">
          <span class="ic">🤖</span>{' '}
          {isQuestion && (
            <>
              <span class="badge">вопрос</span>{' '}
            </>
          )}
          <Markdown text={item.text} />
        </div>
      ) : (
        <>
          <span class="ic">🤖</span> <span class="st spin" /> <span class="muted">думает…</span>
        </>
      )}
      {(showReply || showResolve) && (
        <div>
          {showReply && (
            <button
              type="button"
              class="reply-btn"
              data-thread={thread.key}
              onClick={e => actions.onReply(thread.key, e.currentTarget)}
            >
              ↩ ответить
            </button>
          )}
          {showReply && showResolve ? ' ' : null}
          {showResolve && (
            <button
              type="button"
              class="resolve-btn"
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

export function ThreadBox({thread, view, actions}: {thread: Thread; view: boolean; actions: ThreadActions}) {
  const slices = buildThreadSlices(thread);
  const content = (
    <div data-sent-file={thread.key}>
      {slices.map((slice, idx) => {
        const cls = `cmt-file ${slice.cls.replace(/\bsent-row\b/, 'sent-file')}`;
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
  return thread.discussion === 'a:summary' ? <div class="summary">{content}</div> : content;
}
