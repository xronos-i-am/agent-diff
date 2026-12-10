// Компоненты рендеринга тредов и статусов сообщений.
import {plural} from '../format.ts';
import type {Thread, ThreadItem} from '../talk.ts';
import type {MessageImage, ReplyState} from '../types.ts';
import {ImageThumb} from './ImageThumb.tsx';
import {Markdown} from './Markdown.tsx';

export interface EntryStatusProps {
  state: ReplyState;
  text: string;
  id?: number;
  err?: string;
  view: boolean;
  rich?: boolean;
  images?: MessageImage[];
  onOpenImage?: (url: string) => void;
}

const STATUS_MARK_CLS = 'inline-block w-4 text-center font-bold';
const ICON_COL_CLS = 'inline-block w-6 text-center';
const THREAD_BTN_CLS = 'btn btn-xs h-7 text-[15px]';
const QUESTION_BADGE_CLS = 'badge badge-sm badge-outline text-base-content/70 border-base-content/20';
const DELETED_BADGE_CLS = 'badge badge-sm badge-outline text-base-content/60 border-base-content/20';
// Сколько строк выделения видно в треде: длинный фрагмент не должен закрывать страницу
const FRAGMENT_THREAD_LINES = 12;

// Цитата выделенного фрагмента: видно место в строке, к которому написан комментарий
function FragmentQuote({text}: {text: string}) {
  const lines = text.split('\n');
  const shown = lines.slice(0, FRAGMENT_THREAD_LINES);
  return (
    <div class="my-1" data-fragment-quote="1">
      <pre class="m-0 px-1.5 py-1 font-mono text-xs leading-snug whitespace-pre-wrap break-all bg-base-200 border border-base-content/15 rounded-md">
        {shown.join('\n')}
      </pre>
      {lines.length > shown.length && (
        <div class="mt-0.5 text-xs text-base-content/60">… ещё строк: {lines.length - shown.length}</div>
      )}
    </div>
  );
}

function MessageNumLink({id}: {id: number}) {
  return (
    <a
      href={`#m${id}`}
      data-msg-num={id}
      class="font-mono text-[13px] text-base-content/60 hover:text-primary hover:underline"
      onClick={e => e.stopPropagation()}
    >
      #{id}
    </a>
  );
}

// Вложения сообщения: миниатюры фиксированной высоты, чтобы строки диффа и их невидимые копии не разъезжались,
// пока картинка грузится. Клик открывает лайтбокс и не раскрывает свёрнутый решённый тред.
function ImagePreviews({images, onOpen}: {images?: MessageImage[]; onOpen?: (url: string) => void}) {
  if (!images?.length) return null;
  return (
    <div class="flex flex-wrap gap-1.5 my-1" data-thread-images="1">
      {images.map((img, i) => (
        <button
          type="button"
          key={`${img.url}-${i}`}
          class="p-0 border-0 bg-transparent"
          title={img.name || 'изображение'}
          onClick={e => {
            e.stopPropagation();
            onOpen?.(img.url);
          }}
        >
          <ImageThumb image={img} zoom />
        </button>
      ))}
    </div>
  );
}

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
              'агент пока не получил — дойдёт, когда он снова начнёт ждать сообщений',
              '⏳',
            ]
          : ['text-error cursor-help', `сервер не принял комментарий (${err ?? ''})`, '✗'];
  return (
    <span class={`${STATUS_MARK_CLS} ${tone}`} title={title}>
      {glyph}
    </span>
  );
}

