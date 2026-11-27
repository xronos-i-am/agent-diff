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
import {fragmentOf, type SelectedSpan, type TalkApi} from '../talk.ts';
import type {Side} from '../types.ts';

export interface PickedSelection extends SelectedSpan {
  rows: HTMLTableRowElement[];
  thread?: number;
  context?: string;
  range?: Range;
  fallbackRect?: DOMRect;
}

// Смещение точки выделения от начала текста строки кода; null — точки в строке кода нет
function pointOffset(tr: Element, node: Node, offset: number): number | null {
  const ctn = tr.querySelector('.d2h-code-line-ctn');
  if (!ctn) return null;
  const length = (ctn.textContent || '').length;
  if (!ctn.contains(node)) {
    // Точка в номере строки или в поле +/−: до текста кода — его начало, после — конец
    const pos = ctn.compareDocumentPosition(node);
    if (pos & Node.DOCUMENT_POSITION_PRECEDING) return 0;
    if (pos & Node.DOCUMENT_POSITION_FOLLOWING) return length;
    return null;
  }
  const r = document.createRange();
  r.setStart(ctn, 0);
  r.setEnd(node, offset);
  return r.toString().length;
}

// Колонки и фрагмент для граничных строк выделения. Строка, где выделение началось в самом её конце или
// кончилось в самом начале, ничего не захватывает и выпадает: её место занимает край соседней.
function selectedFragment(
  range: Range,
  rows: HTMLTableRowElement[],
): {rows: HTMLTableRowElement[]; start_col: number; end_col: number; fragment: string} | null {
  let kept = [...rows];
  let s = pointOffset(kept[0], range.startContainer, range.startOffset);
  let e = pointOffset(kept[kept.length - 1], range.endContainer, range.endOffset);
  if (s === null || e === null) return null;
  if (e === 0 && kept.length > 1) {
    kept = kept.slice(0, -1);
    e = rowCodeText(kept[kept.length - 1]).length;
  }
  if (s === rowCodeText(kept[0]).length && kept.length > 1) {
    kept = kept.slice(1);
    s = 0;
  }
  const first = rowCodeText(kept[0]);
  const last = rowCodeText(kept[kept.length - 1]);
  const startCol = s + 1;
  const endCol = e;
  if (startCol < 1 || startCol > first.length) return null;
  if (endCol > last.length || startCol > endCol) return null;
  return {
    rows: kept,
    start_col: startCol,
    end_col: endCol,
    fragment: fragmentOf(kept.map(rowCodeText).join('\n'), startCol, endCol),
  };
}

