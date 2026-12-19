// Корневой компонент страницы: состояние данных, переписка, панель, поповеры и живая связь с сервером.
import type {ReferenceElement} from '@floating-ui/dom';
import {Fragment} from 'preact';
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState} from 'preact/hooks';
import {copyText, inlineImages, postJson, saveExportedHtml} from '../browser.ts';
import {
  alignRows,
  anchorLookup,
  fileCardIndex,
  firstVisibleCodeLine,
  firstVisibleDiffRow,
  firstVisibleReadingEl,
  firstVisibleThread,
  flash,
  hljs,
  jumpToFileLine,
  jumpToMoveRows,
  lineNum,
  queueFindCopies,
  rowCodeText,
  showMatch,
} from '../diffDom.ts';
import {
  buildReadingList,
  clampSplit,
  computeInitialOpen,
  displayGroups,
  docMode,
  fileOpenKey,
  mergeOpenState,
  type PanelTab,
  pageMode,
  pairSide,
  sidePath,
  where,
} from '../format.ts';
import {MD_CODE_PENDING} from '../markup.ts';
import {markup} from '../markupInstance.ts';
import {diagramTheme, renderDiagram} from '../mermaid.ts';
import {
  bindDiagramNodes,
  executeNavigation,
  linkifyCodeRefs,
  type NavTarget,
  readNavTarget,
  resolveDiagramClick,
} from '../nav.ts';
import {captureLogicalAnchor, type LogicalAnchor, remapLineByLines, resolveScrollDelta} from '../scrollAnchor.ts';
import {createSession, type SessionApi} from '../session.ts';
import type {Thread, UnreadMessage} from '../talk.ts';
import * as fileToc from '../toc.ts';
import type {CategoryKey, DiscussionAction, MessageImage, PageData, Side} from '../types.ts';
import {
  AskPopover,
  type AskPopoverHandle,
  DELETE_FILE_REQUEST,
  DELETE_SELECTION_REQUEST,
  type PickedSelection,
  pickSelection,
  selectionReference,
} from './AskPopover.tsx';
import {type DiagramSource, DiagramWindow, diagramSource} from './DiagramWindow.tsx';
import type {DiffHandle} from './DiffIsland.tsx';
import {FileCard, SCROLL_MT} from './FileCard.tsx';
import {ImageLightbox} from './ImageLightbox.tsx';
import {CODE_CLS, Markdown} from './Markdown.tsx';
import {Panel} from './Panel.tsx';
import {type ThreadActions, ThreadBox} from './ThreadView.tsx';
import {Toast, type ToastItem} from './Toast.tsx';
import {setBarHeight, Toolbar} from './Toolbar.tsx';

const UNREAD_TOAST_MS = 8000;

// Отправка и фиксированные просьбы не несут выделения строк: прежнее выделение страницы здесь только мешает
const clearSelection = () => window.getSelection()?.removeAllRanges();

// Цель удержания экрана: элемент у верхней видимой границы и его top до переливки
interface AnchorTarget {
  el: Element;
  top: number;
}

// Якорь — цели от точной к грубой: блок чтения, строка диффа, карточка файла
type ScrollAnchor = AnchorTarget[];

// Цели для перетаскивания разделителя: в вычитке точная цель — блок документа, потому что высокая строка-
// документ не показывает, где кончился текст; запасная — строка диффа. Если блок документа начинается ниже
// видимой строки исходника (например, читатель в середине длинного блока кода справа), приоритет у строки
function readingTargets(card: Element, barBottom: number): AnchorTarget[] {
  const block = firstVisibleReadingEl(card, barBottom);
  const row = firstVisibleDiffRow(card, barBottom);
  const blockTop = block?.getBoundingClientRect().top;
  const rowTop = row?.getBoundingClientRect().top;
  const targets: AnchorTarget[] = [];
  const rowCloser =
    block && row && blockTop !== undefined && rowTop !== undefined && blockTop > barBottom && rowTop < blockTop;
  if (rowCloser) {
    targets.push({el: row, top: rowTop});
    targets.push({el: block, top: blockTop});
    return targets;
  }
  if (block && blockTop !== undefined) targets.push({el: block, top: blockTop});
  if (row && row !== block && rowTop !== undefined) targets.push({el: row, top: rowTop});
  return targets;
}

// Якорь у верхней видимой границы: pick выбирает цели внутри открытой карточки, карточка — последний запас
function captureAnchor(pick: (card: Element, barBottom: number) => AnchorTarget[]): ScrollAnchor | null {
  if (window.scrollY <= 0) return null;
  const barBottom = document.getElementById('barhost')?.getBoundingClientRect().bottom ?? 0;
  const main = document.getElementById('app');
  if (!main) return null;
  const blocks = main.querySelectorAll<HTMLElement>('[data-file-card], [data-section-heading], #general, #env, #out');
  for (const block of blocks) {
    const rect = block.getBoundingClientRect();
    if (rect.height <= 0 || rect.bottom <= barBottom) continue;
    if (
      block.hasAttribute('data-file-card') &&
      block.hasAttribute('data-open') &&
      block.hasAttribute('data-drawn') &&
      rect.top < barBottom
    ) {
      const inner = pick(block, barBottom);
      if (inner.length) return [...inner, {el: block, top: rect.top}];
    }
    return [{el: block, top: rect.top}];
  }
  return null;
}

const captureReadingAnchor = () => captureAnchor(readingTargets);

// Возврат экрана к первой уцелевшей цели: перерисовка могла унести точный элемент. Округление до пикселя
// отдаётся вызывающему остатком: иначе дробное смещение каждый кадр перетаскивания уводит экран в одну сторону.
// Если скролл упёрся в край документа (0 или дно), остаток сбрасывается, чтобы не копить нескомпенсированный сдвиг
function restoreAnchor(anchor: ScrollAnchor, remainder = 0): number {
  for (const target of anchor) {
    if (!target.el.isConnected) continue;
    const want = window.scrollY + target.el.getBoundingClientRect().top - target.top + remainder;
    const next = Math.round(want);
    if (next !== window.scrollY) window.scrollTo(0, next);
    return Math.abs(want - window.scrollY) > 1 ? 0 : want - window.scrollY;
  }
  return remainder;
}

// Логический якорь перерисовки: видимый Тред в любой видимой карточке, иначе строка кода или карточка
// первого видимого файла. Пересобранная разметка диффа не сохраняет прежнюю строку <tr>, поэтому
// запоминается место, а не элемент
function captureLogical(): LogicalAnchor | null {
  if (window.scrollY <= 0) return null;
  const barBottom = document.getElementById('barhost')?.getBoundingClientRect().bottom ?? 0;
  const viewport = window.innerHeight || document.documentElement.clientHeight;
  const main = document.getElementById('app');
  if (!main) return null;
  let line: LogicalAnchor | null = null;
  let card: LogicalAnchor | null = null;
  for (const cardEl of main.querySelectorAll<HTMLElement>('[data-file-card]')) {
    const rect = cardEl.getBoundingClientRect();
    if (rect.height <= 0 || rect.bottom <= barBottom || rect.top >= viewport) continue;
    const filePath = cardEl.dataset.path || '';
    if (!filePath) continue;
    // Открытый разговор важнее строки: он остаётся на своей экранной координате
    const thread = firstVisibleThread(cardEl, barBottom);
    if (thread && thread.top < viewport) {
      return captureLogicalAnchor({filePath, cardTop: rect.top, visibleThread: thread, visibleLine: null});
    }
    if (!card) card = captureLogicalAnchor({filePath, cardTop: rect.top, visibleThread: null, visibleLine: null});
    if (line) continue;
    // Свёрнутая карточка строк не показывает: видимую строку ищем в следующей
    const found = firstVisibleCodeLine(cardEl, barBottom);
    if (found && found.top < viewport) {
      line = captureLogicalAnchor({filePath, cardTop: rect.top, visibleThread: null, visibleLine: found});
    }
  }
  return line ?? card;
}

