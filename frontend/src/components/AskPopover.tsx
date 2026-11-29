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
import type {Ref, RefObject} from 'preact';
import {useImperativeHandle, useLayoutEffect, useRef, useState} from 'preact/hooks';
import {readAsDataUrl} from '../browser.ts';
import {fileCardIndex, lineNum, rowCodeText} from '../diffDom.ts';
import {fragmentOf, type SelectedSpan, type TalkApi} from '../talk.ts';
import type {DiscussionAction, MessageImage, Side} from '../types.ts';
import {ImageThumb} from './ImageThumb.tsx';

export interface PickedSelection extends SelectedSpan {
  rows: HTMLTableRowElement[];
  thread?: number;
  // Первое локальное сообщение в импортированном треде PR/MR
  external_id?: string;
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

// Хоткей одной записью: плашка в кнопке, aria-имя и обработчик клавиш не разойдутся
interface Hotkey {
  label: string;
  aria: string;
  pressed: (e: KeyboardEvent) => boolean;
}

const submitHotkey: Hotkey = {
  label: '^ ⏎',
  aria: 'Control+Enter Meta+Enter',
  pressed: e => e.key === 'Enter' && (e.ctrlKey || e.metaKey),
};
const cancelHotkey: Hotkey = {
  label: 'Esc',
  aria: 'Escape',
  pressed: e => e.key === 'Escape',
};

// Плашка хоткея внутри кнопки: у отправки и отмены она одного вида; рамка отделяет значок
// от заливки кнопки, а заливки у подсказки нет — она выбивалась из мягкой кнопки (#113, #114)
const KEY_HINT_CLS = 'px-1.5 py-0.5 font-mono text-sm leading-none rounded border border-current/30';

function KeyHint({hotkey}: {hotkey: Hotkey}) {
  return (
    <span data-ask-keys="1" class={KEY_HINT_CLS} aria-hidden="true">
      {hotkey.label}
    </span>
  );
}

// Просьба, которую кнопка подставляет в поле: одно и то же действие не набирают руками
const DELETE_REQUEST_TEXT = 'Удали выделенный фрагмент';

// Отправка в мягкой primary-заливке с рамкой: голубой текст держит цвет кнопки, а в тёмной теме светлеет
// ради контраста; рамка делает её кнопкой, а не надписью
const SEND_BTN_CLS =
  'btn btn-sm btn-soft btn-primary border border-primary/40 bg-primary/20 text-primary dark:text-[color-mix(in_oklab,var(--color-primary)_60%,white)] hover:bg-primary/30 hover:border-primary/60 hover:shadow-none disabled:bg-base-content/10 disabled:text-base-content/20 text-base';

// Те же типы и лимиты, что проверяет сервер: подсказка до отправки не расходится с отказом после неё
const IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
const IMAGE_MIMES_BY_EXT: Record<string, string> = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  webp: 'image/webp',
  gif: 'image/gif',
};
const MAX_IMAGE_FILES = 10;
const MAX_IMAGE_BYTES = 10 * 1024 * 1024;
const MAX_IMAGES_BYTES = 25 * 1024 * 1024;
const megabytes = (bytes: number): string => `${Math.round(bytes / (1024 * 1024))} МБ`;

// Скриншот из буфера иногда приходит без MIME: тип берём из расширения, а содержимое всё равно проверит сервер
const mimeOf = (file: File): string =>
  file.type || IMAGE_MIMES_BY_EXT[file.name.split('.').pop()?.toLowerCase() ?? ''] || '';

// Размер уже прочитанной картинки по её data-URI: размер файла до вставки сервер считает сам
const dataUrlBytes = (url: string): number => {
  const comma = url.indexOf(',');
  if (comma < 0) return 0;
  const base64 = url.slice(comma + 1).replace(/\s/g, '');
  const padding = base64.endsWith('==') ? 2 : base64.endsWith('=') ? 1 : 0;
  return Math.max(0, Math.floor((base64.length * 3) / 4) - padding);
};