export function pickSelection(talk: TalkApi): PickedSelection | null {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.anchorNode || !sel.focusNode) return null;
  const el = (n: Node) => (n.nodeType === 1 ? (n as Element) : n.parentElement);
  const range = sel.rangeCount ? sel.getRangeAt(0).cloneRange() : undefined;
  // Начало и конец Range идут в порядке документа, даже когда выделение тянули назад
  const a = el(range ? range.startContainer : sel.anchorNode)?.closest('[data-diff-row]');
  const b = el(range ? range.endContainer : sel.focusNode)?.closest('[data-diff-row]');
  const pane = a?.closest('[data-diff-pane]');
  if (!pane || !a || !b || b.closest('[data-diff-pane]') !== pane) return null;
  const block = pane.closest('[data-file-card]') as HTMLElement | null;
  if (!block) return null;
  const panes = [...block.querySelectorAll('[data-diff-pane]')];
  const sideIdx = panes.indexOf(pane);
  const all = [...pane.querySelectorAll('[data-diff-row]')] as HTMLTableRowElement[];
  const [i1, i2] = [all.indexOf(a as HTMLTableRowElement), all.indexOf(b as HTMLTableRowElement)].sort((x, y) => x - y);
  const fallbackRect = range?.getBoundingClientRect();

  // Выделение в рендере вычитки — это строки исходника тех блоков, которых оно коснулось. Колонок нет:
  // символы markdown-рендера не соответствуют строке исходника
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
  // Границы по символам есть, только когда граница выделения пришлась на строку кода: служебная строка
  // (ханк, пустое место) их не даёт, и фрагмент остаётся строками целиком
  const picked = range && a === rows[0] && b === rows[rows.length - 1] ? selectedFragment(range, rows) : null;
  const kept = picked?.rows ?? rows;
  const file = fileCardIndex(block);
  const side: Side = sideIdx === 0 ? 'old' : 'new';
  return {
    ...talk.select({
      file,
      side,
      start: lineNum(kept[0]),
      end: lineNum(kept[kept.length - 1]),
      code: kept.map(rowCodeText).join('\n'),
      ...(picked ? {start_col: picked.start_col, end_col: picked.end_col, fragment: picked.fragment} : {}),
    }),
    rows: kept,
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

// Просьба, которую кнопка подставляет в поле: одно и то же действие не набирают руками
const DELETE_REQUEST_TEXT = 'Удали выделенный фрагмент';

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
  // Есть выделение, к которому относится просьба: у нового сообщения это строки, у ответа и правки — нет
  canRequestDelete?: boolean;
  // Правка уже отправленного сообщения: прежний текст в поле, кнопка «Сохранить» и подпись правки
  edit?: {text: string} | null;
  // Режим фидбека: поле стоит у кнопки тулбара, а не у выделенных строк
  feedback?: boolean;
  onOpenFromButton: () => void;
  // direct — отправка фидбека сразу в issue, без черновика на просмотр
  onSend: (text: string, opts?: {direct?: boolean}) => void;
  onCancel: () => void;
}

export function AskPopover({
  buttonVisible,
  askOpen,
  title,
  code,
  reference,
  agentOff,
  canRequestDelete = false,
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

  const submit = (direct = false) => {
    const trimmed = taRef.current?.value.trim() || '';
    if (!trimmed || agentOff) return;
    onSend(trimmed, direct ? {direct: true} : undefined);
  };

  // Кнопка подставляет просьбу, а не отправляет: человек дополняет её или жмёт ^ ⏎. Набранное не теряется —
  // просьба встаёт новой строкой; если она уже стоит отдельной строкой, второй раз не дописывается
  const fillDeleteRequest = () => {
    const ta = taRef.current;
    if (!ta) return;
    const value = ta.value;
    const present = value.split('\n').some(line => line.trim() === DELETE_REQUEST_TEXT);
    if (!value.trim()) ta.value = DELETE_REQUEST_TEXT;
    else if (!present) ta.value = `${value.endsWith('\n') ? value : `${value}\n`}${DELETE_REQUEST_TEXT}`;
    ta.focus({preventScroll: true});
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
            submit(feedback);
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
        {canRequestDelete && (
          <button
            type="button"
            class="btn btn-sm btn-ghost text-sm mb-1.5 -ml-1"
            data-a="delete-selection"
            onClick={fillDeleteRequest}
          >
            Удалить выделенный фрагмент
          </button>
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
            onClick={() => submit(feedback)}
          >
            {feedback ? 'Создать issue' : edit ? 'Сохранить' : 'Отправить агенту'}
            <span
              data-ask-keys="1"
              class="rounded-md bg-base-100 px-1.5 py-0.5 font-mono text-sm leading-none"
              aria-hidden="true"
            >
              {submitHotkey.label}
            </span>
          </button>
          {feedback && (
            <button
              type="button"
              class="btn btn-sm text-base"
              data-a="draft"
              disabled={Boolean(agentOff)}
              onClick={() => submit()}
            >
              Черновик
            </button>
          )}
          <button type="button" class="btn btn-sm text-base" data-a="cancel" onClick={onCancel}>
            Отмена
          </button>
          <span class="ml-auto text-xs text-base-content/60">Esc — отмена</span>
        </div>
      </div>
    </>
  );
}
