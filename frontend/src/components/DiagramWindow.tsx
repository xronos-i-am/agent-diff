// Окно большой диаграммы: копия уже отрисованного SVG (тема запечена в цвета), зум колесом к курсору
// и перетаскивание мышью. Mermaid заново не вызывается, поэтому окно открывается без мерцания.
import {useEffect, useLayoutEffect, useRef, useState} from 'preact/hooks';
import {clampPan, type DiagramFrame, type DiagramView, fitView, type Size, zoomAt} from '../diagramZoom.ts';
import {type NavTarget, readNavTarget, resolveDiagramClick} from '../nav.ts';
import {Modal} from './Modal.tsx';

export interface DiagramSource {
  svg: string;
  size: Size;
}

// Копия отрисованной схемы с её натуральным размером: окно вписывает SVG, не вызывая mermaid заново
export function diagramSource(svg: SVGSVGElement): DiagramSource | null {
  const box = svg.viewBox?.baseVal;
  const rect = svg.getBoundingClientRect();
  const size = {w: box?.width || rect.width, h: box?.height || rect.height};
  return size.w > 0 && size.h > 0 ? {svg: svg.outerHTML, size} : null;
}

const DRAG_THRESHOLD_PX = 5;

const viewportSize = (box: HTMLElement): Size => ({w: box.clientWidth, h: box.clientHeight});
const frameOf = (diagram: DiagramSource, box: HTMLElement): DiagramFrame => ({
  content: diagram.size,
  viewport: viewportSize(box),
});

export function DiagramWindow({
  diagram,
  onClose,
  onNavigate,
}: {
  diagram: DiagramSource | null;
  onClose: () => void;
  onNavigate?: (target: NavTarget) => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<DiagramView>({scale: 1, x: 0, y: 0});
  const viewRef = useRef(view);
  viewRef.current = view;
  const dragRef = useRef<{
    x: number;
    y: number;
    view: DiagramView;
    dragged: boolean;
    nodeTarget: NavTarget | null;
  } | null>(null);

  // Открытие: модалка встаёт в top layer, после чего схема вписывается в измеренное окно
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    const box = viewportRef.current;
    if (!dialog) return;
    if (!diagram) {
      dragRef.current = null;
      if (dialog.open) dialog.close();
      return;
    }
    if (!dialog.open) dialog.showModal();
    if (box) setView(fitView(frameOf(diagram, box)));
  }, [diagram]);

  // Колесо (в том числе ctrl+колесо) зумит к курсору; слушатель нативный, чтобы отменить прокрутку страницы
  useEffect(() => {
    const box = viewportRef.current;
    if (!box || !diagram) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = box.getBoundingClientRect();
      const size = viewportSize(box);
      const point = {x: e.clientX - rect.left - size.w / 2, y: e.clientY - rect.top - size.h / 2};
      const factor = Math.exp(-e.deltaY * 0.002);
      setView(cur => zoomAt(cur, frameOf(diagram, box), factor, point));
    };
    box.addEventListener('wheel', onWheel, {passive: false});
    return () => box.removeEventListener('wheel', onWheel);
  }, [diagram]);

  // Двойной клик возвращает вписанный вид
  const refit = () => {
    const box = viewportRef.current;
    if (!diagram || !box) return;
    setView(fitView(frameOf(diagram, box)));
  };

  const onPointerDown = (e: PointerEvent) => {
    if (e.button !== 0 || !diagram) return;
    const box = viewportRef.current;
    if (!box) return;
    const nodeEl = (e.target as Element | null)?.closest?.('[data-nav-node]') ?? null;
    dragRef.current = {
      x: e.clientX,
      y: e.clientY,
      view: viewRef.current,
      dragged: false,
      nodeTarget: readNavTarget(nodeEl),
    };
    box.setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: PointerEvent) => {
    const drag = dragRef.current;
    const box = viewportRef.current;
    if (!drag || !box || !diagram) return;
    const dx = e.clientX - drag.x;
    const dy = e.clientY - drag.y;
    if (!drag.dragged && Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) drag.dragged = true;
    const moved = {scale: drag.view.scale, x: drag.view.x + dx, y: drag.view.y + dy};
    setView(clampPan(moved, frameOf(diagram, box)));
  };

  const onPointerUp = () => {
    const drag = dragRef.current;
    dragRef.current = null;
    if (!drag) return;
    const action = resolveDiagramClick({
      inWindow: true,
      interactive: Boolean(onNavigate),
      isExpandButton: false,
      nodeTarget: drag.nodeTarget,
      inSvgBounds: true,
      wasDragged: drag.dragged,
    });
    if (action.kind === 'navigate') {
      if (action.closeWindow) {
        // Закрываем <dialog> синхронно до прокрутки, чтобы возврат фокуса браузером на триггер не уводил экран назад
        if (dialogRef.current?.open) dialogRef.current.close();
        onClose();
      }
      onNavigate?.(action.target);
    }
  };

  return (
    <Modal
      dialogRef={dialogRef}
      attrs={{'data-diagram-window': '1'}}
      closeData="close-diagram"
      closeLabel="Закрыть диаграмму"
      boxClass="h-[85vh]"
      onClose={onClose}
    >
      {/* biome-ignore lint/a11y/noStaticElementInteractions: окно управляется только мышью — колесом и перетаскиванием */}
      <div
        ref={viewportRef}
        data-diagram-viewport="1"
        class="relative h-full overflow-hidden rounded-md bg-base-200/40 cursor-grab active:cursor-grabbing touch-none select-none"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => (dragRef.current = null)}
        onDblClick={refit}
        onDragStart={e => e.preventDefault()}
      >
        {diagram && (
          <div
            class="__ad-diagram-canvas absolute top-1/2 left-1/2"
            style={{
              width: `${diagram.size.w}px`,
              height: `${diagram.size.h}px`,
              margin: `${-diagram.size.h / 2}px 0 0 ${-diagram.size.w / 2}px`,
              transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`,
            }}
            dangerouslySetInnerHTML={{__html: diagram.svg}}
          />
        )}
      </div>
    </Modal>
  );
}
