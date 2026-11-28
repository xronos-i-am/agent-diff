// Корневой компонент страницы: состояние данных, переписка, панель, поповеры и живая связь с сервером.
import type {ReferenceElement} from '@floating-ui/dom';
import {Fragment} from 'preact';
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState} from 'preact/hooks';
import {copyText, inlineImages, postJson, saveExportedHtml} from '../browser.ts';
import {
  alignRows,
  fileCardIndex,
  firstVisibleDiffRow,
  flash,
  hljs,
  jumpToMoveRows,
  queueFindCopies,
  showMatch,
} from '../diffDom.ts';
import {
  buildReadingList,
  clampSplit,
  computeInitialOpen,
  docMode,
  fileOpenKey,
  mergeOpenState,
  type PanelTab,
  pairSide,
  sidePath,
  where,
} from '../format.ts';
import {MD_CODE_PENDING} from '../markup.ts';
import {markup} from '../markupInstance.ts';
import {createTalk, type TalkApi, type Thread, type UnreadMessage} from '../talk.ts';
import * as fileToc from '../toc.ts';
import type {CategoryKey, DiscussionKind, DiscussionStatus, MessageImage, PageData, Side} from '../types.ts';
import {AskPopover, type PickedSelection, pickSelection, selectionReference} from './AskPopover.tsx';
import type {DiffHandle} from './DiffIsland.tsx';
import {FileCard, SCROLL_MT} from './FileCard.tsx';
import {ImageLightbox} from './ImageLightbox.tsx';
import {CODE_CLS, Markdown} from './Markdown.tsx';
import {Panel} from './Panel.tsx';
import {type ThreadActions, ThreadBox} from './ThreadView.tsx';
import {Toast, type ToastItem} from './Toast.tsx';
import {type ReaskState, setBarHeight, Toolbar} from './Toolbar.tsx';

const AGENT_OFF = 'Агент не слушает: комментарии не дойдут';
// Текст сообщения, которое кнопка «В PR/MR» постит в тред; тот же текст агент опознаёт по SKILL.md
const TO_REVIEW_TEXT = 'Отправь итог этого треда комментарием в PR/MR.';
// Текст сообщения, которое кнопка «Создать issue» в треде просит агента выпустить черновик фидбека; тот же текст в SKILL.md
const TO_ISSUE_TEXT = 'Создай issue из этого черновика фидбека.';
// Сколько живёт тост непрочитанного сообщения агента
const UNREAD_TOAST_MS = 8000;

// Якорь позиции чтения для синхронного удержания экрана при rebuild
interface ScrollAnchor {
  el: Element;
  top: number;
  fallbackEl?: Element;
  fallbackTop?: number;
}

function captureScrollAnchor(): ScrollAnchor | null {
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
      const row = firstVisibleDiffRow(block, barBottom);
      if (row) {
        return {
          el: row,
          top: row.getBoundingClientRect().top,
          fallbackEl: block,
          fallbackTop: rect.top,
        };
      }
    }
    return {el: block, top: rect.top};
  }
  return null;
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

// Сообщения аннотации на странице: повторный анализ пишет её заново, и новые #N гасят спиннер даже без смены снимка
const ANNOTATION_ORIGINS = new Set(['annotation', 'annotation_summary', 'annotation_group']);

function annotationMessageIds(data: PageData): number[] {
  return (data.discussions ?? []).flatMap(disc =>
    disc.author === 'agent' && typeof disc.id === 'number' && ANNOTATION_ORIGINS.has(disc.origin) ? [disc.id] : [],
  );
}

