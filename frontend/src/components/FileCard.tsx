// Карточка одного файла: шапка <summary>, ветки шапки и остров диффа <DiffIsland>.
import {useEffect, useRef, useState} from 'preact/hooks';
import {label, ROLE_LABELS, stat} from '../format.ts';
import type {Thread} from '../talk.ts';
import * as fileToc from '../toc.ts';
import type {AnalysisFile, PageData, Side} from '../types.ts';
import {type DiffHandle, DiffIsland} from './DiffIsland.tsx';
import {InlineCode} from './Markdown.tsx';
import {type ThreadActions, ThreadBox} from './ThreadView.tsx';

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
  onToggleOpen: (open: boolean) => void;
  onCopyPath: (path: string) => Promise<boolean>;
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
  onToggleOpen,
  onCopyPath,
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

  return (
    <details
      ref={detailsRef}
      class="file"
      id={`f${index}`}
      data-path={path}
      open={open}
      onToggle={e => {
        const nextOpen = e.currentTarget.open;
        if (nextOpen !== open) onToggleOpen(nextOpen);
      }}
    >
      <summary>
        <span class="path">{label(file)}</span>
        <button
          type="button"
          class="copy-path"
          title="скопировать путь файла"
          aria-label="скопировать путь файла"
          onClick={handleCopy}
        >
          {copied ? '✓' : '📋'}
        </button>
        <span class="stat">{stat(file)}</span>
        {role && <span class={`badge ${role}`}>{ROLE_LABELS[role] || role}</span>}
        {note && (
          <span class="note">
            <InlineCode text={note} />
          </span>
        )}
        <label
          class="viewed-box"
          onClick={e => e.stopPropagation()}
          onKeyDown={e => {
            if (e.key === ' ' || e.key === 'Enter') e.stopPropagation();
          }}
        >
          <input type="checkbox" checked={!open} onChange={e => onToggleOpen(!e.currentTarget.checked)} /> просмотрен
        </label>
      </summary>
      {headerThreads.length > 0 && (
        <div class="file-cmts">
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
