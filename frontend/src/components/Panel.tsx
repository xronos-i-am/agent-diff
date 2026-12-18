// Боковая панель навигации: вкладки «Треды», «Порядок чтения» и «Дерево».
import {useLayoutEffect, useRef} from 'preact/hooks';
import {label, messageLinks, type PanelTab, previewText, TAB_LABELS} from '../format.ts';
import type {ListingGroup, Thread} from '../talk.ts';
import * as fileToc from '../toc.ts';
import type {AnalysisFile, AnnotationGroup, CategoryKey, PageData} from '../types.ts';

export interface PanelProps {
  open: boolean;
  tab: PanelTab;
  view: boolean;
  data: PageData;
  annGroups: AnnotationGroup[];
  categories: Record<CategoryKey, string>;
  groups: ListingGroup[];
  // Непрочитанные сообщения агента по ключу треда и их id: подсветка строк и счётчик в главной строке
  unreadByThread: Map<number, number>;
  unreadIds: Set<number>;
  folded: Set<string>;
  curPath: string | null;
  lastOpened: number | null;
  onClose: () => void;
  onSelectTab: (tab: PanelTab) => void;
  onToggleDir: (path: string) => void;
  onOpenToc: (target: string | null, file?: number) => void;
  onOpenDiscussion: (key: number) => void;
  onOpenMessage: (key: number, index: number) => void;
}

const PITEM_BASE =
  'block w-full text-left border-0 border-l-[3px] py-1 pr-3 text-sm leading-snug cursor-pointer hover:bg-base-200';
const EMPTY_CLS = 'p-3 text-sm text-base-content/60';
// Отступ вложенных ссылок на сообщения: тот же шаг, что у вложенных файлов и групп в дереве
const NESTED_PAD = `${12 + 2 * 14}px`;

function pitemCls(active: boolean, extra = ''): string {
  return `${PITEM_BASE} ${extra}${active ? 'border-l-primary bg-[var(--sent)]' : 'border-l-transparent bg-transparent'}`;
}

function TocFileButton({
  fileIndex,
  file,
  text,
  depth,
  curPath,
  onOpenToc,
}: {
  fileIndex: number;
  file: AnalysisFile;
  text: string;
  depth: number;
  curPath: string | null;
  onOpenToc: (target: string | null, file?: number) => void;
}) {
  const cur = curPath !== null && (file.new === curPath || file.old === curPath);
  const full = label(file);
  return (
    <button
      type="button"
      class={pitemCls(cur)}
      data-panel-item="1"
      data-file={fileIndex}
      title={full}
      style={{paddingLeft: `${12 + depth * 14}px`}}
      onClick={() => onOpenToc(null, fileIndex)}
    >
      <span class="__ad-tpath block min-w-0 font-mono">
        <bdi>{text}</bdi>
      </span>
    </button>
  );
}

