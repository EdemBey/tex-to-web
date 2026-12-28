"""Запуск настоящего LaTeX: сборка PDF, рисунки TikZ и текст команд, которых не знает pandoc."""
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pymupdf

# портативный MiKTeX рядом с проектом, иначе тот LaTeX, что стоит в системе
MIKTEX = Path(__file__).parent / ".miktex/texmfs/install/miktex/bin/x64"
PATH = os.pathsep.join([str(MIKTEX), os.environ["PATH"]]) if MIKTEX.exists() else os.environ["PATH"]
TIMEOUT = 600  # секунд на один запуск: первая сборка докачивает пакеты

DRAWING = re.compile(r"\\begin\{(tikzpicture|tikzcd|circuitikz|forest|pgfpicture|algorithm|webdraw)\}.*?\\end\{\1\}", re.S)
DEFINITION = re.compile(
    r"\\(?:def|gdef|DeclareRobustCommand|(?:re|provide)?(?:new)?command)\*?\s*\{?\\([A-Za-z]+)\}?\s*\{")
# печатают текст, но на странице уже есть или меняют документ
STRUCTURAL = {"maketitle", "title", "author", "date", "thanks", "and", "And", "AND", "appendix", "newpage"}


MATH = re.compile(
    r"(?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$.*?(?<!\\)\$|\\\(.*?\\\)|(?<!\\)\\\[.*?\\\]"
    r"|\\begin\{((?:equation|align|alignat|flalign|gather|multline|eqnarray|math|displaymath)\*?)\}.*?\\end\{\1\}",
    re.S)


# natbib сам решает, номера у него или автор-год: из-за класса журнала, чужих пакетов, порядка настроек
CITE_PROBE = r"\AtEndDocument{\expandafter\ifx\csname ifNAT@numbers\endcsname\iftrue\typeout{WEB-NUMBERS.}\fi}"


def numeric_citations(main):
    return "WEB-NUMBERS." in main.with_suffix(".log").read_text(encoding="utf-8", errors="replace")


def available():
    return shutil.which("pdflatex", path=PATH) is not None


