"""Блог из проектов LaTeX.

Статья это папка articles/имя/ с распакованным проектом Overleaf. Имя папки станет адресом.
Добавить, обновить или удалить статью: изменить папку и открыть PR, после мержа сайт обновится сам.

Посмотреть у себя:
    pip install -r requirements.txt
    python app.py          собрать и открыть на http://127.0.0.1:8000/
    python app.py build    только собрать site/
Нужен LaTeX: MiKTeX или TeX Live в PATH, либо портативный MiKTeX в .miktex/.
"""
import datetime
import hashlib
import html
import json
import os
import shutil
import subprocess
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

import tex
from convert import ROOT, SITE_NAME, BadProject, convert, page, read_title

PORT = 8000
ARTICLES = ROOT / "articles"
SITE = ROOT / "site"
CODE = [ROOT / name for name in ("convert.py", "tex.py", "numbering.py", "article.html", "ieee.csl", "apa.csl",
                             "requirements.txt", ".github/workflows/site.yml")]  # в workflow список пакетов LaTeX


def published(folder):
    """День первого коммита статьи, для незакоммиченной сегодняшний."""
    log = subprocess.run(["git", "log", "--diff-filter=A", "--format=%as", "--", folder.name],
                         cwd=folder.parent, capture_output=True, text=True)
    return log.stdout.split()[-1] if log.stdout.split() else datetime.date.today().isoformat()


def fingerprint(folder, date):
    digest = hashlib.sha256(f"{date} {tex.available()}".encode())
    for path in [*CODE, *sorted(p for p in folder.rglob("*") if p.is_file())]:
        data = path.read_bytes()
        digest.update(f"\0{path.relative_to(ROOT if path in CODE else folder).as_posix()}\0{len(data)}\0".encode())
        digest.update(data)
    return digest.hexdigest()


def report(level, slug, text):
    # на GitHub такая строка становится пометкой на странице PR
    print(f"::{level} title={slug}::{text.replace('\n', ' ')}" if os.environ.get("GITHUB_ACTIONS")
          else f"  {level}: {slug}: {text}")


def build():
    """Собирает изменённые статьи, убирает удалённые, переписывает список. Возвращает имена несобранных."""
    ARTICLES.mkdir(exist_ok=True)
    SITE.mkdir(exist_ok=True)
    shutil.copytree(ROOT / "static", SITE / "_static", dirs_exist_ok=True)
    found = sorted(((published(p), p.name, p) for p in ARTICLES.iterdir() if p.is_dir() and p.name[0] not in "._"),
                   reverse=True)
    for old in SITE.iterdir():
        if old.is_dir() and old.name not in {"_static", *(slug for _, slug, _ in found)}:
            shutil.rmtree(old)
    items, failed, fresh, cached = [], [], [], []
    for date, slug, folder in found:
        out = SITE / slug
        stamp, inputs = out / "build.json", fingerprint(folder, date)
        done = json.loads(stamp.read_text(encoding="utf-8")) if stamp.exists() else {}
        changed = done.get("inputs") != inputs
        if changed:
            print(f"Собираю {slug}", flush=True)
            shutil.rmtree(out, ignore_errors=True)
            try:
                done = {"inputs": inputs, "warnings": convert(folder, out, date)}
            except Exception as e:  # одна статья не должна прятать ошибки остальных
                report("error", slug, str(e) if isinstance(e, BadProject) else f"{type(e).__name__}: {e}")
                shutil.rmtree(out, ignore_errors=True)
                failed.append(slug)
                continue
            stamp.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        (fresh if changed else cached).extend((slug, warning) for warning in done["warnings"])
        title = read_title((out / "index.html").read_text(encoding="utf-8"))
        items.append(f'<li><time datetime="{date}">{date}</time><a href="{quote(slug)}/">{title}</a></li>')
    # GitHub показывает только первые 10 пометок шага, поэтому новые статьи раньше старых
    for slug, warning in fresh + cached:
        report("warning", slug, warning)
    name = html.escape(SITE_NAME)
    body = f'<main>\n<h1>{name}</h1>\n<ul class="articles">\n' + "\n".join(items) + "\n</ul>\n</main>"
    (SITE / "index.html").write_text(page(name, body, "ru", ""), encoding="utf-8")
    return failed


if __name__ == "__main__":
    failed = build()
    if sys.argv[1:] == ["build"]:
        sys.exit(1 if failed else 0)
    print(f"http://127.0.0.1:{PORT}/")
    ThreadingHTTPServer(("127.0.0.1", PORT), partial(SimpleHTTPRequestHandler, directory=SITE)).serve_forever()