// Clipboard API нет в небезопасном контексте и старых браузерах — тогда остаётся событие paste от Ctrl+V
const clipboardApi = (): Clipboard | undefined => (navigator as unknown as {clipboard?: Clipboard}).clipboard;

// Императивный хэндл открытой формы: странице нужны черновик и возврат формы в кадр без чтения её DOM
export interface AskPopoverHandle {
  // В поле есть черновик: набранный текст или уже прикреплённые картинки
  hasDraft(): boolean;
  // Вернуть открытую форму в кадр и поставить курсор в поле
  bringIntoView(): void;
}

export interface AskPopoverProps {
  ref?: Ref<AskPopoverHandle>;
  buttonVisible: boolean;
  askOpen: boolean;
  title: string;
  code: string;
  reference: ReferenceElement | null;
  agentOff: string | null;
  // Есть выделение, к которому относится просьба: у нового сообщения это строки, у ответа и правки — нет
  canRequestDelete?: boolean;
  // Правка уже отправленного сообщения: прежний текст в поле, кнопка «Сохранить» и подпись правки
  edit?: {text: string; images: MessageImage[]} | null;
  // Режим фидбека: поле стоит у кнопки тулбара, а не у выделенных строк
  feedback?: boolean;
  onOpenFromButton: () => void;
  // action — что сделать с фидбеком: issue сразу или черновик на просмотр; images — вложения сообщения
  onSend: (text: string, opts?: {action?: DiscussionAction; images?: MessageImage[]}) => void;
  onCancel: () => void;
  // Почему вставка не добавила картинку — сообщением в общем тосте страницы
  onNotice?: (text: string) => void;
  // Клик по превью открывает лайтбокс страницы — тот же, что у вложений в треде
  onOpenImage?: (url: string) => void;
}

