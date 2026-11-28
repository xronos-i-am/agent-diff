// Карта CDN для страницы: импорты страницы и внешние стили. Версии прямых зависимостей берутся из
// pnpm-lock, а не из node_modules, поэтому карта и lock не расходятся. Стили лежат рядом с импортами,
// чтобы page.py брал и их из одного источника.
import {execFileSync} from 'node:child_process';
import {writeFileSync} from 'node:fs';
import {dirname} from 'node:path';
import {fileURLToPath} from 'node:url';

const frontend = dirname(dirname(fileURLToPath(import.meta.url)));
const out = process.argv[2];
if (!out) {
  console.error('importmap: укажите путь к файлу карты');
  process.exit(2);
}

const listed = JSON.parse(
  execFileSync('pnpm', ['list', '--json', '--depth', '0', '--lockfile-only'], {cwd: frontend, encoding: 'utf8'}),
);
const versions = listed[0]?.dependencies ?? {};
const version = name => {
  const found = versions[name]?.version;
  if (!found) throw new Error(`importmap: в pnpm list нет зависимости ${name}`);
  return found;
};
const base = 'https://cdn.jsdelivr.net/npm';
const moduleUrl = (name, subpath = '') => `${base}/${name}@${version(name)}/${subpath}${subpath ? '/' : ''}+esm`;
const styleUrl = (name, path) => `${base}/${name}@${version(name)}/${path}`;

const map = {
  imports: {
    preact: moduleUrl('preact'),
    'preact/hooks': moduleUrl('preact', 'hooks'),
    'preact/jsx-runtime': moduleUrl('preact', 'jsx-runtime'),
    'markdown-it': moduleUrl('markdown-it'),
    mermaid: moduleUrl('mermaid'),
    '@floating-ui/dom': moduleUrl('@floating-ui/dom'),
    'diff2html/lib-esm/types.js': moduleUrl('diff2html', 'lib-esm/types.js'),
    'diff2html/lib-esm/ui/js/diff2html-ui-base.js': moduleUrl('diff2html', 'lib-esm/ui/js/diff2html-ui-base.js'),
    'highlight.js/lib/common': moduleUrl('highlight.js', 'lib/common'),
  },
  styles: [
    {
      href: styleUrl('highlight.js', 'styles/github.min.css'),
      media: 'screen and (prefers-color-scheme: light)',
    },
    {
      href: styleUrl('highlight.js', 'styles/github-dark.min.css'),
      media: 'screen and (prefers-color-scheme: dark)',
    },
    {href: styleUrl('diff2html', 'bundles/css/diff2html.min.css')},
  ],
};

writeFileSync(out, `${JSON.stringify(map, null, 2)}\n`);
