// Лайтбокс вложения: одна картинка на DaisyUI-модалке, закрытие по Esc, клику по фону и крестику.
import {useEffect, useRef} from 'preact/hooks';

export function ImageLightbox({url, onClose}: {url: string | null; onClose: () => void}) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (url && !dialog.open) dialog.showModal();
    if (!url && dialog.open) dialog.close();
  }, [url]);

  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: фон модалки закрывает её мышью, а клавиатуре служат Esc и крестик
    <dialog
      ref={ref}
      class="modal"
      data-image-lightbox="1"
      onCancel={e => {
        e.preventDefault();
        onClose();
      }}
      onClick={e => {
        // Клик мимо картинки — по фону модалки: сам dialog, а не modal-box
        if (e.target === ref.current) onClose();
      }}
    >
      <div class="modal-box max-w-[min(96vw,1400px)] p-3 bg-base-100">
        <button
          type="button"
          class="btn btn-sm btn-circle btn-ghost absolute right-2 top-2 z-10"
          data-a="close-image"
          title="Закрыть (Esc)"
          aria-label="Закрыть изображение"
          onClick={onClose}
        >
          ✕
        </button>
        {url && <img src={url} alt="Вложение" class="max-h-[85vh] w-auto mx-auto rounded-md" />}
      </div>
    </dialog>
  );
}
