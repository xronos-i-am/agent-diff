"""Замер масштаба: синтетический репозиторий и MR по цели из issue #61, цифры разбора, страницы, refresh и браузера.

Запуск: make bench. Цифры на CI-раннере шумные, поэтому bench в CI не гоняется и порогов не проверяет.
Размеры меняются флагами: --files, --changed-lines, --lock-lines, --tracked, --idle."""

import argparse
import contextlib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, ".apm", "skills", "agent-diff", "scripts")
TOOL = os.path.join(SCRIPTS, "agent-diff")
sys.dont_write_bytecode = True
sys.path.insert(0, SCRIPTS)

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "bench",
    "GIT_AUTHOR_EMAIL": "bench@localhost",
    "GIT_COMMITTER_NAME": "bench",
    "GIT_COMMITTER_EMAIL": "bench@localhost",
}
os.environ.update(GIT_ENV)


def git(repo, *args, stdin=None):
    r = subprocess.run(["git", "-C", repo, *args], input=stdin, capture_output=True, check=True)
    return r.stdout.decode().strip()


def code_lines(rng, path, n):
    """Правдоподобные строки кода: у каждой уникальный хвост, чтобы git не склеил их в перенос."""
    return [f"    value_{rng.randrange(10**9)} = compute('{path}', {i}, {rng.randrange(10**6)})\n" for i in range(n)]


def fast_import(repo, commit_ref, parent, files, message):
    """Коммит из словаря путь → текст одним fast-import: 50 тысяч файлов обычными git add строились бы минуты."""
    out = [f"commit {commit_ref}\ncommitter bench <bench@localhost> 1700000000 +0000\ndata {len(message)}\n{message}\n"]
    if parent:
        out.append(f"from {parent}\n")
    for path, text in files.items():
        data = text.encode()
        out.append(f"M 100644 inline {path}\ndata {len(data)}\n")
        out.append(None)
        out.append(data)
        out.append(b"\n")
    chunks = [c.encode() if isinstance(c, str) else c for c in out if c is not None]
    subprocess.run(["git", "-C", repo, "fast-import", "--quiet"], input=b"".join(chunks), check=True)


