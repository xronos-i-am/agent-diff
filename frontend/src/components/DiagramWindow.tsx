// Окно большой диаграммы: копия уже отрисованного SVG (тема запечена в цвета), зум колесом к курсору
// и перетаскивание мышью. Mermaid заново не вызывается, поэтому окно открывается без мерцания.
import {useEffect, useLayoutEffect, useRef, useState} from 'preact/hooks';
import {clampPan, type DiagramFrame, type DiagramView, fitView, type Size, zoomAt} from '../diagramZoom.ts';
import {Modal} from './Modal.tsx';

export interface DiagramSource {
  svg: string;
  size: Size;
}

const viewportSize = (box: HTMLElement): Size => ({w: box.clientWidth, h: box.clientHeight});
const frameOf = (diagram: DiagramSource, box: HTMLElement): DiagramFrame => ({
  content: diagram.size,
  viewport: viewportSize(box),
});

export function DiagramWindow({diagram, onClose}: {diagram: DiagramSource | null; onClose: () => void}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<DiagramView>({scale: 1, x: 0, y: 0});
  const viewRef = useRef(view);
  viewRef.current = view;
  const dragRef = useRef<{x: number; y: number; view: DiagramView} | null>(null);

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
    dragRef.current = {x: e.clientX, y: e.clientY, view: viewRef.current};
    box.setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: PointerEvent) => {
    const drag = dragRef.current;
    const box = viewportRef.current;
    if (!drag || !box || !diagram) return;
    const moved = {scale: drag.view.scale, x: drag.view.x + e.clientX - drag.x, y: drag.view.y + e.clientY - drag.y};
    setView(clampPan(moved, frameOf(diagram, box)));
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
        onPointerUp={() => (dragRef.current = null)}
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
