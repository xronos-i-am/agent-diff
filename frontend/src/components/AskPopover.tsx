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
import {fileCardIndex, lineNum, rowCodeText} from '../diffDom.ts';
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
  const a = el(sel.anchorNode)?.closest('[data-diff-row]');
  const b = el(sel.focusNode)?.closest('[data-diff-row]');
  const pane = a?.closest('[data-diff-pane]');
  if (!pane || !a || !b || b.closest('[data-diff-pane]') !== pane) return null;
  const block = pane.closest('[data-file-card]') as HTMLElement | null;
  if (!block) return null;
  const panes = [...block.querySelectorAll('[data-diff-pane]')];
  const sideIdx = panes.indexOf(pane);
  const all = [...pane.querySelectorAll('[data-diff-row]')] as HTMLTableRowElement[];
  const [i1, i2] = [all.indexOf(a as HTMLTableRowElement), all.indexOf(b as HTMLTableRowElement)].sort((x, y) => x - y);
  const range = sel.rangeCount ? sel.getRangeAt(0).cloneRange() : undefined;
  const fallbackRect = range?.getBoundingClientRect();

  // Выделение в рендере вычитки — это строки исходника тех блоков, которых оно коснулось
  if (sideIdx === 0 && block.querySelector('[data-doc-row]')) {
    const hit = all.slice(i1, i2 + 1).filter(tr => tr.dataset.from);
    if (!hit.length) return null;
    const start = +(hit[0].dataset.from || '0');
    const end = +(hit[hit.length - 1].dataset.to || '0');
    const rall = [...panes[1].querySelectorAll('[data-diff-row]')] as HTMLTableRowElement[];
    const rrows = rall.filter(tr => {
      const n = lineNum(tr);
      return n !== null && n >= start && n <= end;
    });
    if (!rrows.length) return null;
    return {
      ...talk.select({
        file: fileCardIndex(block),
        side: 'new',
        start,
        end,
        code: rrows.map(rowCodeText).join('\n'),
      }),
      rows: [...hit, ...rrows],
      range,
      fallbackRect,
    };
  }

  const rows = all.slice(i1, i2 + 1).filter(tr => lineNum(tr) !== null);
  if (!rows.length) return null;
  const file = fileCardIndex(block);
  const side: Side = sideIdx === 0 ? 'old' : 'new';
  return {
    ...talk.select({
      file,
      side,
      start: lineNum(rows[0]),
      end: lineNum(rows[rows.length - 1]),
      code: rows.map(rowCodeText).join('\n'),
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

// Хоткей отправки одной записью: плашка в кнопке и обработчик клавиш не разойдутся
const submitHotkey = {
  label: '^ ⏎',
  pressed: (e: KeyboardEvent) => e.key === 'Enter' && (e.ctrlKey || e.metaKey),
};

// Отправка в мягкой primary-заливке с рамкой: голубой текст держит цвет кнопки, а в тёмной теме светлеет
// ради контраста; рамка отличает её от подсказки хоткея и делает кнопкой, а не надписью
const SEND_BTN_CLS =
  'btn btn-sm btn-soft btn-primary border border-primary/40 bg-primary/20 text-primary dark:text-[color-mix(in_oklab,var(--color-primary)_60%,white)] hover:bg-primary/30 hover:border-primary/60 hover:shadow-none disabled:bg-base-content/10 disabled:text-base-content/20 text-base';

export interface AskPopoverProps {
  buttonVisible: boolean;
  askOpen: boolean;
  title: string;
  code: string;
  reference: ReferenceElement | null;
  agentOff: string | null;
  // Правка уже отправленного сообщения: прежний текст в поле, кнопка «Сохранить» и подпись правки
  edit?: {text: string} | null;
  // Режим фидбека: поле стоит у кнопки тулбара, а не у выделенных строк
  feedback?: boolean;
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
  edit = null,
  feedback = false,
  onOpenFromButton,
  onSend,
  onCancel,
}: AskPopoverProps) {
  const btnRef = useRef<HTMLButtonElement>(null);
  const askRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const initial = edit?.text ?? '';

  useFloatingPosition(buttonVisible && !askOpen, reference, btnRef, 'bottom-start');
  useFloatingPosition(askOpen, reference, askRef, 'bottom-start');

  useLayoutEffect(() => {
    if (!askOpen || !taRef.current) return;
    taRef.current.value = initial;
    taRef.current.focus({preventScroll: true});
    // reference — якорь формы: переход к другому треду инициализирует поле заново, как у новой формы
  }, [askOpen, title, initial, reference]);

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
        class="btn btn-sm btn-primary text-base shadow-md absolute z-30"
        ref={btnRef}
        disabled={Boolean(agentOff)}
        style={{display: buttonVisible && !askOpen ? 'inline-flex' : 'none'}}
        onClick={onOpenFromButton}
      >
        💬 агенту
      </button>
      <div
        id="ask"
        role="dialog"
        aria-label={feedback ? 'Фидбек о скилле' : edit ? 'Правка сообщения' : 'Новое сообщение'}
        class="card bg-base-100 border border-base-content/20 rounded-lg p-2.5 shadow-xl absolute z-[31] w-[min(560px,calc(100vw-32px))]"
        ref={askRef}
        style={{display: askOpen ? 'block' : 'none'}}
        onKeyDown={e => {
          if (submitHotkey.pressed(e)) {
            e.preventDefault();
            submit();
          } else if (e.key === 'Escape') {
            e.preventDefault();
            onCancel();
          }
        }}
      >
        {title && (
          <div data-ask-where="1" class="font-mono text-sm text-base-content/60 mb-1.5">
            {title}
          </div>
        )}
        {code && (
          <pre class="max-h-40 overflow-auto mb-2 text-sm bg-base-200 border border-base-content/15 rounded-md p-1.5">
            {code}
          </pre>
        )}
        <textarea
          ref={taRef}
          data-ask-input="1"
          class="textarea w-full min-h-[70px] text-sm"
          placeholder={feedback ? 'Опишите, что случилось' : 'Текст сообщения'}
        />
        <div class="flex gap-2 items-center mt-1.5">
          <button
            type="button"
            class={SEND_BTN_CLS}
            data-a="send"
            aria-keyshortcuts="Control+Enter Meta+Enter"
            disabled={Boolean(agentOff)}
            onClick={submit}
          >
            {feedback ? 'Черновик' : edit ? 'Сохранить' : 'Отправить агенту'}
            <span
              data-ask-keys="1"
              class="rounded-md bg-base-100 px-1.5 py-0.5 font-mono text-sm leading-none"
              aria-hidden="true"
            >
              {submitHotkey.label}
            </span>
          </button>
          <button type="button" class="btn btn-sm text-base" data-a="cancel" onClick={onCancel}>
            Отмена
          </button>
          <span class="ml-auto text-xs text-base-content/60">Esc — отмена</span>
        </div>
      </div>
    </>
  );
}
