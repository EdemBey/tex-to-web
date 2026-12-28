"""Папка с проектом LaTeX → папка с веб-страницей."""
import codecs
import html
import itertools
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

import pymupdf
import pypandoc

import tex
from numbering import WORDS, Numbers, link_references, mark_captions, number_captions, number_headings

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
    "bibliographystyle bibliography nocite setcitestyle bibpunct biboptions tikzset pgfplotsset usetikzlibrary hypersetup captionsetup graphicspath "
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


def declared_encoding(paths):
    """Кодировка из inputenc для файлов не в UTF-8, без неё cp1251."""
    for path in paths:
        if found := re.search(rb"(?m)^[^%\n]*\\usepackage\[([^\]]*)\]\{inputenc\}", path.read_bytes()):
            name = found[1].decode("ascii", "replace").strip()
            name = {"ansinew": "cp1252", "applemac": "mac-roman"}.get(name, name)
            try:
                if codecs.lookup(name).name != "utf-8":
                    return name
            except LookupError:
                pass
    return "cp1251"


def read_tex(path, encoding="cp1251"):
    data = path.read_bytes().replace(b"\r\n", b"\n")  # иначе при записи на Windows переносы удвоятся

    def decode(line):  # построчно: одна чужая строка в .bib не должна испортить остальные
        try:
            return line.decode("utf-8")
        except UnicodeDecodeError:
            return line.decode(encoding, errors="replace")
    text = "\n".join(map(decode, data.removeprefix(codecs.BOM_UTF8).split(b"\n")))
    # дальше все файлы в UTF-8, и LaTeX должен это знать
    return re.sub(r"(\\usepackage\[)[^\]]*(\]\{inputenc\})", r"\1utf8\2", text)


def find_main(sources):
    mains = [p for p, text in sources.items() if re.search(r"^\s*\\documentclass", text, re.M)]
    if not mains:
        raise BadProject("В папке нет .tex файла с \\documentclass")
    return min(mains, key=lambda p: (p.name != "main.tex", len(p.parts), p.name))


def author_year(everything, folder):
    """Просит ли документ ссылки вида (Knuth, 1984) и годится ли для них .bib: из .bbl автора и год надёжно не достать."""
    text = re.sub(r"(?<!\\)%.*", "", everything)
    options = ",".join(re.findall(r"\\usepackage\s*\[([^\]]*)\]\s*\{natbib\}", text)
                       + re.findall(r"\\(?:setcitestyle|biboptions)\s*\{((?:[^{}]|\{[^{}]*\})*)\}", text))
    modes = re.findall(r"\b(numbers|super|authoryear)\b", options)
    biblatex = re.search(r"\\usepackage\s*\[([^\]]*)\]\s*\{biblatex\}", text)
    style = dict(re.findall(r"\b(citestyle|style)\s*=\s*\{?([\w-]+)", biblatex[1] if biblatex else ""))
    if modes and modes[-1] != "authoryear":  # действует последняя настройка
        return False
    if not (modes or re.search(r"\\bibliographystyle\s*\{apa", text)
            or style.get("citestyle", style.get("style", "")).startswith(("apa", "authoryear"))):
        return False
    names = re.findall(r"\\(?:bibliography|addbibresource)\s*(?:\[[^\]]*\])?\s*\{([^}]*)\}", text)
    files = [name.strip().removesuffix(".bib") + ".bib" for group in names for name in group.split(",")]
    if not files or not all((folder / file).is_file() for file in files):
        return False
    # pandoc строже BibTeX: из-за одной кривой записи упала бы вся статья, а ключ в другом регистре он не найдёт
    parsed = subprocess.run([pypandoc.get_pandoc_path(), "--from=biblatex", "--to=csljson", *files],
                            cwd=folder, capture_output=True, encoding="utf-8")
    return not parsed.returncode and cited_keys(text) <= {entry["id"] for entry in json.loads(parsed.stdout)}


def cited_keys(text):
    return {key.strip() for m in CITE.finditer(re.sub(r"(?<!\\)%.*", "", text)) for key in m[4].split(",")
            if "#" not in key}  # #1 это аргумент макроса


def mark_author_year(text, natbib, heading):
    """Команды natbib, которые pandoc понимает не так, как LaTeX. Лишнее после меток уберёт clean_author_year."""
    text = text.replace("\\Cite", "\\cite").replace("\\citealt", "\\citealp")
    if natbib:
        text = re.sub(r"\\cite(\*?)\s*\{", r"\\citet\1{", text)
    text = re.sub(r"\\(citet|textcite|citeauthor)(\*?)\s*\{([^{}]*,[^{}]*)\}", lambda m: "; ".join(
        f"\\{m[1]}{m[2]}{{{key.strip()}}}" for key in m[3].split(",")), text)
    text = re.sub(r"(?=\\cite(?:year|alp)\*?\s*[\[{])", "\ue002", text)
    text = re.sub(r"(?=\\citeauthor\b)", "\ue003", text)
    # список литературы там же, где в PDF, а не после приложений
    return re.sub(r"(?m)^([^%\n]*)(\\bibliography\s*\{|\\printbibliography\b)", lambda m: (
        f"{m[1]}\n\n\\section*{{{heading}}}\n\n\\hypertarget{{refs}}{{}}\n\n{m[2]}"), text, count=1)


