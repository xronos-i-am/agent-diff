// Лайтбокс вложения: одна картинка на DaisyUI-модалке, закрытие по Esc, клику по фону и крестику.
import {useEffect, useRef} from 'preact/hooks';
import {Modal} from './Modal.tsx';

export function ImageLightbox({url, onClose}: {url: string | null; onClose: () => void}) {
  const ref = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (url && !dialog.open) dialog.showModal();
    if (!url && dialog.open) dialog.close();
  }, [url]);

  return (
    <Modal
      dialogRef={ref}
      attrs={{'data-image-lightbox': '1'}}
      closeData="close-image"
      closeLabel="Закрыть изображение"
      onClose={onClose}
    >
      {url && <img src={url} alt="Вложение" class="max-h-[85vh] w-auto mx-auto rounded-md" />}
    </Modal>
  );
}
