// Оглавление файлов без DOM: build_page встраивает файл в page.html вместо заглушки, а тесты node импортируют его.
// Из файлов разбора и аннотации строит два списка для панели — порядок чтения и дерево; только пути и заголовки,
// а статусов, счётчиков и отметок в них нет: это отдельные задачи.
// biome-ignore lint/correctness/noUnusedVariables: глобальное имя, его вызывает page.js в том же <script>
const fileToc = (() => {
  // Путь файла в оглавлении: новый, а у удалённого — старый
  const pathOf = f => f.new || f.old;
  const renamed = f => Boolean(f.old && f.new && f.old !== f.new);
  const dirOf = path => path.slice(0, path.lastIndexOf('/') + 1);
  const baseOf = path => path.slice(path.lastIndexOf('/') + 1);

  // Порядок чтения: сначала группы аннотации с номером, как h2 страницы, потом категории механики по порядку страницы.
  // Файл, который стоит в группе, в механике не повторяется; пустая категория не показывается.
  // categories — ключи категорий в порядке страницы
  function reading(files, groups, categories) {
    const placed = new Set(groups.flatMap(g => g.files.map(x => x.file)));
    const sections = groups.map((g, k) => ({
      kind: 'group',
      key: `g${k}`,
      title: `${k + 1}. ${g.title}`,
      target: `g${k}`,
      files: g.files.map(x => x.file),
    }));
    for (const key of categories) {
      const ids = files.map((_f, i) => i).filter(i => !placed.has(i) && files[i].category === key);
      if (ids.length) sections.push({kind: 'category', key, target: `mech-${key}`, files: ids});
    }
    return sections;
  }

  // Подпись файла в дереве: переименованный стоит один раз, по новому пути. В том же каталоге — `old.ts → new.ts`,
  // из другого — полный старый путь и новое имя
  function treeLabel(f) {
    const name = baseOf(pathOf(f));
    if (!renamed(f)) return name;
    return dirOf(f.old) === dirOf(f.new) ? `${baseOf(f.old)} → ${name}` : `${f.old} → ${name}`;
  }

  // Без учёта регистра: «README» не уходит перед «a.ts»
  const byName = (a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()) || (a.name < b.name ? -1 : 1);

  // Дерево: сначала каталоги, потом файлы, по алфавиту; каталог с единственным потомком-каталогом склеен с ним
  function tree(files) {
    const root = {dirs: new Map(), files: []};
    files.forEach((f, i) => {
      const parts = pathOf(f).split('/');
      const name = parts.pop();
      let node = root;
      let path = '';
      for (const part of parts) {
        path += `${part}/`;
        if (!node.dirs.has(part)) node.dirs.set(part, {name: part, path, dirs: new Map(), files: []});
        node = node.dirs.get(part);
      }
      node.files.push({type: 'file', file: i, name, label: treeLabel(f)});
    });
    const convert = node => {
      const dirs = [...node.dirs.values()].map(d => {
        let cur = d;
        let name = d.name;
        while (cur.files.length === 0 && cur.dirs.size === 1) {
          cur = [...cur.dirs.values()][0];
          name += `/${cur.name}`;
        }
        return {type: 'dir', name, path: cur.path, children: convert(cur)};
      });
      return [...dirs.sort(byName), ...node.files.sort(byName)];
    };
    return convert(root);
  }

  // Только для тестов node: на странице module нет
  const api = {reading, tree};
  if (typeof module !== 'undefined') module.exports = api;
  return api;
})();
