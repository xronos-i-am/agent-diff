// Точка входа страницы: читает #data и монтирует Preact-приложение в #root.
import {h, render} from 'preact';
import {App} from './components/App.tsx';
import type {CategoryKey, PageData} from './types.ts';

// Контракт с механикой проверяется тестом tests/test_page.py по этой таблице
const CATEGORY: Record<CategoryKey, string> = {
  renamed: 'Переименованы',
  nocontent: 'Без содержимого',
  deleted: 'Удалены',
  binary: 'Бинарные',
  generated: 'Сгенерированные',
  read: 'Остальное',
};

const dataEl = document.getElementById('data');
const initialData: PageData = JSON.parse(dataEl?.textContent || '{}');
const root = document.getElementById('root');
if (root) {
  render(h(App, {initialData, categories: CATEGORY}), root);
}
