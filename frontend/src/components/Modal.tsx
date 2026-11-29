// Общая оболочка модалки DaisyUI: затемнение, крестик и закрытие по Esc и клику мимо содержимого.
import type {ComponentChildren, RefObject} from 'preact';

export interface ModalProps {
  dialogRef: RefObject<HTMLDialogElement | null>;
  // Атрибут-метка окна: по нему компонент узнают тесты и внешний код
  attrs: {[key: `data-${string}`]: string};
  closeData: string;
  closeLabel: string;
  boxClass?: string;
  onClose: () => void;
  children: ComponentChildren;
}

export function Modal({dialogRef, attrs, closeData, closeLabel, boxClass = '', onClose, children}: ModalProps) {
  return (
    // biome-ignore lint/a11y/useKeyWithClickEvents: фон модалки закрывает её мышью, а клавиатуре служат Esc и крестик
    <dialog
      ref={dialogRef}
      class="modal"
      {...attrs}
      onCancel={e => {
        e.preventDefault();
        onClose();
      }}
      onClick={e => {
        // Клик мимо содержимого — по фону модалки: сам dialog, а не modal-box
        if (e.target === dialogRef.current) onClose();
      }}
    >
      <div class={`modal-box max-w-[min(96vw,1400px)] p-3 bg-base-100 ${boxClass}`}>
        <button
          type="button"
          class="btn btn-sm btn-circle btn-ghost absolute right-2 top-2 z-10"
          data-a={closeData}
          title="Закрыть (Esc)"
          aria-label={closeLabel}
          onClick={onClose}
        >
          ✕
        </button>
        {children}
      </div>
    </dialog>
  );
}