// Карточка файла по пути: после перерисовки данные уже новые, а путь файла остаётся тем же
const fileCard = (path: string) =>
  [...document.querySelectorAll<HTMLElement>('[data-file-card]')].find(card => card.dataset.path === path) ?? null;

// Строки файлов до и после перерисовки: по ним видимая строка кода переезжает на своё новое место
function lineRemaps(before: PageData, after: PageData): Map<string, {old: string[]; next: string[]}> {
  const pairs = new Map<string, {old: string[]; next: string[]}>();
  for (const f of before.files) {
    const path = fileToc.filePath(f);
    const next = after.files.find(x => fileToc.filePath(x) === path || (f.old !== null && x.old === f.old));
    if (next) pairs.set(path, {old: f.lines || [], next: next.lines || []});
  }
  return pairs;
}

// Начало сообщения в кадре: по нему сообщение считается прочитанным. Панель тредов — навигация, её блоки
// адреса непрочитанного не несут и сюда не попадают
const startInFrame = (top: number) => top >= 0 && top < window.innerHeight;

function atTopInFrame(id: number): boolean {
  const el = document.querySelector(`[data-msg-id="${id}"]`);
  // Свёрнутый файл держит блок в разметке, но не показывает его: нулевой прямоугольник — не кадр
  if (!el?.getClientRects().length) return false;
  return startInFrame(el.getBoundingClientRect().top);
}

const wide = () => matchMedia('(min-width: 1280px)').matches;
const BOX_CLS = 'bg-base-200 border border-base-content/15 rounded-md px-3 py-2 my-3';
const SECTION_H2 = 'text-[19px] font-bold mt-8 mb-1 pt-2 border-t border-base-content/15';

type WindowWithContract = Window & {
  D?: PageData;
  rebuild?: (data: PageData) => void;
};

function ReadingLink({index, title, count}: {index: number; title: string; count: number}) {
  return (
    <>
      <a href={`#g${index}`} class="text-primary hover:underline">
        {title}
      </a>{' '}
      <span class="text-base-content/60">({count})</span>
    </>
  );
}

function ReadingOrder({groups, hasMech}: {groups: PageData['ann']['groups']; hasMech: boolean}) {
  const entries = buildReadingList(groups);
  return (
    <ol class="list-decimal pl-5 m-0">
      {entries.map((entry, idx) =>
        entry.kind === 'item' ? (
          <li key={`i-${entry.index}`}>
            <ReadingLink index={entry.index} title={entry.title} count={entry.count} />
          </li>
        ) : (
          <li key={`t-${idx}`}>
            {entry.title}
            <ol class="list-decimal pl-5 m-0">
              {entry.items.map(sub => (
                <li key={sub.index}>
                  <ReadingLink index={sub.index} title={sub.title} count={sub.count} />
                </li>
              ))}
            </ol>
          </li>
        ),
      )}
      {hasMech && (
        <li>
          <a href="#mech" class="text-primary hover:underline">
            Механика
          </a>
        </li>
      )}
    </ol>
  );
}

export interface AppProps {
  initialData: PageData;
  categories: Record<CategoryKey, string>;
}

interface AskState {
  buttonVisible: boolean;
  open: boolean;
  title: string;
  code: string;
  picked: PickedSelection | null;
  reference: ReferenceElement | null;
  // Правка отправленного, но не полученного агентом сообщения: его номер, прежний текст и вложения
  edit: {message: number; text: string; images: MessageImage[]} | null;
  // Фидбек: якорь — кнопка тулбара, а не выделение строк, и ждать слушающего агента не нужно
  feedback?: boolean;
}

const EMPTY_ASK: AskState = {
  buttonVisible: false,
  open: false,
  title: '',
  code: '',
  picked: null,
  reference: null,
  edit: null,
};

// Заготовка об удалении: у фрагмента и у файла целиком (новое сообщение или ответ в тред файла) — свой текст
function askDeleteRequest(ask: AskState): string | null {
  const p = ask.picked;
  if (!p || ask.edit || ask.feedback) return null;
  if (p.rows.length) return DELETE_SELECTION_REQUEST;
  if (p.file >= 0 && p.path && (p.start === null || p.start === undefined) && (p.end === null || p.end === undefined)) {
    return DELETE_FILE_REQUEST;
  }
  return null;
}

