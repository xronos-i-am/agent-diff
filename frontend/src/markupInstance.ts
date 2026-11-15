// Единый экземпляр рендерера Markdown для всей страницы.
import {createMarkup} from './markup.ts';

export const markup = createMarkup();
export const renderMd = markup.render;
