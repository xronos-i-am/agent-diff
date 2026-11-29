// Изолированный остров diff2html: ленивый рендер (IntersectionObserver), вычитка, expand и треды под строками.
import type {RefObject} from 'preact';
import {useEffect, useLayoutEffect, useMemo, useRef, useState} from 'preact/hooks';
import {
  alignRows,
  cleanupCommentRows,
  drawDiff,
  type LostThread,
  syncFreshInDiff,
  syncThreadsInDiff,
  threadSignature,
} from '../diffDom.ts';
import type {Thread} from '../talk.ts';
import type {AnalysisFile, PageData, Side} from '../types.ts';
import {type DiagramSource, DiagramWindow} from './DiagramWindow.tsx';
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

const freshSignature = (fresh?: number[]): string => (fresh || []).join(',');

// Копия отрисованной схемы с её натуральным размером: окно вписывает SVG, не вызывая mermaid заново
function diagramSource(svg: SVGSVGElement): DiagramSource | null {
  const box = svg.viewBox?.baseVal;
  const rect = svg.getBoundingClientRect();
  const size = {w: box?.width || rect.width, h: box?.height || rect.height};
  return size.w > 0 && size.h > 0 ? {svg: svg.outerHTML, size} : null;
}

function clearFindCopy(detailsEl: HTMLElement) {
  detailsEl.querySelector('[data-find-copy]')?.remove();
  delete detailsEl.dataset.copy;
}

function threadsSignature(threads: Thread[], view: boolean): string {
  return threads
    .filter(t => t.line !== null && t.line !== undefined)
    .map(t => threadSignature(t, view))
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
  const renderedPatchRef = useRef<string | null>(null);
  const renderedFreshRef = useRef<string>('');
  const [lostThreads, setLostThreads] = useState<LostThread[]>([]);
  const [diagram, setDiagram] = useState<DiagramSource | null>(null);

  const patch = file.patch || '';
  const freshKey = freshSignature(file.fresh);
  const lineThreads = useMemo(() => threads.filter(t => t.line !== null && t.line !== undefined), [threads]);
  const sig = useMemo(() => threadsSignature(lineThreads, view), [lineThreads, view]);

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
    renderedPatchRef.current = cur.file.patch || '';
    renderedFreshRef.current = freshSignature(cur.file.fresh);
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

  // Смена patch у уже отрисованного файла: открытый подменяем атомарно в useLayoutEffect (до paint),
  // свёрнутый сбрасываем до следующего раскрытия
  useLayoutEffect(() => {
    const detailsEl = detailsRef.current;
    const diffEl = diffRef.current;
    if (!detailsEl || !diffEl) return;
    if (!drawnRef.current) {
      if (renderedPatchRef.current !== null && renderedPatchRef.current !== patch) clearFindCopy(detailsEl);
      renderedPatchRef.current = patch;
      return;
    }
    if (renderedPatchRef.current === patch) return;
    if (!open) {
      drawnRef.current = false;
      delete detailsEl.dataset.drawn;
      clearFindCopy(detailsEl);
      cleanupCommentRows(diffEl);
      diffEl.innerHTML = '';
      renderedPatchRef.current = patch;
      return;
    }
    latestRef.current.file.view = undefined;
    redrawDiff();
  }, [patch, open]);

  // Смена только fresh-отметок без смены patch: обновляем атрибуты номеров строк без перерисовки diff2html
  useLayoutEffect(() => {
    const diffEl = diffRef.current;
    if (!diffEl || !drawnRef.current) return;
    if (renderedFreshRef.current === freshKey) return;
    renderedFreshRef.current = freshKey;
    syncFreshInDiff(diffEl, latestRef.current.file.fresh);
  }, [freshKey]);

  useEffect(() => {
    const detailsEl = detailsRef.current;
    const diffEl = diffRef.current;
    if (!detailsEl || !diffEl || !open) return;
    if (drawnRef.current) {
      alignRows(diffEl);
      return;
    }
    if (lazyObserver) {
      const curPatch = latestRef.current.file.patch || '';
      if (curPatch.includes('@@')) diffEl.style.minHeight = `${curPatch.split('\n').length * ROW_PX}px`;
      lazyObserver.observe(detailsEl);
    } else {
      requestAnimationFrame(drawNow);
    }
  }, [open]);

  // Точечная синхронизация тредов до paint: выполняется раньше useLayoutEffect родительского App,
  // чтобы App компенсировал итоговый сдвиг прокрутки за один кадр
  useLayoutEffect(() => {
    const diffEl = diffRef.current;
    if (!diffEl || !drawnRef.current) return;
    const cur = latestRef.current;
    const lost = syncThreadsInDiff(diffEl, cur.lineThreads, cur.view, cur.actions, cur.open);
    setLostThreads(lost);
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
      {/* biome-ignore lint/a11y/useKeyWithClickEvents lint/a11y/noStaticElementInteractions: превью схемы открывается только мышью */}
      <div
        class="__ad-diff-view"
        data-diff-view="1"
        ref={diffRef}
        onClick={e => {
          const host = (e.target as Element | null)?.closest?.('[data-mermaid]');
          const svg = host?.querySelector('svg');
          if (!(svg instanceof SVGSVGElement)) return;
          // Кликабельно само превью схемы, а не пустая полоса обёртки во всю ширину колонки
          const rect = svg.getBoundingClientRect();
          if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom)
            return;
          setDiagram(diagramSource(svg));
        }}
      />
      <DiagramWindow diagram={diagram} onClose={() => setDiagram(null)} />
    </>
  );
}