export function StatusEntry({state, text, id, err, view, rich = false, images, onOpenImage}: EntryStatusProps) {
  const numLink = id !== undefined ? <MessageNumLink id={id} /> : null;
  const errNode = state === 'fail' ? <span class="text-error"> ({err ?? ''})</span> : null;
  const pictures = <ImagePreviews images={images} onOpen={onOpenImage} />;
  if (rich) {
    return (
      <div class="flex items-start">
        <span class={`flex-none ${ICON_COL_CLS}`}>
          <StatusIcon state={state} err={err} view={view} />
        </span>{' '}
        <div class="min-w-0 flex-1">
          {numLink}
          <Markdown text={text} />
          {pictures}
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
      {numLink}
      {numLink !== null && text !== '' ? <span class="text-base-content/60"> · </span> : null}
      {text}
      {pictures}
      {errNode}
    </>
  );
}

export interface ThreadActions {
  onReply: (threadKey: number, anchorEl: HTMLElement) => void;
  onResolve: (threadKey: number) => void;
  onReopen: (threadKey: number) => void;
  // Правка и отмена отправленного, но не полученного агентом сообщения
  onEditMessage: (threadKey: number, message: number, anchorEl: HTMLElement) => void;
  onCancelMessage: (message: number) => void;
  // Публикация треда комментарием в PR/MR; undefined у разборов не по PR/MR — кнопки нет
  onToReview?: (threadKey: number) => void;
  // Создание issue из черновика фидбека; undefined — кнопки нет
  onToIssue?: (threadKey: number) => void;
  // Клик по превью вложения: страница открывает картинку в лайтбоксе
  onOpenImage?: (url: string) => void;
}

export type ThreadSliceKind = 'sent' | 'agent' | 'wait' | 'resolved-message';

export interface ThreadSlice {
  kind: ThreadSliceKind;
  resolved: boolean;
  item?: ThreadItem;
  isFirst: boolean;
  isLast: boolean;
  resolvedMessage?: number;
  // Место сообщения в Thread.items: по нему панель ведёт экран к сообщению. У свёрнутого треда
  // сообщений в разметке нет, поэтому у пометки «✓ решено» его нет вовсе
  index: number | null;
}

// Сквозной номер сообщения агента в срезе: по нему страница отмечает прочтение, когда начало попало в кадр
export const sliceAgentId = (slice: ThreadSlice): number | undefined =>
  slice.item?.type === 'agent' ? slice.item.id : undefined;

// Сквозной номер любого сообщения в срезе (человека или агента): для якоря #mN
export const sliceMessageId = (slice: ThreadSlice): number | undefined =>
  slice.item?.type === 'agent' || slice.item?.type === 'sent' ? slice.item.id : undefined;

export function buildThreadSlices(t: Thread): ThreadSlice[] {
  if (t.resolved) {
    const first = t.items[0];
    const kind: ThreadSliceKind = first?.type === 'sent' ? 'sent' : first?.type === 'agent' ? 'agent' : 'wait';
    return [
      {kind, resolved: true, item: first, isFirst: true, isLast: false, index: 0},
      {
        kind: 'resolved-message',
        resolved: true,
        isFirst: false,
        isLast: true,
        resolvedMessage: t.replies,
        index: null,
      },
    ];
  }
  return t.items.map((item, i) => ({
    kind: item.type === 'sent' ? 'sent' : item.type === 'agent' ? 'agent' : 'wait',
    resolved: false,
    item,
    isFirst: i === 0,
    isLast: i === t.items.length - 1,
    index: i,
  }));
}

// Свёрнутый решённый тред: корневое сообщение в одну строку. Номер стоит первым, как и в развёрнутой
// строке: по нему человек ищет сообщение в переписке, а пометки «вопрос» и «удалено» идут после него.
// Цитата фрагмента и миниатюры видны только в раскрытом виде, а полный текст остаётся в подсказке
function CollapsedMessageLine({thread, item}: {thread: Thread; item: Exclude<ThreadItem, {type: 'wait'}>}) {
  const text = item.text ?? '';
  const hasText = text.trim() !== '';
  return (
    <div class="flex items-center gap-1.5 min-w-0">
      <span class={`flex-none ${ICON_COL_CLS}`}>
        {item.type === 'sent' ? <StatusIcon state={item.state} err={item.err} view={false} /> : '🤖'}
      </span>
      {item.type === 'agent' && item.id > 0 && <MessageNumLink id={item.id} />}
      {item.type === 'sent' && item.id !== undefined && <MessageNumLink id={item.id} />}
      {item.type === 'agent' && thread.origin === 'agent_question' && <span class={QUESTION_BADGE_CLS}>вопрос</span>}
      {item.type === 'agent' && item.deleted && <span class={DELETED_BADGE_CLS}>удалено</span>}
      {thread.outdated && !(item.type === 'agent' && item.deleted) && (
        <span class={`flex-none ${OUTDATED_BADGE_CLS}`} data-thread-outdated="1">
          удалено
        </span>
      )}
      {hasText && <span class="flex-none text-base-content/60">·</span>}
      {hasText &&
        (item.type === 'agent' ? (
          <div class="min-w-0 flex-1 line-clamp-1 max-h-[1lh] break-words" data-collapsed-line="1" title={text}>
            <Markdown text={text} />
          </div>
        ) : (
          <span class="min-w-0 flex-1 line-clamp-1 max-h-[1lh] break-words" data-collapsed-line="1" title={text}>
            {text}
          </span>
        ))}
    </div>
  );
}

export function ThreadItemContent({
  thread,
  slice,
  view,
  actions,
  hideActions = false,
}: {
  thread: Thread;
  slice: ThreadSlice;
  view: boolean;
  actions: ThreadActions;
  // У импортированного треда ответ, публикация и «решено» стоят в футере карточки, а не у последней строки
  hideActions?: boolean;
}) {
  if (slice.resolvedMessage !== undefined) {
    return <>{`✓ решено · ${slice.resolvedMessage} ${plural(slice.resolvedMessage)} ▸`}</>;
  }
  const item = slice.item;
  if (!item) return null;
  // Свёрнутый решённый тред: корневое сообщение занимает одну строку, а цитата фрагмента и миниатюры
  // возвращаются, когда тред снова раскрывают
  if (!view && thread.resolved && slice.isFirst && item.type !== 'wait') {
    return <CollapsedMessageLine thread={thread} item={item} />;
  }

  // Цитата прежних строк: свой фрагмент, а у устаревшего треда — сохранённый текст привязанных строк
  const quote = thread.fragment || (thread.outdated ? thread.code : undefined);
  const isQuestion = slice.isFirst && thread.origin === 'agent_question';
  const actionable = !hideActions && !view && slice.isLast && !thread.resolved;
  const showReply = actionable && thread.canReply;
  // Пока ход у агента — «думает…» или сообщение в очереди, — решать нечего: решённый тред свернулся бы,
  // и ответ агента с кнопками «изменить/отменить» пропал бы из виду. Правило живёт в talk.ts
  const showResolve = actionable && thread.canResolve;
  // Сообщение в очереди: номер уже есть, а агент его ещё не напечатал — текст и судьба ещё за человеком.
  // В очереди может стоять не только последнее сообщение треда, поэтому кнопки не зависят от slice.isLast
  const pendingMessage =
    !view && !thread.resolved && item.type === 'sent' && item.state === 'late' ? item.id : undefined;
  // Публикация итога в PR/MR и создание issue из черновика фидбека: правила треда — в talk.ts
  const onToReview = actions.onToReview;
  const showToReview = actionable && thread.canToReview && onToReview !== undefined;
  const onToIssue = actions.onToIssue;
  const showToIssue = actionable && thread.canToIssue && onToIssue !== undefined;

  return (
    <>
      {slice.isFirst && quote ? <FragmentQuote text={quote} /> : null}
      {item.type === 'sent' ? (
        <StatusEntry
          state={item.state}
          text={item.text}
          id={item.id}
          err={item.err}
          view={view}
          rich={!slice.isFirst}
          images={item.images}
          onOpenImage={actions.onOpenImage}
        />
      ) : item.type === 'agent' ? (
        <div
          class={`flex items-start rounded${item.deleted ? ' bg-base-200/60 px-1 opacity-60' : ''}`}
          data-deleted={item.deleted ? '1' : undefined}
        >
          <span class={`flex-none ${ICON_COL_CLS}`}>🤖</span>{' '}
          <div class="min-w-0 flex-1">
            {item.id > 0 && <MessageNumLink id={item.id} />}
            {isQuestion && (
              <>
                {' '}
                <span class={`${QUESTION_BADGE_CLS} align-middle`}>вопрос</span>
              </>
            )}
            {item.deleted && (
              <>
                {' '}
                <span class={`${DELETED_BADGE_CLS} align-middle`}>удалено</span>
              </>
            )}
            <Markdown text={item.text} />
            <ImagePreviews images={item.images} onOpen={actions.onOpenImage} />
          </div>
        </div>
      ) : (
        <>
          <span class={ICON_COL_CLS}>🤖</span>{' '}
          <span class="loading loading-spinner loading-xs text-primary align-middle" />{' '}
          <span class="text-base-content/60">думает…</span>
        </>
      )}
      {(showReply || showResolve || showToReview || showToIssue || pendingMessage !== undefined) && (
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
          {pendingMessage !== undefined && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="edit-message"
              data-message={pendingMessage}
              onClick={e => actions.onEditMessage(thread.key, pendingMessage, e.currentTarget)}
            >
              ✎ изменить
            </button>
          )}
          {pendingMessage !== undefined && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="cancel-message"
              data-message={pendingMessage}
              onClick={() => actions.onCancelMessage(pendingMessage)}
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

function boxSliceClass(slice: ThreadSlice, isResolved: boolean, hasDivider: boolean, view: boolean): string {
  const isSent = slice.kind === 'sent';
  const tone = isSent ? 'bg-[var(--mine)] border-l-[var(--mine-edge)]' : 'bg-[var(--cmt)] border-l-[var(--cmt-edge)]';
  const divider = hasDivider ? ' border-t border-base-content/10' : '';
  const padAndText =
    slice.resolvedMessage !== undefined
      ? 'pt-0 pb-1 text-sm text-base-content/60'
      : isResolved
        ? 'py-1.5 opacity-60'
        : 'py-1.5';
  const cursor = !view && isResolved ? ' cursor-pointer' : '';
  return `border-l-[3px] ${tone}${divider} px-2.5 ${padAndText}${cursor}`;
}

const EXTERNAL_BADGE_CLS = 'badge badge-sm badge-outline text-base-content/70 border-base-content/25';
// Бейдж устаревших строк — тот же, что у Обсуждений PR/MR
const OUTDATED_BADGE_CLS = 'badge badge-sm badge-warning';

function ExternalBadges({thread}: {thread: Thread}) {
  const ext = thread.external;
  if (!ext) return null;
  return (
    <>
      <span class={EXTERNAL_BADGE_CLS} data-external-source={ext.source}>
        {ext.source === 'github' ? 'GitHub' : 'GitLab'}
      </span>
      {ext.outdated && (
        <span class="badge badge-sm badge-warning" data-external-outdated="1">
          устарело
        </span>
      )}
      {ext.resolved_externally && (
        <span class="badge badge-sm badge-info" data-external-resolved="1">
          Решён в PR/MR
        </span>
      )}
    </>
  );
}

function ExternalHeader({thread}: {thread: Thread}) {
  const ext = thread.external;
  if (!ext) return null;
  return (
    <div class="flex flex-wrap items-center gap-1.5 px-2.5 pt-1.5 text-sm" data-external-header="1">
      <ExternalBadges thread={thread} />
      {ext.url && (
        <a
          class="ml-auto text-primary hover:underline text-[13px]"
          data-external-url="1"
          href={ext.url}
          target="_blank"
          rel="noopener noreferrer"
          onClick={e => e.stopPropagation()}
        >
          Открыть в PR/MR ↗
        </a>
      )}
    </div>
  );
}

// Карточка импортированного треда: сверху ветка PR/MR, ниже — локальное обсуждение с агентом. Локальный
// «решено» сворачивает её в строку, а статус в PR/MR показывается бейджем и карточку не убирает
export function ExternalThreadCard({
  thread,
  view,
  actions,
  inDiff = false,
}: {
  thread: Thread;
  view: boolean;
  actions: ThreadActions;
  inDiff?: boolean;
}) {
  const ext = thread.external;
  if (!ext) return null;
  const count = ext.messages.length + thread.items.length;
  const preview = thread.text || ext.messages[0]?.body || '(без текста)';
  if (!view && thread.resolved) {
    return (
      <div
        data-sent-file={inDiff ? undefined : thread.key}
        data-external-card="1"
        data-external-id={ext.id}
        class="border border-base-content/15 rounded-md my-1"
      >
        {/* biome-ignore lint/a11y/useSemanticElements: превью содержит markdown-строку, поэтому button не подходит */}
        <div
          class="flex flex-wrap items-center gap-1.5 px-2.5 py-1.5 text-sm text-base-content/60 cursor-pointer"
          role="button"
          tabIndex={0}
          data-external-collapsed="1"
          onClick={() => actions.onReopen(thread.key)}
          onKeyDown={e => {
            if (e.key === 'Enter' || e.key === ' ') {
              e.preventDefault();
              actions.onReopen(thread.key);
            }
          }}
        >
          <span>✓ решено</span>
          <ExternalBadges thread={thread} />
          <span class="text-base-content/80 min-w-0 truncate">{preview.trim().split('\n')[0].slice(0, 160)}</span>
          <span class="flex-none">
            · {count} {plural(count)} ▸
          </span>
        </div>
      </div>
    );
  }
  const slices = buildThreadSlices(thread);
  const actionable = !view && !thread.resolved;
  return (
    <div
      data-sent-file={inDiff ? undefined : thread.key}
      data-external-card="1"
      data-external-id={ext.id}
      class="border border-base-content/15 rounded-md my-1"
    >
      <ExternalHeader thread={thread} />
      <div
        class="mx-2.5 mt-1.5 mb-1 border-l-[3px] border-l-primary bg-base-200 px-2 py-1 text-sm"
        data-external-messages="1"
      >
        {ext.messages.length ? (
          ext.messages.map((m, i) => (
            <div key={`${m.id}-${i}`} class="my-1">
              <div class="text-xs text-base-content/60">
                <span class="font-semibold">{m.author}</span>
                {m.created_at ? ` · ${m.created_at.slice(0, 16).replace('T', ' ')}` : null}
              </div>
              <Markdown text={m.body} />
            </div>
          ))
        ) : (
          <div class="text-base-content/60">сообщений нет</div>
        )}
      </div>
      {thread.items.length > 0 && (
        <div class="mx-2.5 border-t border-dashed border-base-content/25 py-1 text-xs text-base-content/60">
          Локальное обсуждение с агентом · не уходит в PR/MR
        </div>
      )}
      {slices.map((slice, idx) => {
        const cls = boxSliceClass(slice, false, idx > 0, view);
        const agentId = sliceAgentId(slice);
        const msgId = sliceMessageId(slice);
        return (
          <div
            key={idx}
            id={msgId !== undefined ? `m${msgId}` : undefined}
            class={cls}
            data-cmt-kind={slice.kind}
            data-message-index={slice.index ?? undefined}
            data-msg-id={agentId}
          >
            <ThreadItemContent thread={thread} slice={slice} view={view} actions={actions} hideActions />
          </div>
        );
      })}
      {actionable && (
        <div class="mx-2.5 mt-1.5 mb-1.5 flex gap-1.5" data-external-footer="1">
          {thread.canReply && (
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
          {actions.onToReview !== undefined && thread.canToReview && (
            <button
              type="button"
              class={THREAD_BTN_CLS}
              data-a="to-review"
              data-thread={thread.key}
              onClick={() => actions.onToReview?.(thread.key)}
            >
              В PR/MR
            </button>
          )}
          {thread.canResolve && (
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
    </div>
  );
}

export function ThreadBox({
  thread,
  view,
  actions,
  inDiff = false,
}: {
  thread: Thread;
  view: boolean;
  actions: ThreadActions;
  inDiff?: boolean;
}) {
  if (thread.external) return <ExternalThreadCard thread={thread} view={view} actions={actions} inDiff={inDiff} />;
  const slices = buildThreadSlices(thread);
  return (
    <div
      data-sent-file={inDiff ? undefined : thread.key}
      data-thread-card="1"
      data-resolved={thread.resolved ? '1' : undefined}
      class="border border-base-content/15 rounded-md overflow-hidden my-1.5"
    >
      {thread.outdated && (view || !thread.resolved) && (
        <div class="flex flex-wrap items-center gap-1.5 px-2.5 pt-1.5 mb-1.5 text-sm" data-thread-header="1">
          <span class={OUTDATED_BADGE_CLS} data-thread-outdated="1">
            удалено
          </span>
        </div>
      )}
      {slices.map((slice, idx) => {
        const hasDivider = idx > 0 && slice.resolvedMessage === undefined;
        const cls = boxSliceClass(slice, thread.resolved, hasDivider, view);
        const agentId = sliceAgentId(slice);
        const msgId = sliceMessageId(slice);
        if (!view && thread.resolved) {
          return (
            // biome-ignore lint/a11y/useSemanticElements: тред содержит блочный markdown, поэтому button не подходит
            <div
              key={idx}
              id={msgId !== undefined ? `m${msgId}` : undefined}
              class={cls}
              role="button"
              tabIndex={0}
              data-cmt-kind={slice.kind}
              data-resolved="1"
              data-resolved-message={slice.resolvedMessage !== undefined ? '1' : undefined}
              data-msg-id={agentId}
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
          <div
            key={idx}
            id={msgId !== undefined ? `m${msgId}` : undefined}
            class={cls}
            data-cmt-kind={slice.kind}
            data-message-index={slice.index ?? undefined}
            data-msg-id={agentId}
          >
            <ThreadItemContent thread={thread} slice={slice} view={view} actions={actions} />
          </div>
        );
      })}
    </div>
  );
}