def run(command, cwd):
    # openout_any=p и так по умолчанию, произвольные команды из документа MiKTeX и TeX Live не выполняют
    program = shutil.which(command[0], path=PATH)
    if not program:
        return
    try:
        subprocess.run([program, *command[1:]], cwd=cwd, env={**os.environ, "PATH": PATH},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        pass  # PDF не появится, об этом скажет вызывающий


def engine(path, job=None):
    text = path.read_text(encoding="utf-8")
    modern = re.search(r"^[^%\n]*\\usepackage(\[[^\]]*\])?\{[^}]*(fontspec|polyglossia|unicode-math)", text, re.M)
    return ["xelatex" if modern else "pdflatex", "-interaction=nonstopmode", "-file-line-error", "-recorder",
            f"-jobname={job or path.stem}", path.name]


def compile_pdf(main):
    """Полная сборка main.tex. Возвращает (pdf или None, первые ошибки)."""
    pdf, aux = main.with_suffix(".pdf"), main.with_suffix(".aux")
    pdf.unlink(missing_ok=True)
    run(engine(main), main.parent)
    # без .bib файла bibtex затёр бы готовый .bbl из проекта
    if main.with_suffix(".bcf").exists():
        run(["biber", main.stem], main.parent)
    elif aux.exists():
        bib = re.search(r"\\bibdata\{([^}]*)\}", aux.read_text(encoding="utf-8", errors="replace"))
        if bib and any((main.parent / f"{name}.bib").exists() for name in bib[1].split(",")):
            run(["bibtex", main.stem], main.parent)
    run(engine(main), main.parent)
    run(engine(main), main.parent)
    log = main.with_suffix(".log")
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    errors = re.findall(r"^(?:\./)?([^\s:]+:\d+: .*|! .*)$", text, re.M)
    return (pdf if pdf.exists() else None), list(dict.fromkeys(errors))[:3]


def used_files(main):
    """Файлы, которые LaTeX прочитал при сборке main.tex, по его журналу .fls."""
    log = main.with_suffix(".fls").read_text(encoding="utf-8", errors="replace")
    return {(main.parent / name).resolve() for name in re.findall(r"(?m)^INPUT (.+)$", log)}


def commented(text, position):
    line = text[text.rfind("\n", 0, position) + 1:position]
    return re.search(r"(?<!\\)%", line)


def draw(sources, main):
    """Рисует TikZ и подобное настоящим LaTeX и заменяет в sources на картинки. Возвращает число неудач."""
    marked, envs = {}, set()
    # второй вызов продолжает счёт. Номера бывают с пропусками, поэтому берём наибольший, а не число файлов
    first = found = max((int(p.stem.rpartition("-")[2]) for p in main.parent.glob("web-drawing-*.svg")), default=0)

    def mark(m):
        nonlocal found
        if commented(m.string, m.start()):
            return m[0]
        found += 1
        envs.add(m[1])
        return f"\\typeout{{WEB-DRAWING {found}.}}{m[0]}"
    for path, text in sources.items():
        marked[path] = DRAWING.sub(mark, text)
    if found == first:
        return 0

    # собираем весь документ, чтобы работали его макросы и стили; preview оставляет от него только рисунки
    # WEB-PAGE отмечает страницы: чужие, например от tcolorbox, не должны сдвинуть нумерацию
    preview = "\\AddToHook{shipout/before}{\\typeout{WEB-PAGE.}}\\newenvironment{webdraw}{}{}\\providecommand{\\hyperlink}[2]{#2}\\usepackage[active,tightpage]{preview}" + "".join(f"\\PreviewEnvironment{{{e}}}" for e in sorted(envs))
    pdf = main.with_name("web-drawings.pdf")
    if available():
        for path, text in marked.items():
            if path == main:
                text = text.replace("\\begin{document}", preview + "\n\\begin{document}", 1)
            # рисунки первого вызова уже в SVG, LaTeX его не читает. Квадрат, а не пусто: \scalerel делит на размер
            text = re.sub(r"\\includegraphics\[[^\]]*\]\{web-drawing-\d+\}", r"\\phantom{\\rule{1cm}{1cm}}", text)
            # список литературы уже переписан для pandoc, LaTeX на нём обрывается, а рисунков там нет
            text = re.sub(r"\\begin\{enumerate\}(?:(?!\\(?:begin|end)\{enumerate\}).)*?\\hypertarget\{ref-.*?\\end\{enumerate\}",
                          "", text, flags=re.S)
            path.write_text(text, encoding="utf-8")
        if (aux := main.with_suffix(".aux")).exists():  # без него ссылки внутри рисунков и таблиц были бы (?)
            shutil.copyfile(aux, pdf.with_suffix(".aux"))
        pdf.unlink(missing_ok=True)  # иначе после сбоя прочитали бы рисунки первого вызова
        run(engine(main, "web-drawings"), main.parent)

    images, repeated, lost = {}, set(), found - first
    if pdf.exists():
        log = pdf.with_suffix(".log").read_text(encoding="utf-8", errors="replace")
        numbers, pending = [], None
        for number in re.findall(r"WEB-(?:DRAWING (\d+)|PAGE)\.", log):
            if number:
                pending = number
            else:
                numbers.append(pending)
                pending = None
        with pymupdf.open(pdf) as pages:
            for number, sheet in zip(numbers, pages):
                if not number:
                    continue
                name, svg = f"web-drawing-{number}", sheet.get_svg_image()
                file = main.parent / f"{name}.svg"
                if file.exists() and file.read_text(encoding="utf-8") != svg:
                    repeated.add(number)  # рисунок внутри макроса: вызовы разные, а место в исходнике одно
                file.write_text(svg, encoding="utf-8")
                # 1.2: текст статьи на сайте крупнее, чем в PDF
                images[number] = f"\\includegraphics[width={sheet.rect.width / 72 * 1.2:.2f}in]{{{name}}}"
    for number in repeated:
        images.pop(number)
    if pdf.exists():  # рисунки из неподключённых файлов не в счёт
        lost = len(set(re.findall(r"WEB-DRAWING (\d+)\.", log)) - set(images))
    for path, text in marked.items():
        text = re.sub(r"\\typeout\{WEB-DRAWING (\d+)\.\}" + DRAWING.pattern.replace(r"\1", r"\2"),
                      lambda m: images.get(m[1], ""), text, flags=re.S)
        # внутри формулы картинку не показать, диаграмма tikzcd становится отдельным абзацем
        sources[path] = re.sub(r"(?:\\\[|\$\$|\\begin\{equation\*?\})(?:\s*\\label\{[^}]*\})?\s*(\\includegraphics\[[^\]]*\]\{web-drawing-\d+\})\s*[.,]?\s*(?:\\label\{[^}]*\}\s*)?"
                               r"(?:\\\]|\$\$|\\end\{equation\*?\})",
                               r"\\begin{center}\1\\end{center}", text)
    return lost


def expand(sources, main):
    """Команды из шаблона журнала вроде \\ie pandoc теряет или портит: узнаём их текст у LaTeX и вписываем в sources."""
    defined = set()
    for path in main.parent.rglob("*"):
        if path.suffix in (".sty", ".cls"):
            defined |= set(DEFINITION.findall(path.read_text(encoding="utf-8", errors="replace")))
    everything = "\n".join(sources.values())
    # символы формул pandoc раскрывает сам, а из PDF мы получили бы буквы без начертания
    formulas = "\n".join(m[0] for m in MATH.finditer(everything))
    # с аргументами это уже не слово, а разметка: \section{...}
    names = sorted(name for name in defined - STRUCTURAL
                   if re.search(rf"\\{name}(?![A-Za-z@])", everything)
                   and not re.search(rf"\\{name}(?![A-Za-z@])", formulas)
                   and not re.search(rf"\\{name}\s*(\*|\[|\{{[^}}])", everything))
    if not names or not available():
        return
    preamble = sources[main].split("\\begin{document}", 1)[0]
    probes = "\n".join(f"\\par\\noindent QQ{i}:\\{name} X:QQ" for i, name in enumerate(names))
    probe = main.with_name("web-probe.tex")
    probe.write_text(f"{preamble}\\begin{{document}}\n{probes}\n\\end{{document}}\n", encoding="utf-8")
    run(engine(probe), main.parent)
    pdf = probe.with_suffix(".pdf")
    if not pdf.exists():
        return
    with pymupdf.open(pdf) as pages:
        text = unicodedata.normalize("NFKC", "\n".join(page.get_text() for page in pages))

    for i, name in enumerate(names):
        found = re.search(rf"QQ{i}:(.*?)( ?)X:QQ", text)
        # длинное или пустое это оформление, а не слово
        if not found or not found[1].strip() or len(found[1]) > 60:
            continue
        word, xspace = found[1], found[2]
        escaped = re.sub(r"([%&#_$])", r"\\\1", word)

        def substitute(m):
            gap = m[2] if m[1] or xspace else ""  # после голой команды TeX съедает пробел
            following = m.string[m.end():m.end() + 1]
            return (escaped[:-1] if word.endswith(".") and following == "." else escaped) + gap
        for path, source in sources.items():
            sources[path] = re.sub(rf"\\{name}(?![A-Za-z@])(\{{\}})?([ \t]*)", substitute, source)
