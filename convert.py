"""Папка с проектом LaTeX → папка с веб-страницей."""
import html
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

import pymupdf
import pypandoc

import tex
from numbering import WORDS, Numbers, link_references, number_captions, number_headings

SITE_NAME = "Blog"

ROOT = Path(__file__).parent
# EPS превращает в PDF сам LaTeX во время сборки
IMAGE_EXTS = ["", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", "-eps-converted-to.pdf"]
WEB_IMAGES = {".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
NUMBERED = r"(?:equation|align|alignat|flalign|gather|multline|eqnarray)\*?"
CITE = re.compile(r"\\([Cc]ite(?:p|t|alp|alt|author|year|yearpar)?|[Pp]arencite|[Tt]extcite|[Aa]utocite|footcite)\*?"
                  r"\s*(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?\s*\{([^}]*)\}")


# оформление: если pandoc его пропустил, текст статьи не пострадал
LAYOUT = set(
    "vspace hspace setlength addtolength setcounter addtocounter color pagestyle thispagestyle fontsize selectfont "
    "bibliographystyle bibliography nocite tikzset pgfplotsset usetikzlibrary hypersetup captionsetup graphicspath "
    "specialrule cmidrule cline definecolor newcolumntype hyphenation geometry linespread vskip hskip rule phantom "
    "markboth markright enlargethispage algrenewcommand algnewcommand theoremstyle sisetup lstset begin end "
    "addcontentsline titleformat titlespacing renewcommand newcommand providecommand numberwithin urlstyle "
    "AtBeginDocument DeclareMathOperator PassOptionsToPackage definecolorset NewDocumentCommand "
    "RequirePackage WarningFilter setcopyright copyrightyear acmYear acmDOI acmISBN acmBooktitle acmConference "
    "acmPrice acmJournal acmVolume acmNumber acmArticle acmMonth ccsdesc authorrunning titlerunning tabcolsep "
    "arrayrulecolor sethlcolor newlist def relax pagenumbering setlist lstdefinestyle providecolor newtheoremstyle crefname Crefname".split())


class BadProject(Exception):
    """Проект, из которого нельзя собрать статью. Текст видит пользователь."""


def page(title, body, lang, root, physics=False, tags="ams"):
    math = ""
    if "\\(" in body or "\\[" in body or "\\begin{" in body:
        extra = ', "physics"' if physics else ""
        macros = r'macros: {bm: ["\\\\boldsymbol{#1}", 1], mathbbm: ["\\\\mathbb{#1}", 1]}'
        load = '"[tex]/mathtools"' + (', "[tex]/physics"' if physics else "")
        math = (
            f'<script>MathJax = {{loader: {{load: [{load}]}}, '
            f'tex: {{tags: "{tags}", packages: {{"[+]": ["mathtools"{extra}]}}, {macros}}}}}</script>\n'
            f'<script defer src="{root}_static/mathjax/tex-chtml.js"></script>\n'
        )
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="{root}_static/style.css">
{math}</head>
<body>
{body}
</body>
</html>
"""


def read_tex(path):
    data = path.read_bytes().replace(b"\r\n", b"\n")  # иначе при записи на Windows переносы удвоятся
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251", errors="replace")
    # дальше все файлы в UTF-8, и LaTeX должен это знать
    return re.sub(r"(\\usepackage\[)[^\]]*(\]\{inputenc\})", r"\1utf8\2", text)


def find_main(sources):
    mains = [p for p, text in sources.items() if re.search(r"^\s*\\documentclass", text, re.M)]
    if not mains:
        raise BadProject("В папке нет .tex файла с \\documentclass")
    return min(mains, key=lambda p: (p.name != "main.tex", len(p.parts), p.name))


def author_year(everything, folder):
    """Просит ли документ ссылки вида (Knuth, 1984) и есть ли для них .bib: из .bbl автора и год надёжно не достать."""
    text = re.sub(r"(?<!\\)%.*", "", everything)
    natbib = re.search(r"\\usepackage\s*\[([^\]]*)\]\s*\{natbib\}", text)
    options = (natbib[1] if natbib else "") + "".join(re.findall(r"\\setcitestyle\s*\{([^}]*)\}", text))
    if re.search(r"\b(numbers|super)\b", options):
        return False
    if not ("authoryear" in options or re.search(
            r"\\bibliographystyle\s*\{apa|\\usepackage\s*\[[^\]]*\b(?:cite)?style\s*=\s*\{?(?:apa|authoryear)[^\]]*\]\s*\{biblatex\}", text)):
        return False
    names = re.findall(r"\\(?:bibliography|addbibresource)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", text)
    files = [name.strip().removesuffix(".bib") + ".bib" for group in names for name in group.split(",")]
    return bool(files) and all((folder / file).is_file() for file in files)


def number_references(sources, main, heading):
    """Список литературы из .bbl или thebibliography: якоря и номера [1], как в PDF. False, если его нет."""
    bbl = main.with_suffix(".bbl")
    bbl = bbl.read_text(encoding="utf-8", errors="replace") if bbl.exists() else ""
    # у biblatex и REVTeX в .bbl внутренний формат, не текст
    if "\\bibitem" in bbl and "\\BibitemOpen" not in bbl:
        listing = re.search(r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}", bbl, re.S)[0]
        listing = re.sub(r"(?<!\\)%.*\n\s*", "", listing)
        # ACM: ссылка спрятана в \\tempurl, а ISSN и подобное в самом PDF не печатается
        listing = re.sub(r"\\urldef\s*\\tempurl\s*(\\url\{[^}]*\})\s*\\show\w+\s*\{\\tempurl\}", r"\1", listing)
        listing = re.sub(r"\\show(?:ISBN\w*|ISSN|LCCN|CODEN)\s*\{[^{}]*\}", "", listing)
        listing = ("\\providecommand{\\natexlab}[1]{#1}\\providecommand{\\bibinfo}[2]{#2}\\providecommand{\\bibfield}[2]{#2}"
                   "\\providecommand{\\showarticletitle}[1]{#1}\n") + listing
        for path, text in sources.items():
            sources[path] = re.sub(r"(?m)^([^%\n]*)\\bibliography\s*\{[^}]*\}", lambda m: m[1] + listing, text)

    keys, names, years = [], {}, {}

    def environment(match):
        def item(m):
            key = m[2].strip()
            keys.append(key)
            if author := re.match(r"\{?([^(\[\]]+)\((\w*)", m[1] or ""):  # подпись natbib: Ho et al.(2020)
                names[key], years[key] = author[1], author[2]
            return f"\\item \\hypertarget{{ref-{key}}}{{}}"
        items = re.sub(r"\\bibitem\s*(?:\[(.*?)\])?\s*\{([^}]*)\}", item, match[1], flags=re.S)
        items = re.sub(r"\\newblock\b", " ", items)  # pandoc съедает его вместе со следующей группой
        return f"\\section*{{{heading}}}\n\\begin{{enumerate}}{items}\\end{{enumerate}}"
    for path, text in sources.items():
        sources[path] = re.sub(r"\\begin\{thebibliography\}\s*\{[^}]*\}(.*?)\\end\{thebibliography\}",
                               environment, text, flags=re.S)

    def cite(m):
        cited = [key.strip() for key in m[4].split(",")]
        if m[1].lower() in ("citeauthor", "citeyear", "citeyearpar") and all(key in names for key in cited):
            text = ", ".join((names if m[1].lower() == "citeauthor" else years)[key] for key in cited)
            return f"({text})" if m[1] == "citeyearpar" else text
        links = ", ".join(f"\\hyperlink{{ref-{key}}}{{{keys.index(key) + 1}}}" if key in keys else "?" for key in cited)
        before, after = (m[2], m[3]) if m[3] is not None else (None, m[2])
        text = (f"{before} " if before else "") + links + (f", {after}" if after else "")
        author = f"{names[cited[0]]} " if m[1].lower() in ("citet", "citealt", "textcite") and cited[0] in names else ""
        return f"{author}{{[}}{text}{{]}}"
    if keys:
        for path, text in sources.items():
            sources[path] = CITE.sub(cite, text)
    return bool(keys)


def closing_brace(text, start):
    """Позиция сразу после скобки, закрывающей группу, содержимое которой начинается в start."""
    depth, end = 1, start
    while depth and end < len(text):
        if text[end] in "{}" and text[end - 1] != "\\":
            depth += 1 if text[end] == "{" else -1
        end += 1
    return end


def drop_comments(text, everything):
    """Строки-комментарии: в них бывают \\end{table} и другие ловушки. В листингах % это код, их не трогаем."""
    own = re.findall(r"\\(?:lstnewenvironment|DefineVerbatimEnvironment|newminted|newtcblisting)\s*(?:\[[^\]]*\])?\{(\w+)\}",
                     everything)
    listing = "|".join([r"\w*(?i:verbatim|listing|minted|code)\w*", *own])
    blocks = re.split(rf"(\\begin\{{((?:{listing})\*?)\}}.*?\\end\{{\2\}})", text, flags=re.S)
    # split с двумя группами: текст, листинг, имя окружения, текст, ...
    return "".join(re.sub(r"(?m)^[ \t]*%.*\n", "", block) if i % 3 == 0 else block
                   for i, block in enumerate(blocks) if i % 3 != 2)


def plain_columns(text, everything):
    """Свои типы колонок (\\newcolumntype) pandoc не понимает и выбрасывает всю таблицу, ставим вместо них c."""
    text = re.sub(r"(?m)^\s*\\newcolumntype\b.*$", "", text)
    types = re.findall(r"\\newcolumntype\{(\w)\}(\[1\])?", everything)
    for m in reversed(list(re.finditer(r"\\begin\{(?:tabular|array|longtable)\}(?:\[\w\])?\{", text))):
        end = closing_brace(text, m.end())
        spec = text[m.end():end - 1]
        for name, argument in types:
            if argument:
                spec = re.sub(name + r"\{[^{}]*\}", "c", spec)
            else:  # букву внутри {...} не трогаем
                spec = re.sub(r"\{[^{}]*\}|" + name, lambda found: found[0] if found[0][0] == "{" else "c", spec)
        text = text[:m.end()] + spec + text[end - 1:]
    return text


def split_floats(text):
    """Несколько \\caption в одном table или figure: pandoc оставляет только последнюю, поэтому делим на части."""
    def split(m):
        name, inner = m[1], re.sub(r"(?m)(?<!\\)%.*", "%", m[2])
        starts = [c.start() for c in re.finditer(r"\\caption(of\s*\{\w+\}|\*)?\s*[\[{]", inner)]
        if len(starts) < 2 or re.search(r"\\begin\{sub(figure|table)\}|\\subfloat", inner):
            return m[0]
        inner = re.sub(r"\\begin\{minipage\}\s*(\[[^\]]*\])*\s*\{[^{}]*\}|\\end\{minipage\}|\\hfill\b",
                       lambda box: " " * len(box[0]), inner)  # длина та же, позиции не сдвигаются
        body = re.search(r"\\begin\{tabular|\\includegraphics", inner)
        if body and starts[0] < body.start():
            cuts = starts[1:]
        else:
            cuts = []
            for start in starts[:-1]:
                opening = re.compile(r"\\caption(?:of\s*\{\w+\}|\*)?\s*(?:\[[^\]]*\])?\s*\{").match(inner, start)
                end = closing_brace(inner, opening.end())
                label = re.match(r"[\s%]*\\label\{[^}]*\}", inner[end:])
                cuts.append(end + (label.end() if label else 0))
        parts = [inner[a:b] for a, b in zip([0, *cuts], [*cuts, len(inner)])]
        done = []
        for part in parts:
            kind = re.search(r"\\captionof\s*\{(\w+)\}", part)  # таблица внутри figure и наоборот
            env = kind[1] if kind else name
            part = re.sub(r"\\captionof\s*\{\w+\}", r"\\caption", part)
            done.append(f"\\begin{{{env}}}{part}\n\\end{{{env}}}")
        return "\n\n".join(done)
    return re.sub(r"\\begin\{(table|figure)\}(.*?)\\end\{\1\}", split, text, flags=re.S)


def draw_lost_tables(sources, main, numbers, page_html):
    """Таблицы с \\label, которые pandoc выбросил, рисует LaTeX. Возвращает, изменилось ли что-то."""
    lost = 0

    def wrap(m):
        nonlocal lost
        labels = re.findall(r"\\label\{([^}]*)\}", m[0])
        if not labels or any(f'id="{html.escape(label)}"' in page_html or label not in numbers.labels for label in labels):
            return m[0]
        lost += 1
        # одна ячейка вокруг картинки, чтобы pandoc сохранил подпись
        return re.sub(r"\\begin\{(tabular[*x]?)\}.*\\end\{\1\}", lambda t: (
            f"\\begin{{tabular}}{{c}}\\begin{{webdraw}}{t[0]}\\end{{webdraw}}\\end{{tabular}}"), m[0], flags=re.S)
    for path, text in sources.items():
        sources[path] = re.sub(r"\\begin\{table\}.*?\\end\{table\}", wrap, text, flags=re.S)
    if lost:
        tex.draw(sources, main)
    return lost > 0


def unwrap_boxes(text):
    """\\resizebox{..}{..}{X} → X: pandoc выбрасывает такие блоки вместе с содержимым, а размер на сайте свой."""
    text = text.replace("\\labelcref", "\\ref")
    # колонтитулы и рубрикатор ACM это не текст статьи
    group = r"(?:%.*\n|\s)*\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}"
    text = re.sub(rf"\\markboth{group}{group}|\\begin\{{CCSXML\}}[\s\S]*?\\end\{{CCSXML\}}", "", text)
    while m := re.search(r"\\makecell\s*(?:\[[^\]]*\])?\s*\{", text):  # перенос строки внутри ячейки
        end = closing_brace(text, m.end())
        text = text[:m.start()] + re.sub(r"\\\\(\[[^\]]*\])?", " ", text[m.end():end - 1]) + text[end:]
    text = re.sub(r"\\rule\s*(\[[^\]]*\])?\s*\{[^{}]*\}\s*\{[^{}]*\}", "", text)  # в подписи pandoc на ней падает
    option = r"(?:\s*\[[^\]]*\])*"
    boxes = (rf"\\(?:resizebox\*?\s*\{{[^{{}}]*\}}\s*\{{[^{{}}]*\}}|(?:scalebox|colorbox|raisebox|rotatebox{option})\s*\{{[^{{}}]*\}}{option}"
             rf"|(?:fbox|framebox|makebox|rlap|llap)(?![A-Za-z]){option})\s*\{{")
    while m := re.search(boxes, text):
        end = closing_brace(text, m.end())
        text = text[:m.start()] + text[m.end():end - 1] + text[end:]
    return text


def place_image(src, project, folders, out):
    """Копирует картинку в папку статьи и возвращает её имя. Ищет как LaTeX: рядом с main.tex, потом в \\graphicspath."""
    wanted = re.sub(r"\.e?ps$", "", src)
    exact = [(folder / f"{wanted}{ext}").resolve() for folder in folders for ext in IMAGE_EXTS]
    # \\import и подобное меняют текущую папку, тогда ищем по концу пути, ближние к корню первыми.
    # Регистр не важен: TeX Live тоже находит Plot.pdf по имени plot.pdf
    tail = "/".join(part for part in wanted.split("/") if part not in ("", ".", ".."))
    files = sorted((p for p in project.rglob("*") if p.is_file()), key=lambda p: (len(p.parts), p))
    similar = [p for ext in IMAGE_EXTS for p in files if f"/{p.relative_to(project).as_posix()}".lower().endswith(f"/{tail}{ext}".lower())]
    for path in [*exact, *similar]:
        if path.is_file() and path.is_relative_to(project):
            flat = path.relative_to(project).as_posix().replace("/", "-")
            if path.suffix.lower() == ".pdf":
                with pymupdf.open(path) as pdf:
                    (out / f"{flat}.svg").write_text(pdf[0].get_svg_image(), encoding="utf-8")
                return f"{flat}.svg"
            if path.suffix.lower() in WEB_IMAGES:
                shutil.copyfile(path, out / flat)
                return flat
    return None


def convert(source, out, date):
    """Собирает проект из папки source в out/index.html. Возвращает предупреждения."""
    warnings = []
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # LaTeX мусорит рядом с исходниками, поэтому работаем в копии
        project = Path(tmp).resolve() / "project"
        shutil.copytree(source, project, ignore=shutil.ignore_patterns(".git"))

        sources = {p: re.sub(r"\\today(?![a-zA-Z])", date, read_tex(p)) for p in project.rglob("*.tex") if p.is_file()}
        main = find_main(sources)
        everything = "\n".join(sources.values())
        babel = re.search(r"\\usepackage\[([^\]]*)\]\{babel\}", sources[main])
        # последний язык в опциях babel главный
        russian = (babel and babel[1].split(",")[-1].strip().endswith("russian")
                   or re.search(r"\\set(main|default)language(\[.*?\])?\{russian\}", sources[main]))
        lang, references, proof = (("ru", "Список литературы", "Доказательство") if russian
                                   else ("en", "References", "Proof"))
        words = WORDS[lang]

        pdf = None
        if tex.available():
            for path, text in sources.items():
                path.write_text(text, encoding="utf-8")
            pdf, errors = tex.compile_pdf(main)
            if pdf:
                shutil.copyfile(pdf, out / "paper.pdf")
                pdf.unlink()  # иначе найдётся как картинка с тем же именем
            else:
                warnings.append("LaTeX не собрал PDF, статья без ссылки на него")
            warnings += [f"LaTeX: {e}" for e in errors]
        else:
            warnings.append("LaTeX не найден: нет PDF, рисунков TikZ и EPS")
        numbers = Numbers(main.with_suffix(".aux"))
        if failed := tex.draw(sources, main):
            warnings.append(f"Не нарисовано рисунков TikZ и алгоритмов: {failed}")
        tex.expand(sources, main)
        apa = author_year(everything, main.parent)
        numbered = not apa and number_references(sources, main, references)

        command = [
            pypandoc.get_pandoc_path(), main.name, "--from=latex", "--to=html", "--mathjax", "--wrap=none", "--verbose",
            "--number-sections", "--syntax-highlighting=none", f"--template={ROOT / 'article.html'}",
            "-V", f"added={date}", "-M", f"lang={lang}", *(["-V", "pdf=1"] if pdf else []),
        ]
        if not numbered:
            command += ["--citeproc", f"--csl={ROOT / ('apa.csl' if apa else 'ieee.csl')}", "-M", "link-citations=true",
                        "-M", f"reference-section-title={references}"]

        for path, text in sources.items():
            text = drop_comments(text, everything)
            text = re.sub(r"\\(begin|end)\{(table|figure)\*\}", r"\\\1{\2}", text)  # table* pandoc не знает
            sources[path] = split_floats(unwrap_boxes(text))

        def pandoc():
            for path, text in sources.items():
                path.write_text(plain_columns(text, everything), encoding="utf-8")
            return subprocess.run(command, cwd=main.parent, capture_output=True, encoding="utf-8")
        done = pandoc()
        if not done.returncode and draw_lost_tables(sources, main, numbers, done.stdout):
            done = pandoc()
        if done.returncode:
            raise BadProject(f"pandoc не разобрал {main.name}: {done.stderr[done.stderr.rfind('Error'):].strip()[:500]}")
        warnings += [line.removeprefix("[WARNING] ") for line in done.stderr.splitlines()
                     if line.startswith("[WARNING]")]

        # о пропусках pandoc сообщает вполголоса, а это может быть текст статьи
        skipped = re.findall(r"Skipped '\\([A-Za-z]+)\*?[^'{]*\{[^}]", "\n".join(
            line for line in done.stderr.splitlines() if not re.search(r"\.(sty|cls|clo|def) line", line)))
        if lost := sorted(set(skipped) - LAYOUT):
            warnings.append("Команды пропущены вместе с содержимым: " + ", ".join(f"\\{name}" for name in lost))

        folders = [main.parent, *(main.parent / folder for paths in re.findall(
            r"\\graphicspath\s*\{((?:\s*\{[^{}]*\})+)", everything) for folder in re.findall(r"\{([^{}]*)\}", paths))]

        def image(m):
            src = unquote(html.unescape(m[2]))
            # \iftoggle{hq}{a.pdf}{b.jpg} pandoc не вычисляет, берём первый файл, который есть в проекте
            options = re.findall(r"\{([^{}]*)\}", src) if src.startswith("\\") else [src]
            name = next(filter(None, (place_image(option, project, folders, out) for option in options)), None)
            if not name:
                warnings.append(f"Картинка не найдена или формат не поддержан: {src}")
            return f'<img{m[1]}src="{quote(name)}"{m[3]}>' if name else ""

        head, body = done.stdout.split("<!--body-->", 1)
        # h1 на странице один, это заголовок статьи
        body = re.sub(r"<(/?)h([1-5])\b", lambda m: f"<{m[1]}h{int(m[2]) + 1}", body)
        body = number_captions(number_headings(body, numbers), numbers, words, warnings)
        article = re.sub(r'<(?:img|embed)\b([^>]*?)\bsrc="([^"]*)"([^>]*)>', image, head + body)

    # окружение само включает выключную формулу, внутри \[ \] MathJax считает его ошибкой
    article = re.sub(rf"\\\[(\\begin\{{({NUMBERED})\}}.*?\\end\{{\2\}})\s*\\\]", r"\1", article, flags=re.S)
    # следы number_references: якорь переносим на пункт списка, скобки освобождаем от span
    article = re.sub(r'<li><div id="(ref-[^"]*)">\s*</div>', r'<li id="\1">', article)
    article = re.sub(r"<span>([\[\]])</span>", r"\1", article)
    article = article.replace("<em>Proof.</em>", f"<em>{proof}.</em>")

    # диаграмма вместо формулы забрала её номер, дальше MathJax сбился бы
    drawn = bool(re.search(r"\\begin\{equation\}(\s*\\label\{[^}]*\})?\s*\\begin\{tikzcd", everything))
    article, tagged = link_references(article, numbers, words, drawn)
    if left := sorted(set(re.findall(r"\\(includegraphics|SI|si|qty|num|unit)\b", article))):
        warnings.append("Эти команды внутри формул не отобразятся: " + ", ".join(f"\\{name}" for name in left))

    title = read_title(article)
    if not title:
        raise BadProject("У статьи нет \\title")
    body = f'<nav><a href="../">← {html.escape(SITE_NAME)}</a></nav>\n<main>\n{article}\n</main>'
    physics = bool(re.search(r"\\usepackage(\[.*?\])?\{[^}]*\bphysics\b", everything))
    (out / "index.html").write_text(
        page(re.sub(r"<[^>]+>", "", title), body, lang, "../", physics, "none" if tagged else "ams"), encoding="utf-8")
    return warnings


def read_title(article):
    return re.search(r"<h1>(.*?)</h1>", article, re.S)[1].strip()
