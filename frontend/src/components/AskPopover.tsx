// Поповер ввода комментария (#ask) и плавающая кнопка (#ask-btn) с позиционированием через @floating-ui/dom.
import {
  autoUpdate,
  computePosition,
  flip,
  offset,
  type Placement,
  type ReferenceElement,
  shift,
} from '@floating-ui/dom';
import type {RefObject} from 'preact';
import {useLayoutEffect, useRef} from 'preact/hooks';
import {lineNum} from '../diffDom.ts';
import type {SelectedSpan, TalkApi} from '../talk.ts';
import type {Side} from '../types.ts';

export interface PickedSelection extends SelectedSpan {
  rows: HTMLTableRowElement[];
  thread?: string | number;
  context?: string;
  range?: Range;
  fallbackRect?: DOMRect;
}

export function pickSelection(talk: TalkApi): PickedSelection | null {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.anchorNode || !sel.focusNode) return null;
  const el = (n: Node) => (n.nodeType === 1 ? (n as Element) : n.parentElement);
  const a = el(sel.anchorNode)?.closest('tr');
  const b = el(sel.focusNode)?.closest('tr');
  const pane = a?.closest('.d2h-file-side-diff');
  if (!pane || !a || !b || b.closest('.d2h-file-side-diff') !== pane) return null;
  const block = pane.closest('details.file');
  if (!block) return null;
  const panes = [...block.querySelectorAll('.d2h-file-side-diff')];
  const sideIdx = panes.indexOf(pane);
  const all = [...pane.querySelectorAll('tbody tr')] as HTMLTableRowElement[];
  const [i1, i2] = [all.indexOf(a), all.indexOf(b)].sort((x, y) => x - y);
  const range = sel.rangeCount ? sel.getRangeAt(0).cloneRange() : undefined;
  const fallbackRect = range?.getBoundingClientRect();

  // Выделение в рендере вычитки — это строки исходника тех блоков, которых оно коснулось
  if (sideIdx === 0 && block.querySelector('.doc-row')) {
    const hit = all.slice(i1, i2 + 1).filter(tr => tr.dataset.from);
    if (!hit.length) return null;
    const start = +(hit[0].dataset.from || '0');
    const end = +(hit[hit.length - 1].dataset.to || '0');
    const rall = [...panes[1].querySelectorAll('tbody tr')] as HTMLTableRowElement[];
    const rrows = rall.filter(tr => {
      const n = lineNum(tr);
      return n !== null && n >= start && n <= end;
    });
    if (!rrows.length) return null;
    return {
      ...talk.select({
        file: +block.id.slice(1),
        side: 'new',
        start,
        end,
        code: rrows.map(tr => tr.querySelector('.d2h-code-line-ctn')?.textContent || '').join('\n'),
      }),
      rows: [...hit, ...rrows],
      range,
      fallbackRect,
    };
  }

  const rows = all.slice(i1, i2 + 1).filter(tr => lineNum(tr) !== null);
  if (!rows.length) return null;
  const file = +block.id.slice(1);
  const side: Side = sideIdx === 0 ? 'old' : 'new';
  return {
    ...talk.select({
      file,
      side,
      start: lineNum(rows[0]),
      end: lineNum(rows[rows.length - 1]),
      code: rows.map(tr => tr.querySelector('.d2h-code-line-ctn')?.textContent || '').join('\n'),
    }),
    rows,
    range,
    fallbackRect,
  };
}

export function selectionReference(picked: PickedSelection): ReferenceElement {
  const {range, rows, fallbackRect} = picked;
  return {
    getBoundingClientRect: () => {
      if (range) {
        const r = range.getBoundingClientRect();
        if (r.width || r.height) return r;
      }
      return rows[0]?.getBoundingClientRect() ?? fallbackRect ?? new DOMRect();
    },
    getClientRects: () => (range ? range.getClientRects() : []),
    contextElement: rows[0],
  };
}

function useFloatingPosition(
  active: boolean,
  reference: ReferenceElement | null,
  floatingRef: RefObject<HTMLElement | null>,
  placement: Placement = 'bottom-start',
) {
  useLayoutEffect(() => {
    const floating = floatingRef.current;
    if (!active || !reference || !floating) return;
    let disposed = false;
    const update = () => {
      computePosition(reference, floating, {
        placement,
        middleware: [offset(8), flip(), shift({padding: 8})],
      }).then(({x, y}) => {
        if (disposed) return;
        floating.style.left = `${x}px`;
        floating.style.top = `${y}px`;
      });
    };
    update();
    const cleanup = autoUpdate(reference, floating, update);
    return () => {
      disposed = true;
      cleanup();
    };
  }, [active, reference, placement]);
}

export interface AskPopoverProps {
  buttonVisible: boolean;
  askOpen: boolean;
  title: string;
  code: string;
  reference: ReferenceElement | null;
  agentOff: string | null;
  onOpenFromButton: () => void;
  onSend: (text: string) => void;
  onCancel: () => void;
}

export function AskPopover({
  buttonVisible,
  askOpen,
  title,
  code,
  reference,
  agentOff,
  onOpenFromButton,
  onSend,
  onCancel,
}: AskPopoverProps) {
  const btnRef = useRef<HTMLButtonElement>(null);
  const askRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  useFloatingPosition(buttonVisible && !askOpen, reference, btnRef, 'bottom-start');
  useFloatingPosition(askOpen, reference, askRef, 'bottom-start');

  useLayoutEffect(() => {
    if (!askOpen || !taRef.current) return;
    taRef.current.value = '';
    taRef.current.focus({preventScroll: true});
  }, [askOpen, title]);

  const submit = () => {
    const trimmed = taRef.current?.value.trim() || '';
    if (!trimmed || agentOff) return;
    onSend(trimmed);
  };

  return (
    <>
      <button
        type="button"
        id="ask-btn"
        ref={btnRef}
        disabled={Boolean(agentOff)}
        style={{display: buttonVisible && !askOpen ? 'block' : 'none'}}
        onClick={onOpenFromButton}
      >
        💬 агенту
      </button>
      <div
        id="ask"
        role="dialog"
        aria-label="Комментарий к фрагменту"
        ref={askRef}
        style={{display: askOpen ? 'block' : 'none'}}
        onKeyDown={e => {
          if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            submit();
          } else if (e.key === 'Escape') {
            e.preventDefault();
            onCancel();
          }
        }}
      >
        <div class="where">{title}</div>
        <pre>{code}</pre>
        <textarea ref={taRef} placeholder="Комментарий к фрагменту" />
        <div class="actions">
          <button type="button" data-a="send" disabled={Boolean(agentOff)} onClick={submit}>
            Отправить агенту
          </button>
          <button type="button" data-a="cancel" onClick={onCancel}>
            Отмена
          </button>
          <span class="hint">Ctrl+Enter — отправить, Esc — отмена</span>
        </div>
      </div>
    </>
  );
}