export function App({initialData, categories}: AppProps) {
  const view = Boolean(initialData.exported);
  const [data, setData] = useState<PageData>(initialData);
  const [talkTick, setTalkTick] = useState(0);
  const [panelOpen, setPanelOpen] = useState(false);
  const [panelTab, setPanelTab] = useState<PanelTab>('talk');
  const [folded, setFolded] = useState<Set<string>>(() => new Set());
  const [curPath, setCurPath] = useState<string | null>(null);
  const [lastOpened, setLastOpened] = useState<number | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [unreadToasts, setUnreadToasts] = useState<UnreadMessage[]>([]);
  const [ask, setAsk] = useState<AskState>(EMPTY_ASK);
  // Адрес картинки, открытой в лайтбоксе; null — он закрыт
  const [lightbox, setLightbox] = useState<string | null>(null);
  // Схема Mermaid, открытая в Окне диаграммы на странице Разбора; null — окно закрыто
  const [diagram, setDiagram] = useState<DiagramSource | null>(null);

  const initialOpen = useMemo(() => computeInitialOpen(initialData, categories), [initialData, categories]);
  const [openByKey, setOpenByKey] = useState<Map<string, boolean>>(() => initialOpen);
  const scrollAnchorRef = useRef<LogicalAnchor | null>(null);
  // Строки файлов до и после перерисовки: по ним видимая строка кода переносится на новое место
  const scrollLinesRef = useRef<Map<string, {old: string[]; next: string[]}>>(new Map());
  const askPopoverRef = useRef<AskPopoverHandle>(null);

  const dataRef = useRef(data);
  dataRef.current = data;
  const openByKeyRef = useRef(openByKey);
  openByKeyRef.current = openByKey;
  const askRef = useRef(ask);
  askRef.current = ask;
  const panelOpenRef = useRef(panelOpen);
  panelOpenRef.current = panelOpen;
  const layoutRef = useRef<HTMLDivElement>(null);
  // Идёт перетаскивание разделителя колонок: mouseup под ним не открывает кнопку «агенту»
  const splitDragRef = useRef(false);

  const toastTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const unreadTimersRef = useRef<Map<number, ReturnType<typeof setTimeout>>>(new Map());
  // Номера сообщений агента, о которых страница уже сказала тостом: повторно о них не сообщает
  const announcedRef = useRef<Set<number>>(new Set());
  const fileHandlesRef = useRef<Map<number, DiffHandle>>(new Map());

  const bumpTalk = useCallback(() => setTalkTick(n => n + 1), []);

  const showToast = useCallback((text: string) => {
    setToastMsg(text);
    clearTimeout(toastTimerRef.current);
    toastTimerRef.current = setTimeout(() => setToastMsg(null), 3000);
  }, []);

  // Синхронизация со страницей живёт в session.ts: здесь только подписка на изменения и DOM-эффекты
  const sessionRef = useRef<SessionApi | null>(null);
  if (sessionRef.current === null) {
    sessionRef.current = createSession({
      initialData,
      post: postJson,
      isAskOpen: () => askRef.current.open,
      onBeforeRebuild: next => {
        scrollAnchorRef.current = captureLogical();
        scrollLinesRef.current = lineRemaps(dataRef.current, next);
        // Новые данные — новая разметка: прежний поповер и его кнопка к ней не относятся
        setAsk(EMPTY_ASK);
        setOpenByKey(prev => mergeOpenState(prev, next, categories));
      },
      onChange: () => {
        const next = sessionRef.current?.data ?? initialData;
        dataRef.current = next;
        setData(next);
        setTalkTick(n => n + 1);
      },
      onToast: showToast,
      isVisible: () => document.visibilityState === 'visible',
    });
  }
  const session = sessionRef.current;
  const talk = session.talk;

  const showImage = useCallback((url: string) => setLightbox(url), []);

  const removeUnreadToast = useCallback((id: number) => {
    const timer = unreadTimersRef.current.get(id);
    if (timer !== undefined) clearTimeout(timer);
    unreadTimersRef.current.delete(id);
    setUnreadToasts(list => list.filter(item => item.id !== id));
  }, []);

  const showUnreadToast = useCallback(
    (item: UnreadMessage) => {
      setUnreadToasts(list => (list.some(old => old.id === item.id) ? list : [...list, item]));
      const timer = setTimeout(() => removeUnreadToast(item.id), UNREAD_TOAST_MS);
      unreadTimersRef.current.set(item.id, timer);
    },
    [removeUnreadToast],
  );

  // Прочитано, когда начало сообщения попало в кадр при видимой вкладке: отметка и тост уходят вместе
  const markRead = useCallback(
    (ids: number[]) => {
      let changed = false;
      for (const id of ids) {
        if (!talk.markRead(id)) continue;
        changed = true;
        removeUnreadToast(id);
      }
      if (changed) bumpTalk();
    },
    [talk, bumpTalk, removeUnreadToast],
  );

  // Прокрутка возвращает в кадр сообщения, которые в него уже попадали: пересечение случилось раньше кадра,
  // и наблюдатель об этом не сообщит — непрочитанные проверяются сами
  const readVisibleUnread = useCallback(() => {
    if (document.visibilityState !== 'visible') return;
    const ids = talk.unread().flatMap(item => (atTopInFrame(item.id) ? [item.id] : []));
    if (ids.length) markRead(ids);
  }, [talk, markRead]);

  // Тост ловит момент прихода, но не для сообщения, которое уже в кадре: его страница сразу отмечает прочитанным.
  // Пришедшее при скрытой вкладке ждёт возврата, и отсчёт тоста начинается с показа
  const announceUnread = useCallback(() => {
    if (document.visibilityState !== 'visible') return;
    const fresh = talk.unread().filter(item => !announcedRef.current.has(item.id));
    if (!fresh.length) return;
    for (const item of fresh) announcedRef.current.add(item.id);
    const seen: number[] = [];
    for (const item of fresh) {
      if (atTopInFrame(item.id)) seen.push(item.id);
      else showUnreadToast(item);
    }
    if (seen.length) markRead(seen);
  }, [talk, markRead, showUnreadToast]);

  const registerHandle = useCallback((index: number, handle: DiffHandle | null) => {
    if (handle) fileHandlesRef.current.set(index, handle);
    else fileHandlesRef.current.delete(index);
  }, []);

  const setFileOpen = useCallback((index: number, open: boolean) => {
    const f = dataRef.current.files[index];
    if (!f) return;
    const key = fileOpenKey(f, index);
    setOpenByKey(prev => {
      if (prev.get(key) === open) return prev;
      const next = new Map(prev);
      next.set(key, open);
      return next;
    });
  }, []);

  const ensureFileDrawn = useCallback(
    (index: number) => {
      setFileOpen(index, true);
      const handle = fileHandlesRef.current.get(index);
      const details = handle?.detailsEl();
      if (details) {
        details.open = true;
        details.dataset.open = '1';
      }
      handle?.drawNow();
      return details ?? document.querySelector<HTMLElement>(`[data-file-card][data-file-index="${index}"]`);
    },
    [setFileOpen],
  );

  const scrollToSection = useCallback((id: string) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.scrollIntoView({block: 'start'});
    flash(el.querySelector('[data-section-heading]') ?? el);
  }, []);

  const scrollToFile = useCallback((fileIndex: number) => {
    const f = dataRef.current.files[fileIndex];
    if (f) setCurPath(fileToc.filePath(f));
    const el = document.getElementById(`f${fileIndex}`);
    if (!el) return;
    el.scrollIntoView({block: 'start'});
    flash(el.querySelector('[data-file-summary]') ?? el);
  }, []);

  const navigateTo = useCallback(
    (target: NavTarget) => {
      executeNavigation(target, {
        scrollToGroup: groupIndex => scrollToSection(`g${groupIndex}`),
        ensureFileDrawn: fileIndex => Boolean(ensureFileDrawn(fileIndex)),
        scrollToFile,
        scrollToLine: (fileIndex, side, line) => {
          const el = document.getElementById(`f${fileIndex}`);
          const f = dataRef.current.files[fileIndex];
          if (f) setCurPath(fileToc.filePath(f));
          return el ? jumpToFileLine(el, side, line) : false;
        },
      });
    },
    [ensureFileDrawn, scrollToFile, scrollToSection],
  );

  const closeAsk = useCallback(() => {
    setAsk(EMPTY_ASK);
    // Данные, ждавшие открытой формы, применяются после перерисовки: isAskOpen уже видит её закрытой
    setTimeout(() => session.flushPending(), 0);
  }, [session]);

  // Синхронное удержание позиции чтения после rebuild и всех дочерних useLayoutEffect (DiffIsland), до paint:
  // видимый Тред остаётся на своей экранной координате, а без него — видимая строка кода по сдвигу строк
  useLayoutEffect(() => {
    const anchor = scrollAnchorRef.current;
    if (!anchor) return;
    scrollAnchorRef.current = null;
    const lines = scrollLinesRef.current;
    const lookup = anchorLookup(fileCard);
    if (lines.size) {
      lookup.remapLine = (path, side, line) => {
        const pair = lines.get(path);
        return side === 'new' && pair ? remapLineByLines(pair.old, pair.next, line) : line;
      };
    }
    const delta = resolveScrollDelta(anchor, lookup);
    if (delta !== null && Math.abs(delta) >= 1) window.scrollTo(0, Math.round(window.scrollY + delta));
  }, [data, talkTick]);

  // Контракт bench/bench.py: window.D и window.rebuild
  useEffect(() => {
    const win = window as WindowWithContract;
    win.D = data;
    win.rebuild = (next: PageData) => session.applyData(next);
  }, [data, session]);

  // Фоновая подсветка блоков кода в отрендеренном Markdown
  useEffect(() => {
    let highlightQueued = false;
    const runHighlight = () => {
      if (!document.querySelector(MD_CODE_PENDING)) return;
      markup.highlight(document, hljs);
    };
    runHighlight();
    const obs = new MutationObserver(() => {
      if (highlightQueued || !document.querySelector(MD_CODE_PENDING)) return;
      highlightQueued = true;
      queueMicrotask(() => {
        highlightQueued = false;
        runHighlight();
      });
    });
    obs.observe(document.body, {childList: true, subtree: true});
    return () => obs.disconnect();
  }, []);

  // Схемы Mermaid и кликабельные ссылки в Markdown на странице Разбора (в Вычитке не вмешивается)
  const docPage = docMode(data);
  const enhanceDiffPage = useCallback(() => {
    const main = document.getElementById('app');
    if (!main) return;
    const bindAll = () => {
      const cur = dataRef.current;
      for (const host of main.querySelectorAll('[data-diagram-scope] [data-mermaid]')) {
        bindDiagramNodes(host, cur.ann.groups.length, cur.files);
      }
    };
    linkifyCodeRefs(main, dataRef.current.files);
    const theme = diagramTheme();
    for (const scope of main.querySelectorAll('[data-diagram-scope]')) {
      markup.diagrams(scope, renderDiagram, {theme, onRendered: bindAll});
    }
    bindAll();
  }, []);

  useEffect(() => {
    if (docPage) return;
    const main = document.getElementById('app');
    if (!main) return;
    let disposed = false;
    let queued = false;
    const schedule = () => {
      if (queued || disposed) return;
      queued = true;
      queueMicrotask(() => {
        queued = false;
        if (!disposed) enhanceDiffPage();
      });
    };
    const obs = new MutationObserver(schedule);
    obs.observe(main, {childList: true, subtree: true});
    return () => {
      disposed = true;
      obs.disconnect();
    };
  }, [docPage, enhanceDiffPage]);

  useEffect(() => {
    if (!docPage) enhanceDiffPage();
  }, [data, docPage, enhanceDiffPage]);

  // Клики и клавиатура по ссылкам в Markdown и узлам схем Mermaid на странице Разбора
  useEffect(() => {
    if (docPage) return;
    const main = document.getElementById('app');
    if (!main) return;
    const onClick = (e: MouseEvent) => {
      const target = e.target as Element | null;
      const codeEl = target?.closest?.('code[data-nav-file]');
      if (codeEl) {
        const navTarget = readNavTarget(codeEl);
        if (navTarget) {
          e.preventDefault();
          e.stopPropagation();
          navigateTo(navTarget);
        }
        return;
      }
      const host = target?.closest?.('[data-diagram-scope] [data-mermaid]');
      if (!host) return;
      const svg = host.querySelector('svg');
      if (!(svg instanceof SVGSVGElement)) return;
      const isExpandButton = Boolean(target?.closest?.('[data-mermaid-expand]'));
      const nodeEl = isExpandButton ? null : (target?.closest?.('[data-nav-node]') ?? null);
      const rect = svg.getBoundingClientRect();
      const inSvgBounds =
        e.clientX >= rect.left && e.clientX <= rect.right && e.clientY >= rect.top && e.clientY <= rect.bottom;
      const action = resolveDiagramClick({
        inWindow: false,
        interactive: true,
        isExpandButton,
        nodeTarget: readNavTarget(nodeEl),
        inSvgBounds,
      });
      if (action.kind === 'navigate') {
        e.stopPropagation();
        navigateTo(action.target);
      } else if (action.kind === 'open-window') {
        e.stopPropagation();
        setDiagram(diagramSource(svg));
      }
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const codeEl = (e.target as Element | null)?.closest?.('code[data-nav-file]');
      if (!codeEl) return;
      const navTarget = readNavTarget(codeEl);
      if (!navTarget) return;
      e.preventDefault();
      navigateTo(navTarget);
    };

    main.addEventListener('click', onClick);
    main.addEventListener('keydown', onKeyDown);
    return () => {
      main.removeEventListener('click', onClick);
      main.removeEventListener('keydown', onKeyDown);
    };
  }, [docPage, navigateTo]);

  // Сообщение прочитано, когда его начало попало в кадр при видимой вкладке. Наблюдатель заводится на каждый
  // блок с адресом сообщения, включая дорисованные позже строки диффа
  useEffect(() => {
    if (view || typeof IntersectionObserver === 'undefined') return;
    const observed = new WeakSet<Element>();
    const io = new IntersectionObserver(entries => {
      if (document.visibilityState !== 'visible') return;
      const ids: number[] = [];
      for (const entry of entries) {
        if (!entry.isIntersecting || !startInFrame(entry.boundingClientRect.top)) continue;
        const raw = (entry.target as HTMLElement).dataset.msgId;
        const id = raw ? Number(raw) : Number.NaN;
        if (!Number.isNaN(id)) ids.push(id);
      }
      if (ids.length) markRead(ids);
    });
    const watch = () => {
      for (const el of document.querySelectorAll<HTMLElement>('[data-msg-id]')) {
        if (observed.has(el)) continue;
        observed.add(el);
        io.observe(el);
      }
    };
    // Разметку меняют и подсветка кода, и дорисовка диффа: обход собирается в один на пачку изменений
    let queued = false;
    const scheduleWatch = () => {
      if (queued) return;
      queued = true;
      queueMicrotask(() => {
        queued = false;
        watch();
      });
    };
    watch();
    const mutations = new MutationObserver(scheduleWatch);
    mutations.observe(document.body, {childList: true, subtree: true});
    return () => {
      io.disconnect();
      mutations.disconnect();
    };
  }, [view, markRead]);

  // Тост появляется после перерисовки: здесь уже видно, попало ли сообщение в кадр
  useEffect(() => {
    announceUnread();
    readVisibleUnread();
  }, [talkTick, announceUnread, readVisibleUnread]);

  // Повторный анализ уносит сообщения, о которых висят тосты: их снимаем вместе с таймерами
  useEffect(() => {
    const live = new Set(talk.unread().map(item => item.id));
    for (const item of unreadToasts) {
      if (!live.has(item.id)) removeUnreadToast(item.id);
    }
  }, [talkTick, unreadToasts, talk, removeUnreadToast]);

  // Прокрутка и ресайз меняют кадр без новых сообщений: прочитанное в нём снимается здесь
  useEffect(() => {
    if (view) return;
    let queued = false;
    const onScroll = () => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => {
        queued = false;
        readVisibleUnread();
      });
    };
    addEventListener('scroll', onScroll, {passive: true});
    addEventListener('resize', onScroll);
    return () => {
      removeEventListener('scroll', onScroll);
      removeEventListener('resize', onScroll);
    };
  }, [view, readVisibleUnread]);

  // Пришедшее при скрытой вкладке показывается при возврате: отсчёт тоста начинается с показа.
  // Заодно отмечается прочитанным всё, что уже в кадре: наблюдатель молчал, пока вкладка была скрыта
  useEffect(() => {
    const onVisible = () => {
      if (document.visibilityState !== 'visible') return;
      session.flushPendingToast();
      announceUnread();
      readVisibleUnread();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [session, announceUnread, readVisibleUnread]);

  // Подсветка выделенных строк для активного поповера
  useLayoutEffect(() => {
    const rows = ask.open ? ask.picked?.rows || [] : [];
    for (const tr of rows) tr.dataset.picked = '1';
    return () => {
      for (const tr of rows) delete tr.dataset.picked;
    };
  }, [ask.open, ask.picked]);

  // Выделение в диффе -> плавающая кнопка #ask-btn
  useEffect(() => {
    if (view) return;
    const onMouseUp = (e: MouseEvent) => {
      if (splitDragRef.current) return;
      const tgt = e.target as Node | null;
      const askEl = document.getElementById('ask');
      const btnEl = document.getElementById('ask-btn');
      const tgtEl = tgt?.nodeType === 1 ? (tgt as Element) : tgt?.parentElement;
      if (askEl?.contains(tgt) || tgt === btnEl || tgtEl?.closest('[data-line-ask]')) return;
      setTimeout(() => {
        const p = pickSelection(talk);
        if (!p) {
          setAsk(cur => (cur.open || !cur.buttonVisible ? cur : EMPTY_ASK));
          return;
        }
        if (askRef.current.open) return;
        setAsk({
          buttonVisible: true,
          open: false,
          title: where(p),
          code: p.context !== undefined ? p.context : (p.fragment ?? p.code) || '',
          picked: p,
          reference: selectionReference(p),
          edit: null,
        });
      }, 0);
    };
    document.addEventListener('mouseup', onMouseUp);
    return () => document.removeEventListener('mouseup', onMouseUp);
  }, [view, talk]);

  // Разделитель колонок диффа: одна пропорция на страницу. Во время перетаскивания живьём выравниваются
  // открытые файлы в кадре, по отпусканию — все открытые: иначе невидимые строки-копии разъедутся по высоте.
  // Новая ширина и alignRows идут в одном кадре, а позиция чтения возвращается до paint: переливка колонок
  // меняет высоту документа на тысячи пикселей, и без этого строку, которую читали, уносит из кадра
  useEffect(() => {
    const layout = layoutRef.current;
    if (!layout) return;
    interface SplitDrag {
      splitter: HTMLElement;
      left: number;
      width: number;
      x: number;
      moved: boolean;
    }
    let drag: SplitDrag | null = null;
    let frame = 0;
    // Дробная часть позиции, не влезшая в целый пиксель scrollTo: переносится на следующий кадр
    let scrollRemainder = 0;

    const views = () => [...layout.querySelectorAll<HTMLElement>('[data-file-card][data-open] [data-diff-view]')];
    const alignVisible = () => {
      const vh = window.innerHeight || document.documentElement.clientHeight;
      for (const v of views()) {
        const r = v.getBoundingClientRect();
        if (r.bottom > 0 && r.top < vh) alignRows(v);
      }
    };

    // Якорь снимается до переливки, а экран возвращается к нему сразу после выравнивания, в том же кадре
    const applySplit = (split: number, align: () => void) => {
      const anchor = captureReadingAnchor();
      layout.style.setProperty('--diff-split', `${split}%`);
      align();
      scrollRemainder = anchor ? restoreAnchor(anchor, scrollRemainder) : 0;
    };

    const onFrame = () => {
      frame = 0;
      if (!drag) return;
      applySplit(clampSplit(drag.x, drag.left, drag.width), alignVisible);
    };

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const splitter = (e.target as Element | null)?.closest?.('[data-diff-splitter]') as HTMLElement | null;
      const group = splitter?.parentElement;
      if (!splitter || !group || !layout.contains(splitter)) return;
      const rect = group.getBoundingClientRect();
      if (rect.width <= 0) return;
      e.preventDefault();
      drag = {splitter, left: rect.left, width: rect.width, x: e.clientX, moved: false};
      scrollRemainder = 0;
      splitDragRef.current = true;
      splitter.setPointerCapture?.(e.pointerId);
      layout.dataset.resizing = '1';
    };

    const onPointerMove = (e: PointerEvent) => {
      if (!drag) return;
      drag.x = e.clientX;
      drag.moved = true;
      if (!frame) frame = requestAnimationFrame(onFrame);
    };

    const onPointerUp = (e: PointerEvent) => {
      if (!drag) return;
      // На pointercancel захват мог уже сняться сам: без проверки releasePointerCapture бросил бы,
      // и страница осталась бы в режиме перетаскивания
      if (drag.splitter.hasPointerCapture?.(e.pointerId)) drag.splitter.releasePointerCapture(e.pointerId);
      const released = drag;
      drag = null;
      delete layout.dataset.resizing;
      if (frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
      // Последний кадр мог не успеть до отпускания: применяем накопленную позицию и выравниваем все открытые
      // файлы, включая ушедшие за экран, — их новая высота тоже сдвигает строку чтения. Клик без движения
      // ширину не меняет, и пересобирать высоты незачем
      if (released.moved) {
        applySplit(clampSplit(released.x, released.left, released.width), () => views().forEach(alignRows));
      }
      // mouseup приходит следом за pointerup в той же задаче: кнопку «агенту» он уже не открывает
      setTimeout(() => {
        splitDragRef.current = false;
      }, 0);
    };

    layout.addEventListener('pointerdown', onPointerDown);
    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerUp);
    window.addEventListener('pointercancel', onPointerUp);
    return () => {
      if (frame) cancelAnimationFrame(frame);
      layout.removeEventListener('pointerdown', onPointerDown);
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerUp);
      window.removeEventListener('pointercancel', onPointerUp);
    };
  }, []);

  // Ctrl+F по неотрисованным файлам
  useEffect(() => {
    queueFindCopies(idx => dataRef.current.files[idx]?.patch);
  }, [data]);

  useEffect(() => {
    const onBeforeMatch = (e: Event) => {
      const target = e.target as Element | null;
      const row = target?.closest?.('[data-find-copy] > [data-line]') as HTMLElement | null;
      const d = row?.closest('[data-file-card]') as HTMLElement | null;
      if (!d || !row) return;
      const idx = fileCardIndex(d);
      const n = +(row.dataset.line || '0');
      ensureFileDrawn(idx);
      const patch = dataRef.current.files[idx]?.patch || '';
      requestAnimationFrame(() => showMatch(d, n, patch));
    };
    document.addEventListener('beforematch', onBeforeMatch, true);
    return () => document.removeEventListener('beforematch', onBeforeMatch, true);
  }, [ensureFileDrawn]);

  // Выравнивание строк диффа при ресайзе и открытии панели
  useEffect(() => {
    let alignQueued = false;
    const onResize = () => {
      setBarHeight();
      if (alignQueued) return;
      alignQueued = true;
      requestAnimationFrame(() => {
        alignQueued = false;
        document.querySelectorAll('[data-file-card][data-open] [data-diff-view]').forEach(alignRows);
      });
    };
    addEventListener('resize', onResize);
    return () => removeEventListener('resize', onResize);
  }, []);

  useEffect(() => {
    requestAnimationFrame(() =>
      document.querySelectorAll('[data-file-card][data-open] [data-diff-view]').forEach(alignRows),
    );
  }, [panelOpen]);

  // Закрытие выдвижной панели на узком экране по клику мимо и Esc
  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      const tgt = e.target as Element | null;
      const panelEl = document.getElementById('panel');
      if (panelOpenRef.current && !wide() && tgt && panelEl && !panelEl.contains(tgt) && !tgt.closest('#count-btn')) {
        setPanelOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      const askEl = document.getElementById('ask');
      if (e.key === 'Escape' && panelOpenRef.current && !wide() && !askEl?.contains(e.target as Node | null)) {
        setPanelOpen(false);
      }
    };
    document.addEventListener('click', onDocClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('click', onDocClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, []);

  // Живой режим: heartbeat и long-poll /events живут в session; здесь только события страницы
  useEffect(() => {
    if (view) return;
    session.start();
    const onPageHide = () => session.bye();
    const onPageShow = (e: PageTransitionEvent) => {
      if (e.persisted) session.resume();
    };
    addEventListener('pagehide', onPageHide);
    addEventListener('pageshow', onPageShow);
    return () => {
      session.dispose();
      removeEventListener('pagehide', onPageHide);
      removeEventListener('pageshow', onPageShow);
    };
  }, [view, session]);

  // Общий вход в поповер: открытый черновик не теряется
  const guardAsk = useCallback((): boolean => {
    if (askRef.current.open && askPopoverRef.current?.hasDraft()) {
      askPopoverRef.current?.bringIntoView();
      return false;
    }
    return true;
  }, []);

  const handleReply = useCallback(
    (threadKey: number, anchorEl: HTMLElement) => {
      // Повторный «ответить» в другом месте: пустую форму закрываем и открываем новую у своего треда,
      // а набранный черновик не трогаем — возвращаем его форму в кадр
      if (!guardAsk()) return;
      const picked = talk.replySelection(threadKey);
      if (!picked) return;
      setAsk({
        buttonVisible: false,
        open: true,
        title: '',
        code: '',
        // Своих строк диффа у ответа нет: подсвечивается только новое сообщение
        picked: {...picked, rows: []},
        reference: anchorEl,
        edit: null,
      });
    },
    [talk, guardAsk],
  );

  // «✎ изменить» у сообщения в очереди: тот же поповер, но текст сохраняется правкой, а не новым сообщением
  const handleEditMessage = useCallback(
    (threadKey: number, message: number, anchorEl: HTMLElement) => {
      if (askRef.current.open) return;
      const t = talk.thread(threadKey);
      const text = talk.pendingText(message);
      if (!t || text === null) return;
      setAsk({
        buttonVisible: false,
        open: true,
        title: where(t),
        code: '',
        picked: null,
        reference: anchorEl,
        edit: {message, text, images: talk.pendingImages(message) ?? []},
      });
    },
    [talk],
  );

  // Кнопка тулбара «Фидбек»: якорь поповера — сама кнопка, выделение строк не нужно
  const handleFeedback = useCallback((anchorEl: HTMLElement) => {
    if (askRef.current.open) return;
    setAsk({
      buttonVisible: false,
      open: true,
      title: '',
      code: '',
      picked: null,
      reference: anchorEl,
      edit: null,
      feedback: true,
    });
  }, []);

  // Новый тред фидбека в «Общих»: панель на нём не открывается — человек остаётся там, где читал, а тред виден
  // в блоке «Общие» на самой странице
  const noteGeneralThread = useCallback((key: number) => {
    setPanelTab('talk');
    setLastOpened(key);
  }, []);

  const handleSend = useCallback(
    async (text: string, opts?: {action?: DiscussionAction; images?: MessageImage[]}) => {
      const cur = askRef.current;
      const images = opts?.images ?? [];
      if (!text && !images.length) return;
      clearSelection();
      // Правку сохраняем и без слушающего агента: сообщение всё равно ждёт в очереди
      if (cur.edit) {
        const message = cur.edit.message;
        closeAsk();
        await session.editMessage(message, text);
        return;
      }
      // Фидбек не ждёт слушающего агента: его тред и ссылка на форму нужны человеку и без агента
      if (cur.feedback) {
        closeAsk();
        const rootKey = await session.sendFeedback(text, images, opts?.action);
        if (rootKey !== null) noteGeneralThread(rootKey);
        return;
      }
      const p = cur.picked;
      if (!p) return;
      closeAsk();
      await session.sendMessage(p, text, images);
    },
    [session, closeAsk, noteGeneralThread],
  );

  const threadActions: ThreadActions = useMemo(
    () => ({
      onReply: handleReply,
      onResolve: key => void session.setStatus(key, 'resolved'),
      onReopen: key => void session.setStatus(key, 'open'),
      // Фиксированная просьба не несёт выделения строк: прежнее выделение страницы здесь только мешает
      onToReview: data.review
        ? (key: number) => {
            clearSelection();
            void session.toReview(key);
          }
        : undefined,
      onToIssue: data.feedback
        ? (key: number) => {
            clearSelection();
            void session.toIssue(key);
          }
        : undefined,
      onEditMessage: handleEditMessage,
      onCancelMessage: message => void session.cancelMessage(message),
      onOpenImage: showImage,
    }),
    [handleReply, session, data.review, data.feedback, handleEditMessage, showImage],
  );

  const handleSaveHtml = useCallback(async () => {
    const cur = dataRef.current;
    const snapshotData: PageData = {
      ...cur,
      exported: true,
      discussions: talk.snapshot(),
      files: cur.files.map((f, i) => {
        const card = document.querySelector(`[data-file-card][data-file-index="${i}"]`);
        return {
          ...f,
          open: card ? card.hasAttribute('data-open') : openByKeyRef.current.get(fileOpenKey(f, i)),
        };
      }),
    };
    try {
      // Картинки из images/ встраиваются data-URI: сохранённая копия остаётся автономной
      await saveExportedHtml(await inlineImages(snapshotData), showToast);
    } catch (err) {
      showToast(`HTML не сохранён: ${(err as Error).message}`);
    }
  }, [talk, showToast]);

  const handleExpandAll = useCallback((open: boolean) => {
    setOpenByKey(prev => {
      const next = new Map(prev);
      dataRef.current.files.forEach((f, i) => {
        next.set(fileOpenKey(f, i), open);
      });
      return next;
    });
  }, []);

  const handleCopyPath = useCallback(
    async (path: string) => {
      if (await copyText(path)) return true;
      showToast('Буфер обмена недоступен: путь не скопирован');
      return false;
    },
    [showToast],
  );

  // «💬» в шапке файла: обычный поповер, но якорь — файл целиком, без строк
  const handleCommentFile = useCallback(
    (fileIndex: number, anchorEl: HTMLElement) => {
      if (!guardAsk()) return;
      const picked = talk.fileSelection(fileIndex);
      if (!picked) return;
      setAsk({
        buttonVisible: false,
        open: true,
        title: where(picked),
        code: '',
        picked: {...picked, rows: []},
        reference: anchorEl,
        edit: null,
      });
    },
    [talk, guardAsk],
  );

  // «💬» у номера строки: форма сразу открывается на всю строку целиком без промежуточной кнопки #ask-btn
  const handleCommentLine = useCallback(
    (fileIndex: number, row: HTMLTableRowElement, side: Side) => {
      if (view || !guardAsk()) return;
      const line = lineNum(row);
      if (line === null) return;
      const picked: PickedSelection = {
        ...talk.select({
          file: fileIndex,
          side,
          start: line,
          end: line,
          code: rowCodeText(row),
        }),
        rows: [row],
      };
      window.getSelection()?.removeAllRanges();
      setAsk({
        buttonVisible: false,
        open: true,
        title: where(picked),
        code: picked.code || '',
        picked,
        reference: selectionReference(picked),
        edit: null,
      });
    },
    [view, talk, guardAsk],
  );

  const handleJump = useCallback(
    (pairIndex: number, side: Side) => {
      const pair = dataRef.current.pairs[pairIndex];
      if (!pair) return;
      const [path, start, end] = pairSide(pair, side);
      const idx = dataRef.current.files.findIndex(f => sidePath(f, side) === path);
      if (idx < 0) {
        showToast(`${path} нет на странице`);
        return;
      }
      const d = ensureFileDrawn(idx);
      if (!d) return;
      if (!jumpToMoveRows(d, start, end, side)) {
        d.scrollIntoView();
        showToast(`в диффе ${path} не нашлось строк ${start}–${end}`);
      }
    },
    [ensureFileDrawn, showToast],
  );

  const handleOpenToc = useCallback(
    (target: string | null, file?: number) => {
      if (file !== undefined) scrollToFile(file);
      else if (target) scrollToSection(target);
      if (!wide()) setPanelOpen(false);
    },
    [scrollToFile, scrollToSection],
  );

  // Где стоит тред: секция группы, нарисованный файл или «Общие» и «вне диффа». Файл по пути треда
  // раскрывается и дорисовывается здесь же
  const threadScope = useCallback(
    (t: Thread): Element | null => {
      if (t.group !== null) return document.getElementById(`g${t.group}`);
      if (t.file >= 0) return ensureFileDrawn(t.file);
      return document.getElementById(t.path === null ? 'general' : 'out');
    },
    [ensureFileDrawn],
  );

  const handleOpenDiscussion = useCallback(
    (key: number) => {
      const t = talk.thread(key);
      if (!t) return;
      setLastOpened(key);
      const scope = threadScope(t);
      const lit: Element[] = [];
      let target: Element | null = null;
      let at: ScrollLogicalPosition = 'center';
      if (t.group !== null) {
        // Тред группы стоит под заголовком своей группы, а не у строки диффа
        const box = scope?.querySelector(`[data-sent-file="${key}"]`);
        if (box) lit.push(box);
        target = scope;
        at = 'start';
      } else if (t.file >= 0) {
        if (scope) {
          const rows = [...scope.querySelectorAll(`[data-sent="${key}"]`)];
          const first = rows.find(tr => !tr.hasAttribute('data-ghost'));
          const box = scope.querySelector(`[data-sent-file="${key}"]`);
          if (first) {
            let code = first.previousElementSibling;
            while (code?.hasAttribute('data-cmt-row')) code = code.previousElementSibling;
            lit.push(...rows, ...(code ? [code] : []));
            target = first;
          } else {
            if (box) lit.push(box);
            else {
              // Потерянные треды монтируются в <DiffIsland> в следующем коммите Preact
              requestAnimationFrame(() => {
                const pendingBox = scope.querySelector(`[data-sent-file="${key}"]`);
                if (pendingBox) flash(pendingBox);
              });
            }
            target = scope;
            at = 'start';
          }
        }
      } else {
        const box = scope?.querySelector(`[data-sent-file="${key}"]`);
        if (box) lit.push(box);
        target = scope;
        at = 'start';
      }
      if (target) target.scrollIntoView({block: at});
      for (const el of lit) flash(el);
      if (!wide()) setPanelOpen(false);
    },
    [talk, threadScope],
  );

  // Сообщение треда: строка диффа под якорем или блок сообщения в треде. Место сообщения — позиция в треде,
  // поэтому ищем его вместе с ключом треда
  const handleOpenMessage = useCallback(
    (threadKey: number, index: number) => {
      const t = talk.thread(threadKey);
      if (!t) return;
      const jump = () => {
        const el =
          threadScope(t)?.querySelector(
            `[data-sent="${t.key}"] [data-message-index="${index}"], [data-sent-file="${t.key}"] [data-message-index="${index}"]`,
          ) ?? null;
        if (!el) return false;
        el.scrollIntoView({block: 'start'});
        flash(el);
        return true;
      };
      setLastOpened(threadKey);
      // Тред и его сообщения дорисовываются в следующем коммите Preact, а высоты строк — после выравнивания:
      // ждём два кадра, иначе прокрутка уезжает на старую высоту
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          if (!jump()) handleOpenDiscussion(threadKey);
        });
      });
      if (!wide()) setPanelOpen(false);
    },
    [talk, threadScope, handleOpenDiscussion],
  );

  // Переход к сообщению: в решённом треде сообщения свёрнуты, поэтому тред сначала раскрывается
  const openMessage = useCallback(
    (threadKey: number, index: number) => {
      if (talk.thread(threadKey)?.resolved) void session.setStatus(threadKey, 'open');
      handleOpenMessage(threadKey, index);
    },
    [talk, session, handleOpenMessage],
  );

  // Номер сообщения в строке «Агент думает над #N» ведёт к нему так же, как ссылка из панели: тред и место
  // среди items ищет Переписка
  const handleOpenThinking = useCallback(
    (message: number) => {
      const at = talk.messagePlace(message);
      if (at) openMessage(at.thread, at.index);
    },
    [talk, openMessage],
  );

  const openUnreadMessage = useCallback((item: UnreadMessage) => openMessage(item.thread, item.index), [openMessage]);

  // Клик по тосту ведёт к сообщению агента и закрывает тост
  const handleUnreadToast = useCallback(
    (item: UnreadMessage) => {
      removeUnreadToast(item.id);
      openUnreadMessage(item);
    },
    [removeUnreadToast, openUnreadMessage],
  );

  // Данные для рендера текущего состояния
  void talkTick;
  const counts = talk.counts();
  const thinkingIds = talk.thinking();
  const unreadList = talk.unread();
  const unreadByThread = new Map<number, number>();
  const unreadIdSet = new Set<number>();
  for (const item of unreadList) {
    unreadByThread.set(item.thread, (unreadByThread.get(item.thread) ?? 0) + 1);
    unreadIdSet.add(item.id);
  }
  const toastItems: ToastItem[] = [
    ...unreadToasts.map(item => ({key: String(item.id), text: item.text, onClick: () => handleUnreadToast(item)})),
    ...(toastMsg ? [{key: 'note', text: toastMsg}] : []),
  ];
  const generalThreads = talk.general();
  const outThreads = talk.outOfDiff();
  const shownGroups = displayGroups(data.ann.groups, {
    view,
    agentOff: session.agentOff,
    reanalyzing: Boolean(data.reanalyzing),
  });
  const readingOrder = fileToc.reading(data.files, shownGroups, Object.keys(categories)).flatMap(s => s.files);
  const panelGroups = talk.listing(readingOrder);

  const total = data.files.reduce<[number, number]>((s, f) => [s[0] + (f.add ?? 0), s[1] + (f.del ?? 0)], [0, 0]);
  const placed = new Set(shownGroups.flatMap(g => (g.files || []).map(x => x.file)));
  const unplaced = data.files
    .map((_f, i) => i)
    .filter(i => !placed.has(i) && (data.files[i].category || '') in categories);
  const numbers = fileToc.outline(shownGroups);

  const renderCard = (fileIndex: number, role: string | null, note: string | null) => {
    const f = data.files[fileIndex];
    if (!f) return null;
    const key = fileOpenKey(f, fileIndex);
    const isOpen = openByKey.get(key) ?? role !== 'same';
    return (
      <FileCard
        key={key}
        index={fileIndex}
        file={f}
        data={data}
        role={role}
        note={note}
        open={isOpen}
        view={view}
        threads={talk.fileThreads(fileIndex)}
        actions={threadActions}
        onToggleOpen={nextOpen => setFileOpen(fileIndex, nextOpen)}
        onCopyPath={handleCopyPath}
        onCommentFile={anchorEl => handleCommentFile(fileIndex, anchorEl)}
        onCommentLine={(row, side) => handleCommentLine(fileIndex, row, side)}
        onBeforeExpand={closeAsk}
        onJump={handleJump}
        onRegister={registerHandle}
      />
    );
  };

  return (
    <>
      <Toolbar
        view={view}
        mode={pageMode(data)}
        agentKnown={session.agentKnown}
        panelOpen={panelOpen}
        counts={counts}
        unreadCount={unreadList.length}
        thinkingIds={thinkingIds}
        reask={session.reask}
        agentOff={session.agentOff}
        review={data.review}
        refreshingThreads={session.refreshingThreads}
        feedback={data.feedback}
        repo={data.feedback_repo}
        appVersion={data.app_version}
        onTogglePanel={() => {
          if (!panelOpen) setPanelTab('talk');
          setPanelOpen(cur => !cur);
        }}
        onExpandAll={() => handleExpandAll(true)}
        onCollapseAll={() => handleExpandAll(false)}
        onReanalyze={() => void session.reanalyze()}
        onRefreshThreads={() => void session.refreshThreads()}
        onSaveHtml={() => void handleSaveHtml()}
        onFeedback={handleFeedback}
        onOpenThinking={handleOpenThinking}
      />
      <div id="layout" ref={layoutRef} class="flex items-start" data-doc-view={docPage ? '1' : undefined}>
        <Panel
          open={panelOpen}
          tab={panelTab}
          view={view}
          data={data}
          annGroups={shownGroups}
          categories={categories}
          groups={panelGroups}
          unreadByThread={unreadByThread}
          unreadIds={unreadIdSet}
          folded={folded}
          curPath={curPath}
          lastOpened={lastOpened}
          onClose={() => setPanelOpen(false)}
          onSelectTab={setPanelTab}
          onToggleDir={path =>
            setFolded(prev => {
              const next = new Set(prev);
              if (!next.delete(path)) next.add(path);
              return next;
            })
          }
          onOpenToc={handleOpenToc}
          onOpenDiscussion={handleOpenDiscussion}
          onOpenMessage={handleOpenMessage}
        />
        <main id="app" class="flex-1 min-w-0 max-w-[1800px] mx-auto p-4">
          <h1 class="text-[23px] font-bold mb-1">{data.title}</h1>
          <div class="text-base-content/60">
            {data.repo} · {data.range || `${data.old.slice(0, 10)}..${data.head.slice(0, 10)}`} · файлов{' '}
            {data.files.length}
            {!docPage && `, +${total[0]} −${total[1]}`}
            {data.rules && (
              <>
                {' '}
                · правила: <code class={CODE_CLS}>{data.rules}</code>
              </>
            )}
          </div>
          <div
            class={`${BOX_CLS} ${SCROLL_MT}`}
            id="general"
            data-diagram-scope={docPage ? undefined : '1'}
            hidden={!generalThreads.length}
          >
            <h3 class="text-base font-semibold mb-1">
              {data.titles.general} ({generalThreads.length})
            </h3>
            {generalThreads.map(t => (
              <ThreadBox key={t.key} thread={t} view={view} actions={threadActions} />
            ))}
          </div>
          {data.env?.length ? (
            <div class={BOX_CLS} id="env">
              <h3 class="text-base font-semibold mb-1">
                <span class="inline-block w-6 text-center">⚠</span> Окружение
              </h3>
              <ul class="list-disc pl-5 m-0">
                {data.env.map((e, i) => (
                  <li key={i}>
                    {e.problem} — {e.impact}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          <div class={BOX_CLS}>
            <h3 class="text-base font-semibold mb-1">
              <span class="inline-block w-6 text-center">☰</span> Порядок чтения
            </h3>
            <ReadingOrder groups={shownGroups} hasMech={unplaced.length > 0} />
          </div>
          <div class={`${BOX_CLS} ${SCROLL_MT}`} id="out" hidden={!outThreads.length}>
            <h3 class="text-base font-semibold mb-1">
              {data.titles.out} ({outThreads.length})
            </h3>
            {outThreads.map(t => (
              <div key={t.key}>
                <div class="text-base-content/60 mt-1 text-sm">{where(t)}</div>
                <ThreadBox thread={t} view={view} actions={threadActions} />
              </div>
            ))}
          </div>
          {shownGroups.map((g, k) => {
            // Описание группы — тред под её заголовком: прежние описания остаются рядом серыми следами
            const groupThreads = talk.groupAll(k);
            return (
              <Fragment key={`grp-${k}`}>
                {numbers[k].theme && (
                  <h2 class="text-[21px] font-bold mt-8 pt-2 border-t border-base-content/15">
                    {numbers[k].top}. {numbers[k].theme}
                  </h2>
                )}
                <section id={`g${k}`} class={SCROLL_MT}>
                  <h2 class={SECTION_H2} data-section-heading="1">
                    {numbers[k].label}. {g.title || ''}
                  </h2>
                  {groupThreads.length ? (
                    <div class="text-[17px] my-3 max-w-[1000px]" data-diagram-scope={docPage ? undefined : '1'}>
                      {groupThreads.map(t => (
                        <ThreadBox key={t.key} thread={t} view={view} actions={threadActions} />
                      ))}
                    </div>
                  ) : g.description ? (
                    <div class="text-[17px] my-3 max-w-[1000px]" data-diagram-scope={docPage ? undefined : '1'}>
                      <Markdown text={g.description} />
                    </div>
                  ) : null}
                  {(g.files || []).map(x => renderCard(x.file, x.role ?? null, x.note ?? null))}
                </section>
              </Fragment>
            );
          })}
          {unplaced.length > 0 && (
            <section id="mech" class={SCROLL_MT}>
              <h2 class={SECTION_H2} data-section-heading="1">
                Механика — свёрнуто
              </h2>
              {Object.entries(categories).map(([key, title]) => {
                const ids = unplaced.filter(i => data.files[i].category === key);
                if (!ids.length) return null;
                return (
                  <Fragment key={key}>
                    <h3
                      id={`mech-${key}`}
                      data-section-heading="1"
                      class={`text-base font-semibold mt-4 mb-1 ${SCROLL_MT}`}
                    >
                      {title} ({ids.length})
                    </h3>
                    {ids.map(i => renderCard(i, null, null))}
                  </Fragment>
                );
              })}
            </section>
          )}
        </main>
      </div>
      {!view && (
        <AskPopover
          ref={askPopoverRef}
          buttonVisible={ask.buttonVisible}
          askOpen={ask.open}
          title={ask.title}
          code={ask.code}
          reference={ask.reference}
          deleteRequestText={askDeleteRequest(ask)}
          edit={ask.edit}
          feedback={ask.feedback}
          onOpenFromButton={() => setAsk(cur => (cur.picked ? {...cur, buttonVisible: false, open: true} : cur))}
          onSend={(text, opts) => void handleSend(text, opts)}
          onCancel={closeAsk}
          onNotice={showToast}
          onOpenImage={showImage}
        />
      )}
      <DiagramWindow diagram={diagram} onClose={() => setDiagram(null)} onNavigate={navigateTo} />
      <ImageLightbox url={lightbox} onClose={() => setLightbox(null)} />
      <Toast items={toastItems} />
    </>
  );
}