// Выделение для сообщения в существующем треде: код автора треда не шлётся — его контекст и так в треде,
// а своего фрагмента у ответа нет: он берёт выделение корня
function threadPicked(talk: TalkApi, t: Thread): PickedSelection {
  const picked: PickedSelection = {
    ...talk.select(t),
    start_col: undefined,
    end_col: undefined,
    fragment: undefined,
    // В импортированном треде без локальной переписки ответ создаёт её корень с привязкой к внешнему id
    thread: t.localId ?? (t.external ? undefined : (t.id as number | undefined)),
    ...(t.external && t.localId === undefined ? {external_id: t.external.id} : {}),
    rows: [],
  };
  if (t.author === 'agent') {
    picked.code = undefined;
    picked.context = t.text;
  }
  return picked;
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

export function App({initialData, categories}: AppProps) {
  const view = Boolean(initialData.exported);
  const [data, setData] = useState<PageData>(initialData);
  const [talkTick, setTalkTick] = useState(0);
  const [panelOpen, setPanelOpen] = useState(false);
  const [panelTab, setPanelTab] = useState<PanelTab>('talk');
  const [folded, setFolded] = useState<Set<string>>(() => new Set());
  const [curPath, setCurPath] = useState<string | null>(null);
  const [lastOpened, setLastOpened] = useState<number | null>(null);
  const [reask, setReask] = useState<ReaskState | null>(null);
  const [refreshingThreads, setRefreshingThreads] = useState(false);
  const [agentOff, setAgentOff] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState<string | null>(null);
  const [unreadToasts, setUnreadToasts] = useState<UnreadMessage[]>([]);
  const [ask, setAsk] = useState<AskState>(EMPTY_ASK);
  // Адрес картинки, открытой в лайтбоксе; null — он закрыт
  const [lightbox, setLightbox] = useState<string | null>(null);

  const initialOpen = useMemo(() => computeInitialOpen(initialData, categories), [initialData, categories]);
  const [openByKey, setOpenByKey] = useState<Map<string, boolean>>(() => initialOpen);
  const scrollAnchorRef = useRef<ScrollAnchor | null>(null);

  const talkRef = useRef<TalkApi>(createTalk(initialData));
  const talk = talkRef.current;

  const dataRef = useRef(data);
  dataRef.current = data;
  const openByKeyRef = useRef(openByKey);
  openByKeyRef.current = openByKey;
  const askRef = useRef(ask);
  askRef.current = ask;
  const agentOffRef = useRef(agentOff);
  agentOffRef.current = agentOff;
  const reaskRef = useRef(reask);
  reaskRef.current = reask;
  const panelOpenRef = useRef(panelOpen);
  panelOpenRef.current = panelOpen;
  const layoutRef = useRef<HTMLDivElement>(null);
  // Идёт перетаскивание разделителя колонок: mouseup под ним не открывает кнопку «агенту»
  const splitDragRef = useRef(false);

  const pendingDataRef = useRef<PageData | null>(null);
  const versionRef = useRef(initialData.version);
  const tabIdRef = useRef(Math.random().toString(36).slice(2));
  const heartbeatTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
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

  const rebuildRef = useRef<(nextData: PageData) => void>(() => {});

  const closeAsk = useCallback(() => {
    setAsk(EMPTY_ASK);
    if (pendingDataRef.current) {
      const pending = pendingDataRef.current;
      pendingDataRef.current = null;
      setTimeout(() => rebuildRef.current(pending), 0);
    }
  }, []);

  const rebuild = useCallback(
    (nextData: PageData) => {
      if (askRef.current.open) {
        pendingDataRef.current = nextData;
        return;
      }
      pendingDataRef.current = null;
      setAsk(EMPTY_ASK);
      scrollAnchorRef.current = captureScrollAnchor();

      const curData = dataRef.current;
      // Файл, который у страницы уже есть, сервер присылает одним ключом: прежний объект хранит и раскрытые строки.
      // Если обновился только fresh без смены patch — тоже переносим раскрытый контекст view
      const knownByKey = new Map(curData.files.map(f => [f.key, f]));
      const knownByPath = new Map(curData.files.map(f => [fileToc.filePath(f), f]));
      nextData.files = nextData.files.map(f => {
        const sameKey = f.key ? knownByKey.get(f.key) : undefined;
        if (sameKey) return sameKey;
        const samePath = knownByPath.get(fileToc.filePath(f));
        if (samePath?.view && samePath.patch === f.patch) return {...f, view: samePath.view};
        return f;
      });

      const nextOpen = mergeOpenState(openByKeyRef.current, nextData, categories);

      talk.place(nextData);
      dataRef.current = nextData;
      (window as WindowWithContract).D = nextData;
      setData(nextData);
      setOpenByKey(nextOpen);
      setReask(cur => {
        if (!cur) return cur;
        if (cur.analyzed !== nextData.analyzed) return null;
        // Повторный анализ пишет аннотацию заново: её новые #N приходят и без смены снимка рабочего дерева
        const requestId = cur.id;
        if (requestId !== undefined && annotationMessageIds(nextData).some(id => id > requestId)) return null;
        return cur;
      });
      bumpTalk();
    },
    [talk, bumpTalk, categories],
  );

  rebuildRef.current = rebuild;

  // Синхронное удержание позиции чтения после rebuild и всех дочерних useLayoutEffect (DiffIsland), до paint
  useLayoutEffect(() => {
    const anchor = scrollAnchorRef.current;
    if (!anchor) return;
    scrollAnchorRef.current = null;
    const target = anchor.el.isConnected
      ? {el: anchor.el, top: anchor.top}
      : anchor.fallbackEl?.isConnected && anchor.fallbackTop !== undefined
        ? {el: anchor.fallbackEl, top: anchor.fallbackTop}
        : null;
    if (!target) return;
    const delta = target.el.getBoundingClientRect().top - target.top;
    if (Math.abs(delta) >= 0.5) window.scrollBy(0, delta);
  }, [data, talkTick]);

  // Контракт bench/bench.py: window.D и window.rebuild
  useEffect(() => {
    const win = window as WindowWithContract;
    win.D = data;
    win.rebuild = (next: PageData) => rebuildRef.current(next);
  }, [data]);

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
      announceUnread();
      readVisibleUnread();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  }, [announceUnread, readVisibleUnread]);

  // Подсветка выделенных строк для активного поповера
  useEffect(() => {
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
      if (askEl?.contains(tgt) || tgt === btnEl) return;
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
  // открытые файлы в кадре, по отпусканию — все открытые: иначе невидимые строки-копии разъедутся по высоте
  useEffect(() => {
    const layout = layoutRef.current;
    if (!layout) return;
    let drag: {splitter: HTMLElement; left: number; width: number} | null = null;
    let frame = 0;

    const views = () => [...layout.querySelectorAll<HTMLElement>('[data-file-card][data-open] [data-diff-view]')];
    const alignVisible = () => {
      frame = 0;
      const vh = window.innerHeight || document.documentElement.clientHeight;
      for (const v of views()) {
        const r = v.getBoundingClientRect();
        if (r.bottom > 0 && r.top < vh) alignRows(v);
      }
    };

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const splitter = (e.target as Element | null)?.closest?.('[data-diff-splitter]') as HTMLElement | null;
      const group = splitter?.parentElement;
      if (!splitter || !group || !layout.contains(splitter)) return;
      const rect = group.getBoundingClientRect();
      if (rect.width <= 0) return;
      e.preventDefault();
      drag = {splitter, left: rect.left, width: rect.width};
      splitDragRef.current = true;
      splitter.setPointerCapture?.(e.pointerId);
      layout.dataset.resizing = '1';
    };

    const onPointerMove = (e: PointerEvent) => {
      if (!drag) return;
      layout.style.setProperty('--diff-split', `${clampSplit(e.clientX, drag.left, drag.width)}%`);
      if (!frame) frame = requestAnimationFrame(alignVisible);
    };

    const onPointerUp = (e: PointerEvent) => {
      if (!drag) return;
      // На pointercancel захват мог уже сняться сам: без проверки releasePointerCapture бросил бы,
      // и страница осталась бы в режиме перетаскивания
      if (drag.splitter.hasPointerCapture?.(e.pointerId)) drag.splitter.releasePointerCapture(e.pointerId);
      drag = null;
      delete layout.dataset.resizing;
      if (frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
      views().forEach(alignRows);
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

  const scheduleHeartbeat = useCallback(
    (delayMs?: number) => {
      clearTimeout(heartbeatTimerRef.current);
      if (delayMs !== undefined) {
        heartbeatTimerRef.current = setTimeout(() => void runHeartbeat(), delayMs);
        return;
      }
      void runHeartbeat();

      async function runHeartbeat() {
        clearTimeout(heartbeatTimerRef.current);
        let nextAgentOff: string | null = null;
        try {
          const st = await postJson('alive', {tab: tabIdRef.current});
          nextAgentOff = st.listening ? null : AGENT_OFF;
          setAgentOff(nextAgentOff);
          if (talk.deliver(st.delivered).length) bumpTalk();
          const curRe = reaskRef.current;
          if (curRe && curRe.state === 'late' && curRe.id !== undefined && curRe.id <= st.delivered) {
            setReask({...curRe, state: 'ok'});
          }
        } catch {
          nextAgentOff = 'Сервер страницы не отвечает: комментарии не дойдут';
          setAgentOff(nextAgentOff);
        }
        const curRe = reaskRef.current;
        const queued = talk.hasLate() || (curRe && curRe.state === 'late');
        heartbeatTimerRef.current = setTimeout(runHeartbeat, nextAgentOff || queued ? 5000 : 60000);
      }
    },
    [talk, bumpTalk],
  );

  // Живой режим: heartbeat + long-poll /events
  useEffect(() => {
    if (view) return;
    let disposed = false;
    scheduleHeartbeat();

    async function listenLoop() {
      while (!disposed) {
        try {
          const ev = await postJson('events', {
            version: versionRef.current,
            keys: dataRef.current.files.map(f => f.key),
          });
          if (disposed) return;
          if (ev.data) {
            versionRef.current = ev.data.version;
            rebuildRef.current(ev.data);
          }
        } catch {
          if (disposed) return;
          await new Promise(resolve => setTimeout(resolve, 5000));
        }
      }
    }
    void listenLoop();

    const onPageHide = () => {
      postJson('bye', {tab: tabIdRef.current}, {keepalive: true}).catch(() => {});
    };
    const onPageShow = (e: PageTransitionEvent) => {
      if (e.persisted) scheduleHeartbeat();
    };
    addEventListener('pagehide', onPageHide);
    addEventListener('pageshow', onPageShow);

    return () => {
      disposed = true;
      clearTimeout(heartbeatTimerRef.current);
      removeEventListener('pagehide', onPageHide);
      removeEventListener('pageshow', onPageShow);
    };
  }, [view, talk, bumpTalk, scheduleHeartbeat]);

  const changeStatus = useCallback(
    async (key: number, status: DiscussionStatus) => {
      const res = talk.setStatus(key, status);
      if (!res) return;
      bumpTalk();
      try {
        await postJson('resolve', {id: res.id, status});
      } catch (err) {
        talk.setStatus(key, res.was || 'open');
        bumpTalk();
        showToast(`Статус не сохранён: ${(err as Error).message}`);
      }
    },
    [talk, bumpTalk, showToast],
  );

  // Поле открытой формы живёт в разметке поповера: спрашиваем его в одном месте
  const askInput = () => document.querySelector<HTMLTextAreaElement>('#ask [data-ask-input]');
  // Черновик — и набранный текст, и уже прикреплённые картинки: его форма не закрывается при переходе к другому треду
  const askHasDraft = () =>
    Boolean(askInput()?.value.trim() || document.querySelector('#ask [data-ask-image="pending"]'));

  // Непустую открытую форму — черновик, который человек не должен потерять: возвращаем её в кадр
  const bringAskIntoView = useCallback(() => {
    const askEl = document.getElementById('ask');
    if (!askEl) return;
    askEl.scrollIntoView({block: 'center'});
    askInput()?.focus({preventScroll: true});
  }, []);

  const handleReply = useCallback(
    (threadKey: number, anchorEl: HTMLElement) => {
      if (agentOffRef.current) {
        showToast(agentOffRef.current);
        return;
      }
      const t = talk.thread(threadKey);
      if (!t) return;
      // Повторный «ответить» в другом месте: пустую форму закрываем и открываем новую у своего треда,
      // а набранный черновик не трогаем — возвращаем его форму в кадр
      if (askRef.current.open && askHasDraft()) {
        bringAskIntoView();
        return;
      }
      const picked = threadPicked(talk, t);
      setAsk({
        buttonVisible: false,
        open: true,
        title: '',
        code: '',
        picked,
        reference: anchorEl,
        edit: null,
      });
    },
    [talk, showToast, bringAskIntoView],
  );

  // Отправка сообщения: локальная запись, POST серверу и отметка доставки — общая у вопроса и фидбека
  const postMessage = useCallback(
    async (
      picked: PickedSelection,
      text: string,
      kind?: DiscussionKind,
      images: MessageImage[] = [],
      direct?: boolean,
    ) => {
      const {key, rootKey, payload} = talk.send({
        ...picked,
        text,
        ...(kind ? {kind} : {}),
        ...(direct ? {direct: true as const} : {}),
        ...(images.length ? {images} : {}),
      });
      bumpTalk();
      window.getSelection()?.removeAllRanges();
      try {
        const res = await postJson('message', {...payload, snapshot: dataRef.current.head});
        talk.sent(key, res);
        bumpTalk();
        if (!res.delivered) scheduleHeartbeat(5000);
        return {rootKey, res};
      } catch (err) {
        talk.fail(key, (err as Error).message);
        bumpTalk();
        throw err;
      }
    },
    [talk, bumpTalk, scheduleHeartbeat],
  );

  const sendMessage = useCallback(
    async (picked: PickedSelection, text: string, images: MessageImage[]) => {
      if ((!text && !images.length) || agentOffRef.current) return;
      try {
        await postMessage(picked, text, undefined, images);
      } catch (err) {
        showToast(`Комментарий не отправлен: ${(err as Error).message}`);
      }
    },
    [postMessage, showToast],
  );

  // Правка и отмена — только у сообщения, которое агент ещё не получил: сервер откажет, если уже получил
  const editSent = useCallback(
    async (message: number, text: string) => {
      try {
        await postJson('edit', {id: message, text});
        if (talk.edit(message, text) !== null) bumpTalk();
      } catch (err) {
        showToast(`Сообщение не изменено: ${(err as Error).message}`);
      }
    },
    [talk, bumpTalk, showToast],
  );

  const cancelSent = useCallback(
    async (message: number) => {
      try {
        await postJson('cancel', {id: message});
        if (talk.cancel(message) !== null) bumpTalk();
      } catch (err) {
        showToast(`Сообщение не отменено: ${(err as Error).message}`);
      }
    },
    [talk, bumpTalk, showToast],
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

  // Черновик фидбека уходит и без слушающего агента: сообщение ждёт в очереди, а человек получает ссылку
  // на форму — претензию можно оставить, даже когда агент уже не слушает. direct — сразу в issue, без черновика
  const sendFeedback = useCallback(
    async (text: string, images: MessageImage[], direct?: boolean) => {
      const picked: PickedSelection = {...talk.select({path: null}), rows: []};
      try {
        const {rootKey, res} = await postMessage(picked, text, 'feedback', images, direct);
        noteGeneralThread(rootKey);
        if (!res.delivered) showToast(`Агент не слушает — ${dataRef.current.feedback ?? AGENT_OFF}`);
      } catch (err) {
        showToast(`Фидбек не отправлен: ${(err as Error).message}`);
      }
    },
    [talk, postMessage, noteGeneralThread, showToast],
  );

  const handleSend = useCallback(
    async (text: string, opts?: {direct?: boolean; images?: MessageImage[]}) => {
      const cur = askRef.current;
      const images = opts?.images ?? [];
      if (!text && !images.length) return;
      // Правку сохраняем и без слушающего агента: сообщение всё равно ждёт в очереди
      if (cur.edit) {
        const message = cur.edit.message;
        closeAsk();
        await editSent(message, text);
        return;
      }
      // Фидбек не ждёт слушающего агента: его тред и ссылка на форму нужны человеку и без агента
      if (cur.feedback) {
        closeAsk();
        await sendFeedback(text, images, opts?.direct);
        return;
      }
      const p = cur.picked;
      if (!p || agentOffRef.current) return;
      closeAsk();
      await sendMessage(p, text, images);
    },
    [sendMessage, closeAsk, editSent, sendFeedback],
  );

  // Фиксированная просьба в тред: текст распознаёт агент, а подходит ли тред — его проверка
  const handleFixed = useCallback(
    (threadKey: number, text: string, fits: (t: Thread) => boolean) => {
      if (agentOffRef.current) {
        showToast(agentOffRef.current);
        return;
      }
      const t = talk.thread(threadKey);
      if (!t || !fits(t)) return;
      void sendMessage(threadPicked(talk, t), text, []);
    },
    [talk, sendMessage, showToast],
  );

  // Кнопка «В PR/MR»: в тред уходит обычное сообщение-просьба с фиксированным текстом, по нему агент
  // опознаёт публикацию итога треда; без предпросмотра — ответ агента придёт в тот же тред
  const handleToReview = useCallback(
    (threadKey: number) =>
      handleFixed(threadKey, TO_REVIEW_TEXT, t => t.external !== undefined || (t.start !== null && t.file >= 0)),
    [handleFixed],
  );

  // Кнопка «Создать issue»: черновик — последнее сообщение агента, а выпускает его агент по фиксированному тексту
  const handleToIssue = useCallback(
    (threadKey: number) => handleFixed(threadKey, TO_ISSUE_TEXT, t => t.kind === 'feedback'),
    [handleFixed],
  );

  const threadActions: ThreadActions = useMemo(
    () => ({
      onReply: handleReply,
      onResolve: key => void changeStatus(key, 'resolved'),
      onReopen: key => void changeStatus(key, 'open'),
      onToReview: data.review ? handleToReview : undefined,
      onToIssue: data.feedback ? handleToIssue : undefined,
      onEditMessage: handleEditMessage,
      onCancelMessage: message => void cancelSent(message),
      onOpenImage: showImage,
    }),
    [
      handleReply,
      changeStatus,
      handleToReview,
      data.review,
      handleToIssue,
      data.feedback,
      handleEditMessage,
      cancelSent,
      showImage,
    ],
  );

  const handleReanalyze = useCallback(async () => {
    const curRe = reaskRef.current;
    if (agentOffRef.current) return;
    if (curRe && curRe.state === 'sending') {
      showToast('Повторный анализ уже отправлен');
      return;
    }
    const next: ReaskState = {state: 'sending', analyzed: dataRef.current.analyzed};
    setReask(next);
    try {
      const res = await postJson('message', {kind: 'reanalyze', snapshot: dataRef.current.head});
      // Сервер уже очистил журнал: неотправленные черновики страницы убираем здесь, иначе они переживут очистку
      talk.clearDrafts();
      setReask({...next, id: res.id, state: res.delivered ? 'ok' : 'late'});
      bumpTalk();
      if (!res.delivered) scheduleHeartbeat(5000);
    } catch (err) {
      setReask({...next, state: 'fail', err: (err as Error).message});
    }
  }, [scheduleHeartbeat, showToast, talk, bumpTalk]);

  // Обновление обсуждений PR/MR идёт напрямую через сервер: gh или glab зовёт он, агент не участвует
  const handleRefreshThreads = useCallback(async () => {
    setRefreshingThreads(true);
    try {
      const res = await postJson('refresh-threads', {});
      if (res.warning) {
        showToast(`Обсуждения не обновлены: ${res.warning}`);
      } else {
        showToast(
          `Обсуждения обновлены: всего ${res.total ?? 0}, новых ${res.added ?? 0}, решено в PR/MR ${res.resolved ?? 0}`,
        );
      }
    } catch (err) {
      showToast(`Обсуждения не обновлены: ${(err as Error).message}`);
    } finally {
      setRefreshingThreads(false);
    }
  }, [showToast]);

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

  const handleOpenToc = useCallback((target: string | null, file?: number) => {
    const el =
      file !== undefined ? document.getElementById(`f${file}`) : target ? document.getElementById(target) : null;
    if (file !== undefined) setCurPath(fileToc.filePath(dataRef.current.files[file]));
    if (el) {
      el.scrollIntoView({block: 'start'});
      const focus =
        file !== undefined ? el.querySelector('[data-file-summary]') : el.querySelector('[data-section-heading]') || el;
      if (focus) flash(focus);
    }
    if (!wide()) setPanelOpen(false);
  }, []);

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
            `[data-sent="${t.key}"][data-message-index="${index}"], [data-sent-file="${t.key}"] [data-message-index="${index}"]`,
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
      if (talk.thread(threadKey)?.resolved) void changeStatus(threadKey, 'open');
      handleOpenMessage(threadKey, index);
    },
    [talk, changeStatus, handleOpenMessage],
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
  const readingOrder = fileToc.reading(data.files, data.ann.groups, Object.keys(categories)).flatMap(s => s.files);
  const panelGroups = talk.listing(readingOrder);

  const total = data.files.reduce<[number, number]>((s, f) => [s[0] + (f.add ?? 0), s[1] + (f.del ?? 0)], [0, 0]);
  const docPage = docMode(data);
  const placed = new Set(data.ann.groups.flatMap(g => (g.files || []).map(x => x.file)));
  const unplaced = data.files
    .map((_f, i) => i)
    .filter(i => !placed.has(i) && (data.files[i].category || '') in categories);
  const numbers = fileToc.outline(data.ann.groups);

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
        hasLive={Boolean(data.live)}
        hasFresh={data.files.some(f => Boolean(f.fresh?.length))}
        panelOpen={panelOpen}
        counts={counts}
        unreadCount={unreadList.length}
        thinkingIds={thinkingIds}
        reask={reask}
        agentOff={agentOff}
        canRefreshThreads={Boolean(data.review)}
        refreshingThreads={refreshingThreads}
        feedback={data.feedback}
        onTogglePanel={() => {
          if (!panelOpen) setPanelTab('talk');
          setPanelOpen(cur => !cur);
        }}
        onExpandAll={() => handleExpandAll(true)}
        onCollapseAll={() => handleExpandAll(false)}
        onReanalyze={() => void handleReanalyze()}
        onRefreshThreads={() => void handleRefreshThreads()}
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
            {!view && (
              <>
                {' '}
                ·{' '}
                <span
                  data-mode={data.live ? 'live' : 'snapshot'}
                  title={
                    data.live
                      ? 'Страница сама подтягивает новые правки рабочего дерева'
                      : 'Разбор по цели: новые правки рабочего дерева на страницу не попадают'
                  }
                >
                  {data.live ? 'live — следит за правками' : 'фиксированный снимок'}
                </span>
              </>
            )}
            {data.rules && (
              <>
                {' '}
                · правила: <code class={CODE_CLS}>{data.rules}</code>
              </>
            )}
          </div>
          <div class={`${BOX_CLS} ${SCROLL_MT}`} id="general" hidden={!generalThreads.length}>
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
            <ReadingOrder groups={data.ann.groups} hasMech={unplaced.length > 0} />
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
          {data.ann.groups.map((g, k) => {
            // Описание группы — первое сообщение её треда: на него отвечают и его решают как общий summary
            const groupThread = talk.group(k);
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
                  {groupThread ? (
                    <div class="text-[17px] my-3 max-w-[1000px]">
                      <ThreadBox thread={groupThread} view={view} actions={threadActions} />
                    </div>
                  ) : g.description ? (
                    <div class="text-[17px] my-3 max-w-[1000px]">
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
          buttonVisible={ask.buttonVisible}
          askOpen={ask.open}
          title={ask.title}
          code={ask.code}
          reference={ask.reference}
          agentOff={ask.edit || ask.feedback ? null : agentOff}
          canRequestDelete={Boolean(ask.picked?.rows.length)}
          edit={ask.edit}
          feedback={ask.feedback}
          onOpenFromButton={() => setAsk(cur => (cur.picked ? {...cur, buttonVisible: false, open: true} : cur))}
          onSend={(text, opts) => void handleSend(text, opts)}
          onCancel={closeAsk}
          onNotice={showToast}
        />
      )}
      <ImageLightbox url={lightbox} onClose={() => setLightbox(null)} />
      <Toast items={toastItems} />
    </>
  );
}
