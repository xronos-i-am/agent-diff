// Карточка одного файла: шапка <summary>, треды шапки и остров диффа <DiffIsland>.
import {useEffect, useRef, useState} from 'preact/hooks';
import {docMode, label, ROLE_LABELS, stat} from '../format.ts';
import type {Thread} from '../talk.ts';
import * as fileToc from '../toc.ts';
import type {AnalysisFile, PageData, Side} from '../types.ts';
import {type DiffHandle, DiffIsland} from './DiffIsland.tsx';
import {InlineCode} from './Markdown.tsx';
import {type ThreadActions, ThreadBox} from './ThreadView.tsx';

export const SCROLL_MT = 'scroll-mt-[calc(var(--bar-h,48px)+8px)]';

export interface FileCardProps {
  index: number;
  file: AnalysisFile;
  data: Pick<PageData, 'pairs' | 'live'>;
  role: string | null;
  note: string | null;
  open: boolean;
  view: boolean;
  threads: Thread[];
  actions: ThreadActions;
  agentOff: string | null;
  onToggleOpen: (open: boolean) => void;
  onCopyPath: (path: string) => Promise<boolean>;
  // Комментарий к файлу целиком: поповер встаёт у нажатой кнопки
  onCommentFile: (anchorEl: HTMLElement) => void;
  onBeforeExpand: () => void;
  onJump: (pairIndex: number, side: Side) => void;
  onRegister: (index: number, handle: DiffHandle | null) => void;
}

export function FileCard({
  index,
  file,
  data,
  role,
  note,
  open,
  view,
  threads,
  actions,
  agentOff,
  onToggleOpen,
  onCopyPath,
  onCommentFile,
  onBeforeExpand,
  onJump,
  onRegister,
}: FileCardProps) {
  const detailsRef = useRef<HTMLDetailsElement>(null);
  const [copied, setCopied] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const path = fileToc.filePath(file);
  const headerThreads = threads.filter(t => t.line === null);

  useEffect(() => () => clearTimeout(copyTimerRef.current), []);

  const handleCopy = async (e: MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    if (!(await onCopyPath(path))) return;
    setCopied(true);
    clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => setCopied(false), 1500);
  };

  // Клик по кнопке в шапке не раскрывает и не сворачивает карточку, как и копирование пути
  const handleComment = (e: MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    onCommentFile(e.currentTarget as HTMLElement);
  };

  const roleBadgeCls =
    role === 'differs'
      ? 'badge badge-sm badge-outline badge-warning'
      : 'badge badge-sm badge-outline text-base-content/60 border-base-content/20';

  return (
    <details
      ref={detailsRef}
      class={`group border border-base-content/15 rounded-md my-2 ${SCROLL_MT}`}
      id={`f${index}`}
      data-file-card="1"
      data-file-index={index}
      data-path={path}
      data-open={open ? '1' : undefined}
      open={open}
      onToggle={e => {
        const nextOpen = e.currentTarget.open;
        if (nextOpen !== open) onToggleOpen(nextOpen);
      }}
    >
      <summary
        data-file-summary="1"
        class="cursor-pointer px-2.5 py-1.5 bg-base-200 rounded-md group-open:rounded-b-none group-open:border-b group-open:border-base-content/15 flex gap-2.5 items-baseline flex-wrap"
      >
        <span class="font-mono font-semibold break-all">{label(file)}</span>
        <button
          type="button"
          class="flex-none px-1 border-0 bg-transparent text-base-content hover:text-primary cursor-pointer leading-none"
          title="скопировать путь файла"
          aria-label="скопировать путь файла"
          onClick={handleCopy}
        >
          {copied ? '✓' : '📋'}
        </button>
        {!view && (
          <button
            type="button"
            class="flex-none px-1 border-0 bg-transparent text-base-content hover:text-primary cursor-pointer leading-none disabled:opacity-40 disabled:cursor-not-allowed"
            data-a="comment-file"
            title={agentOff ?? 'комментировать файл'}
            aria-label="комментировать файл"
            disabled={Boolean(agentOff)}
            onClick={handleComment}
          >
            💬
          </button>
        )}
        {!docMode(data) && (
          <span class="font-mono text-sm text-base-content/60" data-stat="1">
            {stat(file)}
          </span>
        )}
        {role && role !== 'read' && <span class={roleBadgeCls}>{ROLE_LABELS[role] || role}</span>}
        {note && (
          <span class="text-base-content/60">
            <InlineCode text={note} />
          </span>
        )}
        <label
          class="ml-auto text-sm text-base-content/60 inline-flex items-center gap-1.5 cursor-pointer"
          onClick={e => e.stopPropagation()}
          onKeyDown={e => {
            if (e.key === ' ' || e.key === 'Enter') e.stopPropagation();
          }}
        >
          <input
            type="checkbox"
            data-viewed-toggle="1"
            class="checkbox checkbox-xs"
            checked={!open}
            onChange={e => onToggleOpen(!e.currentTarget.checked)}
          />{' '}
          просмотрен
        </label>
      </summary>
      {headerThreads.length > 0 && (
        <div class="__ad-file-cmts px-2.5 py-1.5">
          {headerThreads.map(t => (
            <ThreadBox key={t.key} thread={t} view={view} actions={actions} />
          ))}
        </div>
      )}
      <DiffIsland
        index={index}
        file={file}
        data={data}
        open={open}
        view={view}
        threads={threads}
        actions={actions}
        detailsRef={detailsRef}
        onBeforeExpand={onBeforeExpand}
        onJump={onJump}
        onRegister={onRegister}
      />
    </details>
  );
}
