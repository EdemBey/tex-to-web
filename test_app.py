"""python -m unittest"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

import app
import tex
from convert import read_tex, split_floats

MAIN = r"""\documentclass{article}
\usepackage[utf8]{inputenc}
\usepackage[T2A]{fontenc}
\usepackage[english,russian]{babel}
\usepackage{amsmath,amsthm,amssymb,graphicx,tikz,array,template}
\usepackage{cleveref}
\graphicspath{{img/}}
\newtheorem{theorem}{Теорема}
\newcolumntype{x}[1]{>{\centering}p{#1pt}}
\newcommand{\R}{\mathbb{R}}
\title{Оценки в $L^2$}
\author{Иван Иванов}
\date{\today}
\begin{document}
\maketitle
\begin{abstract}Аннотация.\end{abstract}
\input{sections/intro}
BIB
\end{document}
"""
INTRO = r"""\section{Введение}\label{sec:intro}
Формула \eqref{eq:a}, рис.~\ref{fig:p}, раздел~\ref{sec:intro}, работа \cite{knuth}, \cref{sec:intro}.
\begin{equation}\label{eq:a} x \in \R \end{equation}
\begin{align*} a &= b \end{align*}
\begin{table*}\begin{tabular}{x{20}|c}\multicolumn{2}{c}{\(\left[\begin{array}{c}1\\2\end{array}\right]\)}\\ 1&2\end{tabular}\caption{Матрица}\label{tab:m}\end{table*}
\begin{proof} Очевидно. \end{proof}
\setcounter{figure}{6}\begin{figure}\includegraphics[width=0.5\textwidth]{Plot}\caption{График}\label{fig:p}\end{figure}
\includegraphics{figure.eps}
\includegraphics{missing}
См. \ie, и \ie.
\resizebox{2cm}{!}{\begin{tikzpicture}\draw (0,0)--(1,1);\end{tikzpicture}}
"""
MANUAL = r"\begin{thebibliography}{9}\bibitem{knuth} Knuth, The TeXbook.\end{thebibliography}"


def write_project(folder, bib=MANUAL, main=MAIN):
    pdf = pymupdf.open()
    pdf.new_page(width=200, height=100).draw_line((0, 0), (200, 100))
    files = {
        "main.tex": main.replace("BIB", bib),
        "sections/intro.tex": INTRO,
        "img/plot.pdf": pdf.tobytes(),
        # ломается в pandoc, как cvpr.sty, а LaTeX понимает
        "template.sty": "\\def\\onedot{\\futurelet\\next\\checkdot}\n"
                   "\\def\\checkdot{\\ifx\\next.\\else.\\null\\fi}\n\\def\\ie{\\emph{i.e}\\onedot}\n",
        "figure.eps": "%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 50 50\n0 0 moveto 50 50 lineto stroke\n%%EOF\n",
        "refs.bib": "@book{knuth, title={The TeXbook}, author={Knuth, Donald}, year=1984}",
    }
    for name, content in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())


class Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("ARTICLES", "SITE"):
            p = patch.object(app, name, self.root / name)
            p.start()
            self.addCleanup(p.stop)

    def add(self, slug, **changes):
        write_project(app.ARTICLES / slug, **changes)
        return app.build()

    def article(self, slug):
        return (app.SITE / slug / "index.html").read_text(encoding="utf-8")

    @unittest.skipUnless(tex.available(), "нужен LaTeX")
    def test_article(self):
        slug = "my-paper"
        with patch.object(app, "report") as report:
            self.assertEqual(self.add(slug), [])
        warnings = [call.args[2] for call in report.call_args_list]
        text = self.article(slug)
        for part in (
            '<html lang="ru">', "<h1>Оценки в", "Аннотация.", "Введение</h2>", "Доказательство",
            r"\(\eqref{eq:a}\)", r"x \in \mathbb{R}", '[<a href="#ref-knuth">1</a>]', 'src="web-drawing-1.svg"', 'src="figure-eps-converted-to.pdf.svg"',
            "См. i.e., и i.e.", '<div id="tab:m">', "<caption>Таблица 1. Матрица", 'href="paper.pdf"', 'id="ref-knuth"',
            'src="img-plot.pdf.svg"', '<a href="#fig:p">7</a>', '<figcaption>Рис. 7. График',
            'раздел <a href="#sec:intro"',
        ):
            self.assertIn(part, text)
        self.assertNotIn(r"\[\begin", text)
        self.assertTrue((app.SITE / slug / "img-plot.pdf.svg").exists())
        self.assertTrue((app.SITE / slug / "paper.pdf").exists())
        self.assertTrue(any("missing" in w for w in warnings), warnings)
        self.assertIn('href="my-paper/"', (app.SITE / "index.html").read_text(encoding="utf-8"))

    def test_bib_file(self):
        bib = r"\bibliographystyle{plain}\bibliography{refs}"
        slug = "p"
        self.add(slug, bib=bib)
        self.assertIn('[<a href="#ref-knuth">1</a>]', self.article(slug))
        self.assertRegex(self.article(slug), r'<li id="ref-knuth">\s*<p>Donald Knuth\.\s*(<span>)?<em>The TeXbook</em>')
        with patch.object(tex, "available", return_value=False):
            self.add("other", bib=bib)
        self.assertIn("[1]", self.article("other"))
        self.assertIn("Список литературы", self.article(slug))

    def test_author_year(self):
        def cited(slug, preamble, bib):
            main = MAIN.replace(r"\begin{document}", preamble + "\n\\begin{document}")
            self.add(slug, bib=bib, main=main)
            return re.sub(r"<[^>]+>", "", self.article(slug))
        with patch.object(tex, "available", return_value=False):
            for i, (preamble, bib) in enumerate((
                (r"\usepackage[authoryear,round]{natbib}", r"\citep{knuth} \citet{knuth} \bibliographystyle{plainnat}\bibliography{refs}"),
                (r"\usepackage{natbib}", r"\citep{knuth} \citet{knuth} \bibliographystyle{apalike}\bibliography{refs}"),
                (r"\usepackage[backend=biber,style=apa]{biblatex}\addbibresource{refs.bib}",
                 r"\parencite{knuth} \textcite{knuth} \printbibliography"),
            )):
                text = cited(f"apa{i}", preamble, bib)
                self.assertIn("(Knuth, 1984) Knuth (1984)", text)
                self.assertIn("Knuth, D. (1984). The TeXbook.", text)
                self.assertIn('href="#ref-knuth"', self.article(f"apa{i}"))
            for i, (preamble, bib) in enumerate((
                (r"\usepackage[numbers]{natbib}", r"\bibliographystyle{apalike}\bibliography{refs}"),
                ("%\\usepackage[authoryear]{natbib}", r"\bibliographystyle{plain}\bibliography{refs}"),
                (r"\usepackage[style=ieee]{biblatex}\addbibresource{refs.bib}", r"\printbibliography"),
                (r"\usepackage[authoryear]{natbib}", MANUAL),
            )):
                self.assertRegex(cited(f"numeric{i}", preamble, bib), r"работа\s\[1\]")

    def test_rebuilds_only_changes_and_dates_by_first_commit(self):
        def git(*command, day):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *command], cwd=self.root, check=True,
                           capture_output=True, env={**os.environ, "GIT_AUTHOR_DATE": f"{day}T12:00:00"})
        with patch.object(tex, "available", return_value=False):
            self.add("one")
            git("init", day="2020-01-02")
            git("add", "ARTICLES", day="2020-01-02")
            git("commit", "-m", "one", day="2020-01-02")
            self.add("one", main=MAIN.replace("Оценки", "Новые оценки"))
            git("commit", "-am", "edit", day="2021-01-02")
            self.assertEqual(self.add("broken", main="no documentclass"), ["broken"])
            self.assertIn("2020-01-02", self.article("one"))
            self.assertIn("Новые оценки", self.article("one"))
            self.assertNotIn("broken", (app.SITE / "index.html").read_text(encoding="utf-8"))

            with patch.object(app, "convert", side_effect=app.BadProject("не должна пересобираться")):
                self.assertEqual(app.build(), ["broken"])
            shutil.rmtree(app.ARTICLES / "broken")
            app.build()
        self.assertEqual({p.name for p in app.SITE.iterdir()}, {"_static", "index.html", "one"})

    @unittest.skipUnless(tex.available(), "нужен LaTeX")
    def test_equation_numbers_by_section(self):
        slug = "p"
        self.add(slug, main=MAIN.replace(r"\title", r"\numberwithin{equation}{section}\title"))
        self.assertIn(r"\tag{1.1}\label{eq:a}", self.article(slug))
        self.assertIn('tags: "none"', self.article(slug))

    def test_windows_line_ends(self):
        path = self.root / "a.tex"
        path.write_bytes(b"a\r\nb")
        self.assertEqual(read_tex(path), "a\nb")

    def test_split_floats(self):
        for block in (
            r"\begin{table}\begin{tabular}{l}a\end{tabular}\caption{A {x}}\label{a}"
            r"\begin{tabular}{l}b\end{tabular}\caption{B}\label{b}\end{table}",
            r"\begin{table}\caption{A {x}}\label{a}\begin{tabular}{l}a\end{tabular}"
            r"\caption{B}\label{b}\begin{tabular}{l}b\end{tabular}\end{table}",
        ):
            first, second = split_floats(block).split("\n\n")
            for part in (r"{l}a\end", r"\caption{A {x}}", r"\label{a}", r"\end{table}"):
                self.assertIn(part, first)
            for part in (r"\begin{table}", r"{l}b\end", r"\caption{B}", r"\label{b}"):
                self.assertIn(part, second)

    @unittest.skipUnless(tex.available(), "нужен LaTeX")
    def test_content_is_not_lost(self):
        folder = app.ARTICLES / "p"
        write_project(folder, main=r"""\documentclass{article}
\usepackage{amsmath,amssymb,bm,graphicx,natbib,mymacros,fancyvrb,makecell,tikz-cd}
\usepackage[most]{tcolorbox}
\newcommand{\pic}[1]{\begin{tikzpicture}\draw[#1] (0,0)--(1,1);\end{tikzpicture}}
\title{T}
\begin{document}
\maketitle
Math $x\in\R^n$ and $\bx$. \citeauthor{k} (\citeyear{k}), \citet{k}. \fbox{boxed}. \ce{lost}.
\includegraphics{fig1}
\begin{tcolorbox}[enhanced]framed\end{tcolorbox}
\begin{equation}\label{eq:d}\begin{tikzcd}A \arrow[r] & B\end{tikzcd}\end{equation}
\begin{equation}\label{eq:e} y \end{equation}
\pic{red} \pic{blue}
\begin{Verbatim}
% kept
\end{Verbatim}
\begin{tabular}{l}\makecell{Top\\Bottom}\end{tabular}
\begin{thebibliography}{1}\bibitem[Ho(2020)]{k} Ho.\end{thebibliography}
\end{document}
""")
        (folder / "mymacros.sty").write_text(r"\newcommand{\R}{\mathbb{R}}\newcommand{\bx}{\mathbf{x}}")
        for name, color in (("backup/fig1.png", 0), ("fig1.png", 255)):
            (folder / name).parent.mkdir(exist_ok=True)
            pixmap = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 1, 1))
            pixmap.clear_with(color)
            pixmap.save(folder / name)
        with patch.object(app, "report") as report:
            self.assertEqual(app.build(), [])
        warnings = " ".join(call.args[2] for call in report.call_args_list)
        text = self.article("p")
        for part in (r"x\in\mathbb{R}^n", r"\mathbf{x}", "Ho (2020), Ho [", "boxed", 'src="fig1.png"', "% kept",
                     "Top Bottom", 'src="web-drawing-2.svg"', r"\tag{2}\label{eq:e}"):
            self.assertIn(part, text)
        self.assertNotIn(r"\includegraphics", text)
        self.assertNotIn("framed", (app.SITE / "p/web-drawing-2.svg").read_text(encoding="utf-8"))
        self.assertIn(r"\ce", warnings)
        self.assertIn("Не нарисовано рисунков TikZ и алгоритмов: 1", warnings)

    def test_acm_bibliography(self):
        folder = app.ARTICLES / "acm"
        folder.mkdir(parents=True)
        (folder / "main.tex").write_text(r"""\documentclass{article}\title{T}\begin{document}\maketitle
\markboth{Journal}%
{Header}\begin{CCSXML}<ccs2012>
\end{CCSXML}See \cite{k}. \bibliography{refs}\end{document}""")
        (folder / "main.bbl").write_text(r"""\begin{thebibliography}{1}
\bibitem[Bi and Tang(2020)]%
        {k}
\bibfield{author}{\bibinfo{person}{Xiang Bi}.} \bibinfo{year}{2020}\natexlab{}.
\newblock \showarticletitle{Motives}.
\showISSN{1354-8565}
\urldef\tempurl%
\url{https://doi.org/10.1}
\showDOI{\tempurl}
\end{thebibliography}""")
        with patch.object(tex, "available", return_value=False):
            self.assertEqual(app.build(), [])
        text = self.article("acm")
        for part in ('[<a href="#ref-k">1</a>]', "Xiang Bi", "2020", "Motives", 'href="https://doi.org/10.1"'):
            self.assertIn(part, text)
        for part in ("ccs2012", "1354", "tempurl", "Header"):
            self.assertNotIn(part, text)


if __name__ == "__main__":
    unittest.main()