export function AskPopover({
  ref,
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
  onNotice,
  onOpenImage,
}: AskPopoverProps) {
  const btnRef = useRef<HTMLButtonElement>(null);
  const askRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);
  const initial = edit?.text ?? '';
  const [pending, setPending] = useState<MessageImage[]>([]);
  const pendingRef = useRef<MessageImage[]>([]);
  // Shift+Insert обычно сам даёт paste; таймер — запасной путь, если браузер его не прислал
  const shiftPasteTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const pasteSeenRef = useRef(false);

  useFloatingPosition(buttonVisible && !askOpen, reference, btnRef, 'bottom-start');
  useFloatingPosition(askOpen, reference, askRef, 'bottom-start');

  // Поле живёт в разметке формы, а страница спрашивает о черновике и возвращает форму в кадр через этот хэндл
  useImperativeHandle(
    // Хэндл нужен только странице: без ref форма работает как обычная
    ref as Ref<AskPopoverHandle>,
    () => ({
      hasDraft: () => Boolean(taRef.current?.value.trim() || pendingRef.current.length),
      bringIntoView: () => {
        askRef.current?.scrollIntoView({block: 'center'});
        taRef.current?.focus({preventScroll: true});
      },
    }),
    [],
  );

  useLayoutEffect(() => {
    if (!askOpen || !taRef.current) return;
    taRef.current.value = initial;
    taRef.current.focus({preventScroll: true});
    // Вложения принадлежат открытой форме: переход к другому треду начинает её с чистого листа
    pendingRef.current = [];
    setPending([]);
    // reference — якорь формы: переход к другому треду инициализирует поле заново, как у новой формы
    return () => clearTimeout(shiftPasteTimerRef.current);
  }, [askOpen, title, initial, reference]);

  // Основная кнопка фидбека сразу создаёт issue; у остальных режимов действия нет
  const primaryAction: DiscussionAction | undefined = feedback ? 'create_issue' : undefined;

  const submit = (action?: DiscussionAction) => {
    const trimmed = taRef.current?.value.trim() || '';
    const images = edit ? edit.images : pendingRef.current;
    if ((!trimmed && !images.length) || agentOff) return;
    onSend(trimmed, {action, images});
  };

  // Скриншот из буфера обмена: несколько файлов за вставку и несколько вставок подряд; в правке вложения
  // только показываются, а у фидбека они нужны агенту, чтобы увидеть проблему
  const addFiles = (files: File[]) => {
    if (edit || !files.length) return;
    const current = pendingRef.current;
    let total = current.reduce((sum, image) => sum + dataUrlBytes(image.url), 0);
    const accepted: Array<{file: File; mime: string}> = [];
    const reasons: string[] = [];
    for (const file of files) {
      const mime = mimeOf(file);
      if (!IMAGE_MIMES.has(mime)) {
        reasons.push('подходят только PNG, JPEG, WebP и GIF');
      } else if (current.length + accepted.length >= MAX_IMAGE_FILES) {
        reasons.push(`не больше ${MAX_IMAGE_FILES} изображений`);
        break;
      } else if (file.size > MAX_IMAGE_BYTES) {
        reasons.push(`файл больше ${megabytes(MAX_IMAGE_BYTES)}`);
      } else if (total + file.size > MAX_IMAGES_BYTES) {
        reasons.push(`всего больше ${megabytes(MAX_IMAGES_BYTES)}`);
      } else {
        total += file.size;
        accepted.push({file, mime});
      }
    }
    if (!accepted.length) {
      onNotice?.(`Изображения не добавлены: ${[...new Set(reasons)].join('; ')}`);
      return;
    }
    Promise.all(
      accepted.map(({file, mime}) => {
        // Пустой MIME у файла: читаем его как Blob объявленного типа, чтобы data-URI совпал с проверкой сервера
        const typed = file.type === mime ? file : new File([file], file.name, {type: mime});
        return readAsDataUrl(typed).then(url => ({url, mime, name: file.name || 'screenshot'}));
      }),
    )
      .then(images => {
        pendingRef.current = [...pendingRef.current, ...images];
        setPending(pendingRef.current);
        if (reasons.length) onNotice?.(`Вставлено не всё: ${[...new Set(reasons)].join('; ')}`);
      })
      .catch(() => onNotice?.('Изображение не прочитано из буфера обмена'));
  };

  const handlePaste = (e: ClipboardEvent) => {
    // Браузер сам прислал paste по Shift+Insert: запасной путь не нужен
    pasteSeenRef.current = true;
    clearTimeout(shiftPasteTimerRef.current);
    if (edit) return;
    const files = [...(e.clipboardData?.items ?? [])]
      .filter(item => item.kind === 'file')
      .map(item => item.getAsFile())
      .filter((file): file is File => file !== null);
    if (!files.length) return;
    // Текст из смешанного буфера дописываем в поле сами: preventDefault иначе потерял бы его
    const text = e.clipboardData?.getData('text/plain') ?? '';
    const ta = taRef.current;
    if (text && ta) {
      const start = ta.selectionStart ?? ta.value.length;
      const end = ta.selectionEnd ?? start;
      ta.setRangeText(text, start, end, 'end');
    }
    e.preventDefault();
    addFiles(files);
  };

  // Shift+Insert браузер обычно превращает в тот же paste, но если не превращает — читаем буфер сами
  const pasteFromClipboard = async () => {
    const api = clipboardApi();
    if (!api?.read) {
      onNotice?.('Буфер обмена недоступен: вставьте скриншот через Ctrl+V');
      return;
    }
    try {
      const entries = await api.read();
      const files: File[] = [];
      for (const entry of entries) {
        for (const type of entry.types) {
          if (!IMAGE_MIMES.has(type)) continue;
          const blob = await entry.getType(type);
          const ext = type === 'image/jpeg' ? 'jpg' : type.split('/')[1];
          files.push(new File([blob], `screenshot.${ext}`, {type}));
        }
      }
      addFiles(files);
    } catch {
      onNotice?.('Буфер обмена недоступен: вставьте скриншот через Ctrl+V');
    }
  };

  const removeImage = (index: number) => {
    pendingRef.current = pendingRef.current.filter((_, i) => i !== index);
    setPending(pendingRef.current);
  };

  // Заготовка подставляет просьбу, а не отправляет: человек дополняет её или жмёт ^ ⏎. Набранное не теряется —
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
        onPaste={handlePaste}
        onKeyDown={e => {
          if (submitHotkey.pressed(e)) {
            e.preventDefault();
            submit(primaryAction);
          } else if (e.key === 'Insert' && e.shiftKey && !edit) {
            // Обычно браузер сам превращает Shift+Insert в paste; если через мгновение его нет — читаем буфер
            pasteSeenRef.current = false;
            clearTimeout(shiftPasteTimerRef.current);
            shiftPasteTimerRef.current = setTimeout(() => {
              if (!pasteSeenRef.current) void pasteFromClipboard();
            }, 100);
          } else if (cancelHotkey.pressed(e)) {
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
          placeholder={
            feedback
              ? 'Опишите, что случилось · Ctrl+V / Shift+Insert — скриншот'
              : 'Текст сообщения · Ctrl+V / Shift+Insert — скриншот'
          }
        />
        {canRequestDelete && (
          <div class="flex flex-wrap gap-1.5 mt-1.5">
            <button
              type="button"
              class="rounded-full border border-dashed border-base-content/30 bg-base-200/60 px-2.5 py-0.5 text-xs text-base-content/60 hover:bg-base-200 hover:text-base-content cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-base-content/40"
              data-a="delete-selection"
              onClick={fillDeleteRequest}
            >
              {`+ «${DELETE_REQUEST_TEXT}»`}
            </button>
          </div>
        )}
        {pending.length > 0 && (
          <div class="flex flex-wrap gap-1.5 mt-1.5">
            {pending.map((img, i) => (
              <div key={`${img.url}-${i}`} class="relative">
                {/* Клик по картинке открывает лайтбокс, а удаляет вложение только соседний крестик */}
                <button
                  type="button"
                  class="p-0 border-0 bg-transparent"
                  title="Открыть изображение"
                  onClick={() => onOpenImage?.(img.url)}
                >
                  <ImageThumb image={img} small zoom dataAsk="pending" />
                </button>
                <button
                  type="button"
                  class="btn btn-xs btn-circle btn-error absolute -top-2 -right-2"
                  data-a="remove-image"
                  title="Убрать вложение"
                  aria-label="Убрать вложение"
                  onClick={() => removeImage(i)}
                >
                  ✕
                </button>
              </div>
            ))}
          </div>
        )}
        {edit?.images.length ? (
          <div class="flex flex-wrap gap-1.5 mt-1.5" data-ask-images-edit="1">
            {edit.images.map((img, i) => (
              <button
                type="button"
                key={`${img.url}-${i}`}
                class="p-0 border-0 bg-transparent"
                title="Открыть изображение"
                onClick={() => onOpenImage?.(img.url)}
              >
                <ImageThumb image={img} small zoom dataAsk="edit" />
              </button>
            ))}
          </div>
        ) : null}
        <div class="flex flex-wrap gap-2 items-center mt-1.5 pl-2">
          <button
            type="button"
            class={SEND_BTN_CLS}
            data-a="send"
            aria-keyshortcuts={submitHotkey.aria}
            disabled={Boolean(agentOff)}
            onClick={() => submit(primaryAction)}
          >
            {feedback ? 'Создать issue' : edit ? 'Сохранить' : 'Отправить агенту'}
            <KeyHint hotkey={submitHotkey} />
          </button>
          {feedback && (
            <button
              type="button"
              class="btn btn-sm text-base"
              data-a="draft"
              disabled={Boolean(agentOff)}
              onClick={() => submit('write_draft')}
            >
              Показать черновик
            </button>
          )}
          <button
            type="button"
            class="btn btn-sm text-base ml-auto"
            data-a="cancel"
            aria-keyshortcuts={cancelHotkey.aria}
            onClick={onCancel}
          >
            Отмена
            <KeyHint hotkey={cancelHotkey} />
          </button>
        </div>
      </div>
    </>
  );
}
