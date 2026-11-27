// Браузерные операции страницы: запросы к серверу, буфер обмена и экспорт «живой» HTML-копии.
import type {PageData} from './types.ts';

interface SaveFileWritable {
  write(data: string): Promise<void>;
  close(): Promise<void>;
}

interface SaveFileHandle {
  name: string;
  createWritable(): Promise<SaveFileWritable>;
}

type WindowWithPicker = Window & {
  showSaveFilePicker?: (opts: {
    suggestedName: string;
    types: Array<{description: string; accept: Record<string, string[]>}>;
  }) => Promise<SaveFileHandle>;
};

export async function postJson(action: string, body: unknown, extra?: RequestInit) {
  let r: Response;
  try {
    r = await fetch(action, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
      ...extra,
    });
  } catch {
    throw new Error('сервер страницы не отвечает — закройте окно и откройте страницу заново');
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error([data.error || `ошибка сервера (${r.status})`, data.hint].filter(Boolean).join('; '));
  return data;
}

// Буфер обмена: navigator.clipboard, а без него — временный textarea; false, если не вышло ни то, ни другое
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const t = document.createElement('textarea');
    t.value = text;
    t.style.cssText = 'position:fixed;opacity:0;top:0';
    document.body.appendChild(t);
    t.select();
    try {
      return document.execCommand('copy');
    } catch {
      return false;
    } finally {
      t.remove();
    }
  }
}

export function buildExportHtml(data: PageData): string {
  const doc = document.documentElement.cloneNode(true) as HTMLElement;
  // #layout живёт внутри #root, поэтому пропорция снимается до очистки: копия открывается с равными колонками
  doc.querySelector<HTMLElement>('#layout')?.style.removeProperty('--diff-split');
  doc.querySelector('#root')?.replaceChildren();
  const clonedData = doc.querySelector('#data');
  if (clonedData) clonedData.textContent = JSON.stringify(data).replace(/<\//g, '<\\/');
  return `<!doctype html>\n${doc.outerHTML}`;
}

export async function saveExportedHtml(data: PageData, showToast: (msg: string) => void) {
  const html = buildExportHtml(data);
  const name = `agent-diff-${data.repo.replace(/^.*[\\/]/, '')}-${data.head.slice(0, 10)}.html`;
  // В окне Chrome --app= нет кнопки загрузок на тулбаре, и пузырь <a download> уезжает за левый край: диалог обходит его
  const picker = (window as WindowWithPicker).showSaveFilePicker;
  if (typeof picker === 'function') {
    let handle: SaveFileHandle | undefined;
    try {
      handle = await picker({
        suggestedName: name,
        types: [{description: 'HTML', accept: {'text/html': ['.html']}}],
      });
    } catch (err) {
      if ((err as Error).name === 'AbortError') return;
    }
    if (handle) {
      try {
        const writable = await handle.createWritable();
        await writable.write(html);
        await writable.close();
        showToast(`Сохранено: ${handle.name}`);
      } catch (err) {
        showToast(`Не удалось сохранить: ${(err as Error).message}`);
      }
      return;
    }
  }
  const url = URL.createObjectURL(new Blob([html], {type: 'text/html'}));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  showToast(`Сохранено в загрузки: ${name}`);
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