function PanelThreadItem({
  thread,
  withPath,
  view,
  isCurrent,
  unread,
  unreadIds,
  onOpen,
  onOpenMessage,
}: {
  thread: Thread;
  withPath: boolean;
  view: boolean;
  isCurrent: boolean;
  unread: number;
  unreadIds: Set<number>;
  onOpen: (key: number) => void;
  onOpenMessage: (key: number, index: number) => void;
}) {
  // Источник и метки импортированного треда: локальный статус живёт отдельно от статуса в PR/MR
  const meta = [
    thread.deleted ? 'удалено' : '',
    thread.external ? (thread.external.source === 'github' ? 'GitHub' : 'GitLab') : '',
    thread.external?.outdated ? 'устарело' : '',
    thread.external?.resolved_externally ? 'Решён в PR/MR' : '',
    thread.outdated && !thread.deleted ? 'удалено' : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const pathText = withPath && thread.path !== null ? thread.path : '';
  const {links, hidden} = messageLinks(thread);
  const totalMessages = thread.replies + 1;
  const rootUnread = thread.author === 'agent' && typeof thread.id === 'number' && unreadIds.has(thread.id);
  const rootItem = thread.items[0];
  const rootImages = rootItem && rootItem.type !== 'wait' ? rootItem.images : undefined;

  return (
    <div>
      <button
        type="button"
        class={pitemCls(
          isCurrent,
          `pl-[26px] ${thread.resolved || thread.deleted ? 'opacity-55 ' : ''}${rootUnread ? 'bg-primary/10 ' : ''}`,
        )}
        data-panel-item="1"
        data-key={thread.key}
        onClick={() => onOpen(thread.key)}
      >
        <span class="flex gap-1.5 items-baseline">
          <span>{thread.author === 'agent' ? '🤖' : '👤'}</span>
          {pathText && <span class="flex-none font-mono text-base-content/60">{pathText}</span>}
          <span class="flex-1 min-w-0 truncate">{previewText(thread.text, rootImages)}</span>
          {unread > 0 ? (
            <span
              data-unread={unread}
              class="flex-none rounded px-1 font-mono text-[13px] font-semibold text-primary"
              title={`сообщений в треде: ${totalMessages}, непрочитанных: ${unread}`}
            >
              ✉ {totalMessages}/{unread}
            </span>
          ) : thread.replies >= 3 ? (
            <span
              data-thread-count={totalMessages}
              class="flex-none rounded px-1 font-mono text-[13px] text-base-content/60"
              title={`сообщений в треде: ${totalMessages}`}
            >
              ✉ {totalMessages}
            </span>
          ) : null}
          {thread.failed ? (
            <span class="inline-block w-4 text-center font-bold text-error cursor-help" title="не отправлено">
              ✗
            </span>
          ) : thread.waiting && !view ? (
            <span title="ждёт ответа">⏳</span>
          ) : null}
        </span>
        {meta && <span class="block pl-[1.7em] text-[13px] text-base-content/60">{meta}</span>}
      </button>
      {hidden > 0 && (
        <div class="py-0.5 text-sm leading-snug text-base-content/60" style={{paddingLeft: NESTED_PAD}}>
          …
        </div>
      )}
      {links.map(link => {
        const isLinkUnread = link.author === 'agent' && link.id !== undefined && unreadIds.has(link.id);
        return (
          <button
            key={link.index}
            type="button"
            class={`block w-full text-left border-0 border-l-[3px] border-l-transparent py-0.5 pr-3 text-sm leading-snug cursor-pointer hover:bg-base-200${isLinkUnread ? ' bg-primary/10' : ''}`}
            data-message-link={link.index}
            data-unread-link={isLinkUnread ? '1' : undefined}
            style={{paddingLeft: NESTED_PAD}}
            onClick={() => onOpenMessage(thread.key, link.index)}
          >
            <span class="flex gap-1.5 items-baseline">
              <span class="flex-none">{link.author === 'agent' ? '🤖' : '👤'}</span>
              <span
                class={`flex-none font-mono text-[13px] ${link.failed ? 'font-bold text-error' : 'text-base-content/60'}`}
              >
                {link.failed ? '✗' : link.id === undefined ? '⏳' : `#${link.id}`}
              </span>
              <span class="flex-1 min-w-0 truncate">{link.text}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

function TreeNodes({
  nodes,
  depth,
  files,
  folded,
  curPath,
  onToggleDir,
  onOpenToc,
}: {
  nodes: fileToc.TreeNode[];
  depth: number;
  files: AnalysisFile[];
  folded: Set<string>;
  curPath: string | null;
  onToggleDir: (path: string) => void;
  onOpenToc: (target: string | null, file?: number) => void;
}) {
  return (
    <>
      {nodes.map(n => {
        if (n.type === 'file') {
          return (
            <TocFileButton
              key={`f-${n.file}`}
              fileIndex={n.file}
              file={files[n.file]}
              text={n.label}
              depth={depth}
              curPath={curPath}
              onOpenToc={onOpenToc}
            />
          );
        }
        const shut = folded.has(n.path);
        return (
          <div key={`d-${n.path}`}>
            <button
              type="button"
              class="flex gap-1 w-full text-left border-0 bg-transparent py-[3px] px-3 text-sm leading-snug cursor-pointer hover:bg-base-200"
              data-dir={n.path}
              aria-expanded={!shut}
              title={n.path}
              style={{paddingLeft: `${12 + depth * 14}px`}}
              onClick={() => onToggleDir(n.path)}
            >
              <span class="flex-none w-4 text-base-content/60">{shut ? '▸' : '▾'}</span>
              <span class="__ad-tpath block min-w-0 font-mono">
                <bdi>{n.name}/</bdi>
              </span>
            </button>
            {!shut && (
              <TreeNodes
                nodes={n.children}
                depth={depth + 1}
                files={files}
                folded={folded}
                curPath={curPath}
                onToggleDir={onToggleDir}
                onOpenToc={onOpenToc}
              />
            )}
          </div>
        );
      })}
    </>
  );
}

export function Panel({
  open,
  tab,
  view,
  data,
  annGroups,
  categories,
  groups,
  unreadByThread,
  unreadIds,
  folded,
  curPath,
  lastOpened,
  onClose,
  onSelectTab,
  onToggleDir,
  onOpenToc,
  onOpenDiscussion,
  onOpenMessage,
}: PanelProps) {
  const listRef = useRef<HTMLDivElement>(null);
  const shownTabRef = useRef<PanelTab>(tab);
  const tabScrollRef = useRef<Partial<Record<PanelTab, number>>>({});

  const switchTab = (next: PanelTab) => {
    if (listRef.current) tabScrollRef.current[tab] = listRef.current.scrollTop;
    onSelectTab(next);
  };

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!open || !list) return;
    if (shownTabRef.current !== tab) {
      list.scrollTop = tabScrollRef.current[tab] || 0;
      shownTabRef.current = tab;
    }
  }, [open, tab]);

  const groupTitle = (g: ListingGroup) => (g.kind === 'file' ? label(data.files[g.file ?? 0]) : data.titles[g.kind]);

  const sections = tab === 'order' ? fileToc.reading(data.files, annGroups, Object.keys(categories)) : [];
  const treeNodes = tab === 'tree' && data.files.length ? fileToc.tree(data.files) : [];

  return (
    <aside
      id="panel"
      class="fixed left-0 top-[var(--bar-h,48px)] bottom-0 w-[min(360px,90vw)] flex flex-col bg-base-100 border-r border-base-content/15 z-[15] shadow-xl"
      hidden={!open}
      aria-label={TAB_LABELS[tab]}
    >
      <div class="tabs tabs-border tabs-sm items-center gap-1 px-2 pt-1 border-b border-base-content/15" role="tablist">
        <button
          type="button"
          class={`tab${tab === 'talk' ? ' tab-active font-semibold' : ''}`}
          role="tab"
          data-tab="talk"
          aria-selected={tab === 'talk'}
          title="Треды"
          aria-label="Треды"
          onClick={() => switchTab('talk')}
        >
          💬
        </button>
        <button
          type="button"
          class={`tab${tab === 'order' ? ' tab-active font-semibold' : ''}`}
          role="tab"
          data-tab="order"
          aria-selected={tab === 'order'}
          title="Порядок чтения"
          aria-label="Порядок чтения"
          onClick={() => switchTab('order')}
        >
          ☰
        </button>
        <button
          type="button"
          class={`tab${tab === 'tree' ? ' tab-active font-semibold' : ''}`}
          role="tab"
          data-tab="tree"
          aria-selected={tab === 'tree'}
          title="Дерево"
          aria-label="Дерево"
          onClick={() => switchTab('tree')}
        >
          🗀
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-xs text-sm ml-auto"
          data-a="close-panel"
          title="Закрыть (Esc)"
          aria-label="закрыть панель"
          onClick={onClose}
        >
          ✕
        </button>
      </div>
      <div class="flex-1 overflow-y-auto pb-3" ref={listRef}>
        {tab === 'talk' &&
          (groups.length ? (
            groups.map((g, gi) => {
              const title = groupTitle(g);
              return (
                <section key={`${g.kind}-${g.file ?? gi}`}>
                  <h4
                    class="__ad-tpath mx-3 mt-2.5 mb-0.5 font-mono font-semibold text-[13px] text-base-content/60"
                    title={title}
                  >
                    <bdi>{title}</bdi>
                  </h4>
                  {g.threads.map(t => (
                    <PanelThreadItem
                      key={t.key}
                      thread={t}
                      withPath={g.kind === 'out'}
                      view={view}
                      isCurrent={t.key === lastOpened}
                      unread={unreadByThread.get(t.key) ?? 0}
                      unreadIds={unreadIds}
                      onOpen={onOpenDiscussion}
                      onOpenMessage={onOpenMessage}
                    />
                  ))}
                </section>
              );
            })
          ) : (
            <div class={EMPTY_CLS}>Тредов пока нет</div>
          ))}

        {tab === 'order' &&
          (sections.length ? (
            sections.map(sec => {
              const title = sec.kind === 'group' ? sec.title : categories[sec.key as CategoryKey] || sec.key;
              const theme = sec.kind === 'group' ? sec.theme : '';
              const nested = sec.kind === 'group' ? sec.nested : false;
              return (
                <div key={sec.target}>
                  {theme && <div class="mx-3 mt-3 font-semibold text-[13px]">{theme}</div>}
                  <section>
                    <h4 class={`${nested ? 'ml-[26px]' : 'ml-3'} mr-3 mt-2.5 mb-0.5`}>
                      <button
                        type="button"
                        class="block w-full text-left font-mono font-semibold text-[13px] text-base-content/60 truncate cursor-pointer bg-transparent border-0 p-0 hover:text-base-content"
                        data-target={sec.target}
                        title={title}
                        onClick={() => onOpenToc(sec.target)}
                      >
                        {title}
                      </button>
                    </h4>
                    {sec.files.map(i => (
                      <TocFileButton
                        key={i}
                        fileIndex={i}
                        file={data.files[i]}
                        text={label(data.files[i])}
                        depth={nested ? 2 : 1}
                        curPath={curPath}
                        onOpenToc={onOpenToc}
                      />
                    ))}
                  </section>
                </div>
              );
            })
          ) : (
            <div class={EMPTY_CLS}>Файлов нет</div>
          ))}

        {tab === 'tree' &&
          (data.files.length ? (
            <TreeNodes
              nodes={treeNodes}
              depth={0}
              files={data.files}
              folded={folded}
              curPath={curPath}
              onToggleDir={onToggleDir}
              onOpenToc={onOpenToc}
            />
          ) : (
            <div class={EMPTY_CLS}>Файлов нет</div>
          ))}
      </div>
    </aside>
  );
}
