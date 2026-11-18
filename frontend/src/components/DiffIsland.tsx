// Изолированный остров diff2html: ленивый рендер (IntersectionObserver), вычитка, expand и треды под строками.
import type {RefObject} from 'preact';
import {useEffect, useMemo, useRef, useState} from 'preact/hooks';
import {alignRows, cleanupCommentRows, drawDiff, type LostThread, syncThreadsInDiff} from '../diffDom.ts';
import type {Thread} from '../talk.ts';
import type {AnalysisFile, PageData, Side} from '../types.ts';
import {type ThreadActions, ThreadBox} from './ThreadView.tsx';

const LAZY_MARGIN = '1500px 0px';
const ROW_PX = 20;

const drawHandlers = new WeakMap<Element, () => void>();
const lazyObserver =
  typeof IntersectionObserver === 'undefined'
    ? null
    : new IntersectionObserver(
        entries => {
          for (const en of entries) {
            if (!en.isIntersecting) continue;
            lazyObserver?.unobserve(en.target);
            drawHandlers.get(en.target)?.();
          }
        },
        {rootMargin: LAZY_MARGIN},
      );

export interface DiffHandle {
  drawNow: () => void;
  detailsEl: () => HTMLDetailsElement | null;
}

export interface DiffIslandProps {
  index: number;
  file: AnalysisFile;
  data: Pick<PageData, 'pairs' | 'live'>;
  open: boolean;
  view: boolean;
  threads: Thread[];
  actions: ThreadActions;
  detailsRef: RefObject<HTMLDetailsElement | null>;
  onBeforeExpand: () => void;
  onJump: (pairIndex: number, side: Side) => void;
  onRegister: (index: number, handle: DiffHandle | null) => void;
}

function threadsSignature(threads: Thread[]): string {
  return threads
    .filter(t => t.line !== null && t.line !== undefined)
    .map(
      t =>
        `${t.key}:${t.resolved}:${t.canReply}:${t.discussion ?? ''}:${t.line}:${t.side}:${t.items
          .map(x =>
            x.type === 'sent'
              ? `s:${x.state}:${x.id ?? ''}:${x.text}:${x.err ?? ''}`
              : x.type === 'agent'
                ? `a:${x.slot}:${x.text}`
                : 'w',
          )
          .join('|')}`,
    )
    .join(';');
}

export function DiffIsland({
  index,
  file,
  data,
  open,
  view,
  threads,
  actions,
  detailsRef,
  onBeforeExpand,
  onJump,
  onRegister,
}: DiffIslandProps) {
  const diffRef = useRef<HTMLDivElement>(null);
  const drawnRef = useRef(false);
  const [lostThreads, setLostThreads] = useState<LostThread[]>([]);

  const lineThreads = useMemo(() => threads.filter(t => t.line !== null && t.line !== undefined), [threads]);
  const sig = useMemo(() => threadsSignature(lineThreads), [lineThreads]);

  const latestRef = useRef({file, data, lineThreads, view, actions, open, onBeforeExpand, onJump});
  latestRef.current = {file, data, lineThreads, view, actions, open, onBeforeExpand, onJump};

  const redrawDiff = () => {
    const diffEl = diffRef.current;
    if (!diffEl) return;
    const cur = latestRef.current;
    const lost = drawDiff(
      cur.file,
      cur.data,
      diffEl,
      cur.lineThreads,
      cur.view,
      cur.actions,
      cur.onBeforeExpand,
      redrawDiff,
      cur.onJump,
    );
    setLostThreads(lost);
  };

  const drawNow = () => {
    const detailsEl = detailsRef.current;
    const diffEl = diffRef.current;
    if (!detailsEl || !diffEl || drawnRef.current) return;
    drawnRef.current = true;
    detailsEl.dataset.drawn = '1';
    detailsEl.querySelector('[data-find-copy]')?.remove();
    diffEl.style.minHeight = '';
    redrawDiff();
  };

  useEffect(() => {
    const detailsEl = detailsRef.current;
    const diffEl = diffRef.current;
    if (detailsEl) drawHandlers.set(detailsEl, drawNow);
    return () => {
      if (detailsEl) {
        lazyObserver?.unobserve(detailsEl);
        drawHandlers.delete(detailsEl);
      }
      if (diffEl) cleanupCommentRows(diffEl);
    };
  }, []);

  useEffect(() => {
    onRegister(index, {drawNow, detailsEl: () => detailsRef.current});
    return () => onRegister(index, null);
  }, [index, onRegister]);

  useEffect(() => {
    const detailsEl = detailsRef.current;
    const diffEl = diffRef.current;
    if (!detailsEl || !diffEl || !open) return;
    if (drawnRef.current) {
      alignRows(diffEl);
      return;
    }
    if (lazyObserver) {
      const patch = latestRef.current.file.patch || '';
      if (patch.includes('@@')) diffEl.style.minHeight = `${patch.split('\n').length * ROW_PX}px`;
      lazyObserver.observe(detailsEl);
    } else {
      requestAnimationFrame(drawNow);
    }
  }, [open]);

  useEffect(() => {
    const diffEl = diffRef.current;
    if (!diffEl || !drawnRef.current) return;
    const cur = latestRef.current;
    const lost = syncThreadsInDiff(diffEl, cur.lineThreads, cur.view, cur.actions);
    setLostThreads(lost);
    if (cur.open) alignRows(diffEl);
  }, [sig, view]);

  return (
    <>
      {lostThreads.length > 0 && (
        <div>
          {lostThreads.map(item => (
            <div key={item.thread.key}>
              <div class="text-base-content/60 mt-1 text-sm">{item.label}</div>
              <ThreadBox thread={item.thread} view={view} actions={actions} />
            </div>
          ))}
        </div>
      )}
      <div class="__ad-diff-view" data-diff-view="1" ref={diffRef} />
    </>
  );
}