def clean_author_year(article):
    article = re.sub(r'\ue002(<span class="citation"[^>]*>)\((.*?)\)</span>', r"\1\2</span>", article)
    article = re.sub(r'\ue003(<span class="citation"[^>]*>[^<]*?) \(<a [^>]*>[^<]*</a>\)</span>', r"\1</span>", article)
    return re.sub("[\ue002\ue003]", "", article)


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
        items = re.sub(r"(?<!command\{)\\newblock\b", " ", items)  # pandoc съедает его вместе со следующей группой
        items = re.sub(r"(?<!command\{)\\BIBentry(?:ALT|STD)interwordspacing\b", "", items)  # IEEE: от них остаётся =plus 4minus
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
    depth = 1
    for m in re.compile(r"\\.|[{}]", re.S).finditer(text, start):  # \\} это перенос строки и скобка, а \} нет
        depth += {"{": 1, "}": -1}.get(m[0], 0)
        if not depth:
            return m.end()
    return len(text)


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


def draw_lost_tables(sources, main, numbers, page_html, warnings):
    """Таблицы с \\label, которые pandoc выбросил, рисует LaTeX. Возвращает, изменилось ли что-то."""
    lost = 0

    def wrap(m):
        nonlocal lost
        labels = re.findall(r"\\label\{([^}]*)\}", m[0])
        if not labels or any(f'id="{html.escape(label)}"' in page_html or label not in numbers.labels for label in labels):
            return m[0]
        lost += 1
        if "{web-drawing-" in m[0]:
            warnings.append(f"Таблица {labels[0]}: рисунки внутри неё не видны, сверьте с PDF")
        # одна ячейка вокруг картинки, чтобы pandoc сохранил подпись
        return re.sub(r"\\begin\{(tabular[*x]?)\}.*\\end\{\1\}", lambda t: (
            f"\\begin{{tabular}}{{c}}\\begin{{webdraw}}{t[0]}\\end{{webdraw}}\\end{{tabular}}"), m[0], flags=re.S)
    for path, text in sources.items():
        sources[path] = re.sub(r"\\begin\{table\}.*?\\end\{table\}", wrap, text, flags=re.S)
    if lost and (failed := tex.draw(sources, main)):
        warnings.append(f"Не нарисовано таблиц: {failed}")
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


def mark_pages(text):
    """\\includegraphics[page=2]{a.pdf} → {a.pdf.page2}: pandoc теряет номер страницы, а place_image его поймёт."""
    return re.sub(r"(\\includegraphics\*?\s*\[[^\]]*\bpage\s*=\s*(\d+)[^\]]*\]\s*\{)([^{}]*)\}", r"\1\3.page\2}", text)


def place_image(src, project, folders, out):
    """Копирует картинку в папку статьи и возвращает её имя. Ищет как LaTeX: рядом с main.tex, потом в \\graphicspath."""
    src, _, page_number = src.rpartition(".page") if re.search(r"\.page\d+$", src) else (src, "", "1")
    wanted = re.sub(r"\.e?ps$", "", src)
    exact = [(folder / f"{wanted}{ext}").resolve() for folder in folders for ext in IMAGE_EXTS]
    # \\import и подобное меняют текущую папку, тогда ищем по концу пути, ближние к корню первыми.
    # Регистр не важен: TeX Live тоже находит Plot.pdf по имени plot.pdf
    tail = "/".join(part for part in wanted.split("/") if part not in ("", ".", ".."))
    files = sorted((p for p in project.rglob("*") if p.is_file()), key=lambda p: (len(p.parts), p))
    similar = [p for ext in IMAGE_EXTS for p in files if f"/{p.relative_to(project).as_posix()}".lower().endswith(f"/{tail}{ext}".lower())]
    for path in [*exact, *similar]:
        if path.is_file() and path.is_relative_to(project):
            name = path.relative_to(project).as_posix()  # с папками, иначе img/a.png и img-a.png совпадут
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            if path.suffix.lower() == ".pdf":
                name += ".svg" if page_number == "1" else f"-{page_number}.svg"
                with pymupdf.open(path) as pdf:
                    if not 1 <= int(page_number) <= len(pdf):
                        return None
                    (out / name).write_text(pdf[int(page_number) - 1].get_svg_image(), encoding="utf-8")
                return name
            if path.suffix.lower() in WEB_IMAGES:
                shutil.copyfile(path, out / name)
                return name
    return None


