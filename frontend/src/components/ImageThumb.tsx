// Миниатюра вложения одной высоты для превью формы и тредов: фиксированный размер не даёт строкам диффа
// и их невидимым копиям разъезжаться, пока картинка грузится.
import type {MessageImage} from '../types.ts';

export function ImageThumb({
  image,
  small = false,
  zoom = false,
  dataAsk,
}: {
  image: MessageImage;
  small?: boolean;
  zoom?: boolean;
  dataAsk?: 'pending' | 'edit';
}) {
  const size = small ? 'h-20 max-w-[180px]' : 'h-24 max-w-[240px]';
  return (
    <img
      src={image.url}
      alt={image.name || 'скриншот'}
      data-ask-image={dataAsk}
      class={`${size} w-auto object-contain rounded-md border border-base-content/15${zoom ? ' cursor-zoom-in' : ''}`}
    />
  );
}
