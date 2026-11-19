// Стопка уведомлений в правом нижнем углу: растёт вверх и скроллится внутри ограниченной высоты.
// Ловить момент помогает живое состояние, а не память, поэтому тост исчезает сам — по таймеру или когда
// его сообщение показано на экране.
import {useEffect, useRef} from 'preact/hooks';

export interface ToastItem {
  key: string;
  text: string;
  // Непрочитанное сообщение агента: клик ведёт к нему и закрывает тост
  onClick?: () => void;
}

const ALERT_CLS =
  'alert bg-[var(--cmt)] border border-[var(--cmt-edge)] shadow-lg text-sm py-2 px-3 max-w-[min(420px,90vw)]';

export function Toast({items}: {items: ToastItem[]}) {
  const listRef = useRef<HTMLDivElement>(null);

  // Новое сообщение — у нижнего края стопки: при переполнении прокрутка уходит к нему
  useEffect(() => {
    const list = listRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [items.length]);

  return (
    <div
      id="toast"
      class="toast toast-end toast-bottom z-40 flex-col max-h-[60vh] overflow-y-auto"
      style={{display: items.length ? 'flex' : 'none'}}
      ref={listRef}
    >
      {items.map(item =>
        item.onClick ? (
          <button
            key={item.key}
            type="button"
            data-toast-unread="1"
            class={`${ALERT_CLS} gap-1.5 text-left cursor-pointer`}
            title="Перейти к сообщению агента"
            onClick={item.onClick}
          >
            <span class="shrink-0">🤖</span>
            <span class="line-clamp-4">{item.text}</span>
          </button>
        ) : (
          <div key={item.key} class={ALERT_CLS}>
            <span>{item.text}</span>
          </div>
        ),
      )}
    </div>
  );
}
