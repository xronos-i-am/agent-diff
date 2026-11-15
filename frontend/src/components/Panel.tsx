// Боковая панель навигации: вкладки «Обсуждения», «Порядок чтения» и «Дерево».
import {useLayoutEffect, useRef} from 'preact/hooks';
import {label, lineLabel, type PanelTab, plural, TAB_LABELS} from '../format.ts';
import type {ListingGroup, Thread} from '../talk.ts';
import * as fileToc from '../toc.ts';
import type {AnalysisFile, CategoryKey, PageData} from '../types.ts';

export interface PanelProps {
  open: boolean;
  tab: PanelTab;
  view: boolean;
  data: PageData;
  categories: Record<CategoryKey, string>;
  groups: ListingGroup[];
  folded: Set<string>;
  curPath: string | null;
  lastOpened: number | null;
  onClose: () => void;
  onSelectTab: (tab: PanelTab) => void;
  onToggleDir: (path: string) => void;
  onOpenToc: (target: string | null, file?: number) => void;
  onOpenDiscussion: (key: number) => void;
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
      class={`pitem tfile${cur ? ' cur' : ''}`}
      data-file={fileIndex}
      title={full}
      style={{paddingLeft: `${12 + depth * 14}px`}}
      onClick={() => onOpenToc(null, fileIndex)}
    >
      <span class="tpath">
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
  onOpen,
}: {
  thread: Thread;
  withPath: boolean;
  view: boolean;
  isCurrent: boolean;
  onOpen: (key: number) => void;
}) {
  const meta = [
    thread.replies
      ? `↳ ${thread.replies} ${plural(thread.replies)} · последний ${thread.last === 'agent' ? '🤖' : '👤'}`
      : '',
    thread.lost ? '⚠ строка изменилась' : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const whereText = (withPath && thread.path !== null ? thread.path : '') + lineLabel(thread);

  return (
    <button
      type="button"
      class={`pitem${thread.resolved ? ' pres' : ''}${isCurrent ? ' cur' : ''}`}
      data-key={thread.key}
      onClick={() => onOpen(thread.key)}
    >
      <span class="pl1">
        <span>{thread.author === 'agent' ? '🤖' : '👤'}</span>
        {whereText && <span class="pwhere">{whereText}</span>}
        <span class="ptext">{thread.text}</span>
        {thread.failed ? (
          <span class="st bad" title="не отправлено">
            ✗
          </span>
        ) : thread.waiting && !view ? (
          <span title="ждёт ответа">⏳</span>
        ) : null}
      </span>
      {meta && <span class="pmeta">{meta}</span>}
    </button>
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
              class="tdir"
              data-dir={n.path}
              aria-expanded={!shut}
              title={n.path}
              style={{paddingLeft: `${12 + depth * 14}px`}}
              onClick={() => onToggleDir(n.path)}
            >
              <span class="tarrow">{shut ? '▸' : '▾'}</span>
              <span class="tpath">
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
  categories,
  groups,
  folded,
  curPath,
  lastOpened,
  onClose,
  onSelectTab,
  onToggleDir,
  onOpenToc,
  onOpenDiscussion,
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

  const groupTitle = (g: ListingGroup) =>
    g.kind === 'general' ? 'Общие' : g.kind === 'out' ? 'Вне диффа' : label(data.files[g.file ?? 0]);

  const sections = tab === 'order' ? fileToc.reading(data.files, data.ann.groups, Object.keys(categories)) : [];
  const treeNodes = tab === 'tree' && data.files.length ? fileToc.tree(data.files) : [];

  return (
    <aside id="panel" hidden={!open} aria-label={TAB_LABELS[tab]}>
      <div class="ptabs" role="tablist">
        <button
          type="button"
          class="ptab"
          role="tab"
          data-tab="talk"
          aria-selected={tab === 'talk'}
          title="Обсуждения"
          aria-label="Обсуждения"
          onClick={() => switchTab('talk')}
        >
          💬
        </button>
        <button
          type="button"
          class="ptab"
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
          class="ptab"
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
          class="pclose"
          data-a="close-panel"
          title="Закрыть (Esc)"
          aria-label="закрыть панель"
          onClick={onClose}
        >
          ✕
        </button>
      </div>
      <div class="plist" ref={listRef}>
        {tab === 'talk' &&
          (groups.length ? (
            groups.map((g, gi) => {
              const title = groupTitle(g);
              return (
                <section key={`${g.kind}-${g.file ?? gi}`} class="pgroup">
                  <h4 title={title}>
                    <bdi>{title}</bdi>
                  </h4>
                  {g.threads.map(t => (
                    <PanelThreadItem
                      key={t.key}
                      thread={t}
                      withPath={g.kind === 'out'}
                      view={view}
                      isCurrent={t.key === lastOpened}
                      onOpen={onOpenDiscussion}
                    />
                  ))}
                </section>
              );
            })
          ) : (
            <div class="muted pempty">Обсуждений пока нет</div>
          ))}

        {tab === 'order' &&
          (sections.length ? (
            sections.map(sec => {
              const title = sec.kind === 'group' ? sec.title : categories[sec.key as CategoryKey] || sec.key;
              const theme = sec.kind === 'group' ? sec.theme : '';
              const nested = sec.kind === 'group' ? sec.nested : false;
              return (
                <div key={sec.target}>
                  {theme && <div class="ptheme">{theme}</div>}
                  <section class={`pgroup${nested ? ' psub' : ''}`}>
                    <h4>
                      <button
                        type="button"
                        class="thead"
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
            <div class="muted pempty">Файлов нет</div>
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
            <div class="muted pempty">Файлов нет</div>
          ))}
      </div>
    </aside>
  );
}