def convert(source, out, date):
    """Собирает проект из папки source в out/index.html. Возвращает предупреждения."""
    warnings = []
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        # LaTeX мусорит рядом с исходниками, поэтому работаем в копии
        project = Path(tmp).resolve() / "project"
        shutil.copytree(source, project, ignore=shutil.ignore_patterns(".git"))

        files = [p for p in project.rglob("*") if p.is_file()]
        texts = [p for p in files if p.suffix in (".tex", ".tikz", ".pgf")]
        main = find_main({p: read_tex(p) for p in texts if p.suffix == ".tex"})
        encoding = declared_encoding([main, *texts])
        sources = {p: re.sub(r"\\today(?![a-zA-Z])", date, read_tex(p, encoding)) for p in texts}

        for path in files:
            if path.suffix in (".bib", ".bbl"):
                path.write_text(read_tex(path, encoding), encoding="utf-8")

        pdf = None
        if tex.available():
            for path, text in sources.items():
                if path == main:
                    text = tex.CITE_PROBE + text
                path.write_text(text, encoding="utf-8")
            pdf, errors = tex.compile_pdf(main)
            if pdf:
                # старые черновики рядом со статьёй сбили бы нумерацию. Без PDF журнал неполон, оставляем всё
                used = tex.used_files(main)
                sources = {path: text for path, text in sources.items() if path == main or path in used}
                shutil.copyfile(pdf, out / "paper.pdf")
                pdf.unlink()  # иначе найдётся как картинка с тем же именем
            else:
                warnings.append("LaTeX не собрал PDF, статья без ссылки на него")
            warnings += [f"LaTeX: {e}" for e in errors]
        else:
            warnings.append("LaTeX не найден: нет PDF, рисунков TikZ и EPS")
        everything = "\n".join([sources[main], *(text for path, text in sources.items() if path != main)])
        # без PDF в sources остались и черновики, язык берём только из файлов, которые main подключает
        settings = everything if pdf else "\n".join(text for path, text in sources.items() if path == main or re.search(
            rf"\\(?:input|include|subfile)\b[^}}]*\b{re.escape(path.stem)}(?:\.tex)?\s*\}}", sources[main]))
        babel = re.search(r"(?m)^[^%\n]*\\usepackage\[([^\]]*)\]\{babel\}", settings)
        # последний язык в опциях babel главный
        russian = (babel and babel[1].split(",")[-1].strip().endswith("russian")
                   or re.search(r"(?m)^[^%\n]*\\set(main|default)language(\[.*?\])?\{russian\}", settings))
        lang, references, proof = (("ru", "Список литературы", "Доказательство") if russian
                                   else ("en", "References", "Proof"))
        words = WORDS[lang]
        numbers = Numbers(main.with_suffix(".aux"))
        if failed := tex.draw(sources, main):
            warnings.append(f"Не нарисовано рисунков TikZ и алгоритмов: {failed}")
        tex.expand(sources, main)
        apa = author_year(everything, main.parent) and not (pdf and tex.numeric_citations(main))
        natbib = re.search(r"\\usepackage[^{}]*\{[^}]*\bnatbib\b", everything) or pdf and any(path.name == "natbib.sty" for path in used)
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
            count = itertools.count()
            for path, text in sources.items():
                text = mark_captions(mark_pages(plain_columns(text, everything)), count)
                if apa:
                    text = mark_author_year(text, natbib, references)
                    if path == main:  # ссылки изнутри таблиц и алгоритмов, которые стали картинками
                        text = text.replace("\\end{document}", f"\\nocite{{{','.join(sorted(cited_keys(everything)))}}}\n\\end{{document}}")
                path.write_text(text, encoding="utf-8")
            return subprocess.run(command, cwd=main.parent, capture_output=True, encoding="utf-8")
        done = pandoc()
        if not done.returncode and draw_lost_tables(sources, main, numbers, done.stdout, warnings):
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

    article = clean_author_year(article)
    # метка всей группы subequations стоит перед окружением, MathJax её не знает: превращаем в якорь
    article = re.sub(rf'(<span class="math display")>\\\[\\label\{{([^}}]*)\}}\s*(?=\\begin\{{{NUMBERED}\}})', r'\1 id="\2">\[', article)
    # окружение само включает выключную формулу, внутри \[ \] MathJax считает его ошибкой
    article = re.sub(rf"\\\[(\\begin\{{({NUMBERED})\}}.*?\\end\{{\2\}})\s*\\\]", r"\1", article, flags=re.S)
    # следы number_references: якорь переносим на пункт списка, скобки освобождаем от span
    article = re.sub(r'<li><div id="(ref-[^"]*)">\s*</div>', r'<li id="\1">', article)
    article = re.sub(r"<span>([\[\]])</span>", r"\1", article)
    article = article.replace("<em>Proof.</em>", f"<em>{proof}.</em>")

    # диаграмма вместо формулы забрала её номер или счётчик сдвинут вручную, дальше MathJax сбился бы
    shifted = bool(re.search(r"\\begin\{equation\}(\s*\\label\{[^}]*\})?\s*\\begin\{tikzcd"
                             r"|(?m:^[^%\n]*)\\(set|addto)counter\{equation\}",
                             everything.split("\\begin{document}", 1)[-1])) and bool(numbers.labels)
    article, tagged = link_references(article, numbers, words, warnings, shifted)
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
    title = re.search(r"<h1>(.*?)</h1>", article, re.S)[1]
    return re.sub(r'<a href="#fn\d+" class="footnote-ref".*?</a>', "", title, flags=re.S).strip()  # сноска \thanks
