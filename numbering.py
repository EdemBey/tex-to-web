"""Номера разделов, рисунков, таблиц и формул такие же, как в PDF: берём их из .aux после сборки LaTeX."""
import html
import re

WORDS = {
    "ru": {"figure": "Рис.", "table": "Таблица", "ref": {"section": "раздел", "figure": "рис.", "table": "табл."}},
    "en": {"figure": "Figure", "table": "Table", "ref": {"section": "Section", "figure": "Figure", "table": "Table"}},
}
GROUP = r"\{((?:[^{}]|\{[^{}]*\})*)\}"


class Numbers:
    def __init__(self, aux_path):
        """Без .aux (LaTeX не найден) всё пусто, и остаётся нумерация pandoc."""
        def read(path):
            if not path.exists():
                return ""
            text = path.read_text(encoding="utf-8", errors="replace")
            return re.sub(r"\\@input\{([^}]*)\}", lambda m: read(aux_path.parent / m[1]), text)
        aux = read(aux_path)
        found = re.findall(r"\\newlabel\{([^}]*)\}\{" + GROUP, aux)
        self.labels = {key: number for key, number in found if re.fullmatch(r"[\w.]+", number)}
        # cleveref хранит и вид: \newlabel{k@cref}{{[table][1][]1}...}
        self.kinds = {key.removesuffix("@cref"): value[1:].split("]")[0]
                      for key, value in found if key.endswith("@cref")}
        lines = re.findall(r"\\contentsline \{(\w+)\}\{(?:\\numberline \{([^{}]*)\})?", aux)
        self.lists = {
            "figure": [n for kind, n in lines if kind == "figure" and n],
            "table": [n for kind, n in lines if kind == "table" and n],
            "section": [n for kind, n in lines if kind.endswith(("chapter", "section")) and n],
        }


def number_headings(body, numbers):
    # \paragraph LaTeX не нумерует
    body = re.sub(r'(<h[56]\b[^>]*>)<span class="header-section-number">[^<]*</span>\s*', r"\1", body)
    pattern = r'(<h\d\b[^>]*>)<span class="header-section-number">[^<]*</span>'
    real = numbers.lists["section"]
    if len(re.findall(pattern, body)) == len(real):
        rest = iter(real)
        body = re.sub(pattern, lambda m: f'{m[1]}<span class="header-section-number">{next(rest)}</span>', body)
    return body


def number_captions(body, numbers, words, warnings):
    # одну подпись pandoc ставит над каждой таблицей внутри table, оставляем первую
    captions = set()

    def once(m):
        repeated = m[0] in captions
        captions.add(m[0])
        return "" if repeated else m[0]
    body = re.sub(r"<caption>.*?</caption>\s*", once, body, flags=re.S)

    seen = {"figure": [], "table": []}
    stack, table_id = [], None

    def visit(m):
        nonlocal table_id
        tag = m[0]
        if tag.startswith("<figure"):
            stack.append(m[1])
        elif tag == "</figure>":
            stack.pop()
        elif tag.startswith("<div"):
            table_id = m[2]
        elif tag == "<figcaption>" and len(stack) == 1:  # глубже подрисунки, они без номера
            seen["figure"].append(stack[0])
            return f"{tag}\0figure{len(seen['figure']) - 1}\0"
        elif tag == "<caption>":
            seen["table"].append(table_id)
            table_id = None
            return f"{tag}\0table{len(seen['table']) - 1}\0"
        return tag
    body = re.sub(r'<figure\b(?:[^>]*?\bid="([^"]*)")?[^>]*>|</figure>|<div id="([^"]*)"[^>]*>(?=\s*<table>)'
                  r"|<figcaption>|<caption>", visit, body)
    for kind, ids in seen.items():
        real, last = numbers.lists[kind], "0"
        if len(real) > len(ids):
            what = "рисунков" if kind == "figure" else "таблиц"
            warnings.append(f"Подписей {what} в PDF {len(real)}, на странице {len(ids)}: часть потерялась, сверьте с PDF")
        for i, label in enumerate(ids):
            following = re.sub(r"\d+$", lambda m: str(int(m[0]) + 1), last)
            last = (real[i] if len(real) == len(ids)
                    else numbers.labels.get(html.unescape(label or ""), following))
            body = body.replace(f"\0{kind}{i}\0", f"{words[kind]} {last}. ")
    return body


def link_references(article, numbers, words, force_tags=False):
    # номера формул ставит MathJax. Если в PDF они вида (2.1), сам он так не умеет, передаём готовые
    math_labels = set(re.findall(r"\\label\{([^}]*)\}", article))
    tagged = force_tags or any("." in numbers.labels.get(html.unescape(label), "") for label in math_labels)
    if tagged:
        article = re.sub(r"\\label\{([^}]*)\}", lambda m: (
            f"\\tag{{{numbers.labels[html.unescape(m[1])]}}}" if html.unescape(m[1]) in numbers.labels else "") + m[0],
            article)
    anchors = {m[2]: m[1] for m in re.finditer(r'<(\w+)\b[^>]*\bid="([^"]*)"', article)}

    def reference(m):
        kind, label = m[1], m[2]
        if label in math_labels:
            return f"\\({'\\ref' if kind == 'ref' else '\\eqref'}{{{label}}}\\)"
        key = html.unescape(label)
        number = numbers.labels.get(key, m[3])
        text = f'<a href="#{label}">{number}</a>' if label in anchors else number
        if not kind.startswith("ref+label"):
            return text
        # \cref и \autoref печатают слово перед номером, pandoc оставляет только номер
        what = numbers.kinds.get(key) or {"figure": "figure", "div": "table"}.get(anchors.get(label), "section")
        if what.endswith("section") or what in ("chapter", "appendix"):
            what = "section"
        word = words["ref"].get(what)
        return f"{word} {text}" if word and (label in anchors or key in numbers.kinds) else text
    article = re.sub(r'<a href="[^"]*" data-reference-type="([^"]*)" data-reference="([^"]*)">([^<]*)</a>',
                     reference, article)
    return article, tagged