def build_repo(tmp, a):
    """Репозиторий на a.tracked файлов; ветка feature: a.files изменённых файлов на ~a.changed_lines строк
    и lock-файл на a.lock_lines строк, у которого меняется каждая десятая. Рабочее дерево — на feature."""
    rng = random.Random(61)
    repo = os.path.join(tmp, "repo")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    per_file = max(2, a.changed_lines // a.files)
    base, head = {}, {}
    for i in range(a.tracked):
        path = f"src/pkg{i // 100}/mod{i}.py"
        base[path] = "".join(code_lines(rng, path, 40 if i % 10 else 300))
    # Изменяемые файлы — первые a.files из тех, у кого по 300 строк
    changed = [p for i, p in enumerate(base) if i % 10 == 0][: a.files]
    kinds = ["modify"] * (len(changed) - len(changed) // 5 - len(changed) // 10) + ["space"] * (len(changed) // 10)
    kinds += ["add"] * (len(changed) - len(kinds))
    for path, kind in zip(changed, kinds):
        lines = base[path].splitlines(keepends=True)
        if kind == "modify":
            for j in rng.sample(range(len(lines)), min(per_file // 2, len(lines))):
                lines[j] = code_lines(rng, path, 1)[0]
            lines += code_lines(rng, path, per_file // 2)
            head[path] = "".join(lines)
        elif kind == "space":
            head[path] = "".join("  " + line for line in lines)
        else:
            del base[path]
            head[path] = "".join(code_lines(rng, path, per_file))
    lock = [
        f'    "pkg-{i}": {{"version": "1.{i}.0", "integrity": "sha512-{rng.randrange(10**15)}"}},\n'
        for i in range(a.lock_lines)
    ]
    base["package-lock.json"] = "".join(lock)
    head["package-lock.json"] = "".join(
        line.replace("1.", "2.") if i % 10 == 0 else line for i, line in enumerate(lock)
    )
    fast_import(repo, "refs/heads/main", None, base, "base")
    git(repo, "branch", "feature", "main")
    fast_import(repo, "refs/heads/feature", "refs/heads/main", head, "feature")
    git(repo, "checkout", "-q", "feature")
    return repo, changed


def timed(fn, *args):
    t = time.perf_counter()
    result = fn(*args)
    return time.perf_counter() - t, result


def prepare_steps(repo, review):
    """--prepare в этом процессе: общее время и вклад шагов. Вклад — суммарное время вызовов, а не доля."""
    import analysis
    import mechanics
    import prepare
    from gitcmd import repo_root
    from resolve import resolve

    spent = {}

    def wrap(module, name, label):
        fn = getattr(module, name)

        def inner(*args, **kw):
            t = time.perf_counter()
            try:
                return fn(*args, **kw)
            finally:
                spent[label] = spent.get(label, 0) + time.perf_counter() - t

        setattr(module, name, inner)

    wrap(analysis, "patch_for", "patch_for")
    wrap(analysis, "head_lines", "head_lines")
    wrap(mechanics, "whitespace_only", "whitespace_only")
    wrap(mechanics, "formatting_only", "difft")
    wrap(analysis, "moved_lines", "moved_lines")
    wrap(analysis, "entries", "entries")
    root = repo_root(repo)
    target = resolve(root, None, None, "main")
    t = time.perf_counter()
    result = analysis.Analysis(root, target, 50, 3)
    analyzed = time.perf_counter() - t
    t = time.perf_counter()
    data = result.data()
    data_time = time.perf_counter() - t
    live = {"root": root, "base": "main", "renames": 50, "min_lines": 3}
    t = time.perf_counter()
    prepare.prepare(root, review, data, live)
    write = time.perf_counter() - t
    return {"analysis": analyzed, "data": data_time, "write": write, **spent}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--files", type=int, default=200)
    p.add_argument("--changed-lines", type=int, default=20_000)
    p.add_argument("--lock-lines", type=int, default=100_000)
    p.add_argument("--tracked", type=int, default=50_000)
    p.add_argument("--idle", type=int, default=60, help="секунд простоя сервера для замера CPU")
    p.add_argument("--keep", action="store_true", help="не удалять каталог замера")
    a = p.parse_args()
    try:
        import playwright  # noqa: F401
    except ImportError:
        sys.exit(
            "bench: нет playwright — запускайте через make bench (uv run --group dev) или поставьте: uv sync --group dev"
        )

    tmp = tempfile.mkdtemp(prefix="agent-diff-bench-")
    review = os.path.join(tmp, "review")
    print(f"каталог: {tmp}")
    try:
        t, (repo, changed) = timed(build_repo, tmp, a)
        print(f"репозиторий: {a.tracked} файлов, MR {a.files} файлов, lock {a.lock_lines} строк (собран за {t:.1f} с)")

        # --prepare как человек: отдельный процесс
        cmd = [sys.executable, "-B", TOOL, "--base", "main", "--prepare", review]
        t, r = timed(lambda: subprocess.run(cmd, check=False, cwd=repo, capture_output=True, text=True))
        if r.returncode != 0:
            sys.exit(f"--prepare упал: {r.stderr or r.stdout}")
        print(f"--prepare: {t:.2f} с")
        shutil.rmtree(review)
        steps = prepare_steps(repo, review)
        for k, v in steps.items():
            print(f"  {k}: {v:.2f} с")

        import catalog
        import live
        import page

        t, _ = timed(page.page_data, review)
        print(f"page_data(): {t:.3f} с")
        t2, (html, _) = timed(page.build_page, review)
        print(f"build_page(): {t2:.3f} с")
        size = os.path.getsize(catalog.analysis_file(review))
        print(f"map.json: {size / 1e6:.1f} МБ, страница: {len(html.encode()) / 1e6:.1f} МБ")

        # refresh: правка рабочего дерева, потом тот же снимок
        with open(os.path.join(repo, changed[0]), "a") as f:
            f.write("    edited = 1\n")
        t, changed_now = timed(live.refresh, review)
        print(f"refresh() с правкой: {t:.3f} с (изменилось: {changed_now})")
        t, changed_now = timed(live.refresh, review)
        print(f"refresh() без правок: {t:.3f} с (изменилось: {changed_now})")

        browser_and_idle(review, a)
    finally:
        if a.keep:
            print(f"оставлено: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


def cpu_seconds(pid):
    with open(f"/proc/{pid}/stat") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def cpu_now(pid):
    """CPU процесса в секундах: /proc на Linux, ps на macOS."""
    if os.path.exists(f"/proc/{pid}/stat"):
        return cpu_seconds(pid)
    out = subprocess.run(
        ["ps", "-o", "cputime=", "-p", str(pid)], check=False, capture_output=True, text=True
    ).stdout.strip()
    parts = [float(x) for x in out.replace("-", ":").split(":")]
    return sum(v * m for v, m in zip(reversed(parts), (1, 60, 3600, 86400)))


def launch(pw):
    try:
        return pw.chromium.launch()
    except Exception as e:  # noqa: BLE001 — скачанного Chromium нет: пробуем установленный Chrome, иначе подсказка
        try:
            return pw.chromium.launch(channel="chrome")
        except Exception:  # noqa: BLE001
            sys.exit(
                f"bench: нет браузера для Playwright ({str(e).splitlines()[0]}) — поставьте: uv run --group dev playwright install chromium"
            )


def browser_and_idle(review, a):
    from playwright.sync_api import sync_playwright

    server = subprocess.Popen(
        [sys.executable, "-B", TOOL, "--serve", review, "--foreground", "--no-open"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        url = None
        for line in server.stdout:
            if line.startswith("страница: "):
                url = line.split(": ", 1)[1].strip()
                break
        if not url:
            sys.exit("сервер не вышел на страницу")
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            t = time.perf_counter()
            page.goto(url, wait_until="load")
            page.wait_for_selector("details.file[data-drawn]")
            print(f"страница до отрисовки: {time.perf_counter() - t:.2f} с")
            page.wait_for_timeout(1000)
            ms = page.evaluate(
                "() => { const t = performance.now(); rebuild(JSON.parse(JSON.stringify(D))); return performance.now() - t; }"
            )
            print(f"rebuild(): {ms / 1000:.3f} с")
            heap = page.evaluate("() => performance.memory.usedJSHeapSize")
            print(f"heap страницы: {heap / 1e6:.0f} МБ")
            # Страница открыта и держит long-poll: сервер снимает рабочее дерево, как в жизни
            c0, t0 = cpu_now(server.pid), time.time()
            time.sleep(a.idle)
            c1, t1 = cpu_now(server.pid), time.time()
            print(f"CPU сервера в простое: {100 * (c1 - c0) / (t1 - t0):.1f}% за {a.idle} с")
            browser.close()
    finally:
        server.terminate()
        with contextlib.suppress(Exception):
            server.wait(5)


if __name__ == "__main__":
    main()
