// Компоненты отображения Markdown и однострочного кода в разметке страницы.
import {useLayoutEffect, useRef} from 'preact/hooks';
import {renderMd} from '../markupInstance.ts';

export function Markdown({text}: {text: unknown}) {
  const ref = useRef<HTMLDivElement>(null);
  const html = renderMd(text);
  useLayoutEffect(() => {
    if (ref.current) ref.current.innerHTML = html;
  }, [html]);
  return <div ref={ref} style={{minWidth: 0}} />;
}

export function InlineCode({text}: {text: string}) {
  const parts = text.split(/(`[^`]+`)/g);
  return (
    <>
      {parts.map((part, idx) =>
        part.startsWith('`') && part.endsWith('`') && part.length >= 3 ? (
          <code key={idx}>{part.slice(1, -1)}</code>
        ) : (
          part
        ),
      )}
    </>
  );
}
