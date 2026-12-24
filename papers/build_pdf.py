"""Typeset the two papers as preprint PDFs, from the Markdown beside this file.

    python3 papers/build_pdf.py

Needs only Python and Google Chrome 131 or newer. The Markdown stays the source. This reads the subset of it that the
papers use, and stops with an error on a formula or a figure it can't set.
"""

import html
import itertools
import re
import subprocess
import tempfile
from pathlib import Path

from build_figures import chrome

HERE = Path(__file__).resolve().parent
REPO = "https://github.com/SidScott1410/reckon-mcp"
PAPERS = {
    "01-the-oversight-tax-positioning": "The Oversight Tax",
    "02-reckon-methodology-and-results": "Reckon: Architecture, Protocols and Evaluation",
}

# How wide a picture is set: beside the text, or centred. The rest take the full width.
LAYOUT = {"plate1": "centred", "plate2": "centred", "plate3": "side", "plate4": "side", "plate5": "centred"}

SYMBOLS = {
    "tau": "τ", "ell": "ℓ", "eta": "η", "phi": "φ", "alpha": "α", "le": "≤", "ge": "≥", "in": "∈", "exists": "∃",
    "iff": "⟺", "leftarrow": "←", "rightsquigarrow": "⇝", "lfloor": "⌊", "rfloor": "⌋", "sum": "∑", "{": "{", "}": "}",
}
IDENTIFIERS = {"tau", "ell", "eta", "phi", "alpha"}
SPACES = {",": "0.17em", ";": "0.28em", "quad": "1em"}


def mathml(tex, block=False):
    """The LaTeX subset the papers use, as MathML, which Chrome sets by itself."""
    tokens = re.findall(r"\\[a-zA-Z]+|\\.|\d+(?:\.\d+)?|\S", tex)
    at = 0

    def raw_group():
        nonlocal at
        assert tokens[at] == "{", tex
        end = tokens.index("}", at)
        words, at = tokens[at + 1:end], end + 1
        return "".join(words)

    def atom():
        nonlocal at
        token = tokens[at]
        at += 1
        if token == "{":
            return "<mrow>" + row("}") + "</mrow>"
        if token == r"\frac":
            return f"<mfrac>{atom()}{atom()}</mfrac>"
        if token == r"\hat":
            return f'<mover accent="true">{atom()}<mo stretchy="false">^</mo></mover>'
        if token == r"\text":
            return f"<mtext>{html.escape(raw_group())}</mtext>"
        if token == r"\mathbf":
            return f'<mi mathvariant="normal" style="font-weight:bold">{raw_group()}</mi>'
        if token in (r"\left", r"\right"):
            at += 1
            return f'<mo stretchy="true">{tokens[at - 1]}</mo>'
        if token.startswith("\\"):
            name = token[1:]
            if name in SPACES:
                return f'<mspace width="{SPACES[name]}"/>'
            if name not in SYMBOLS:
                raise ValueError(f"unknown command {token} in {tex}")
            tag = "mi" if name in IDENTIFIERS else "mo"
            return f"<{tag}>{SYMBOLS[name]}</{tag}>"
        if token[0].isdigit():
            return f"<mn>{token}</mn>"
        if token.isalpha():
            return f"<mi>{token}</mi>"
        return f"<mo>{html.escape('−' if token == '-' else token)}</mo>"

    def row(stop=None):
        nonlocal at
        out = []
        while at < len(tokens) and tokens[at] != stop:
            base, scripts = atom(), {}
            while at < len(tokens) and tokens[at] in "_^'":
                mark = tokens[at]
                at += 1
                scripts["^" if mark == "'" else mark] = "<mo>′</mo>" if mark == "'" else atom()
            if len(scripts) == 2:
                base = f"<msubsup>{base}{scripts['_']}{scripts['^']}</msubsup>"
            elif scripts:
                (mark, inner), = scripts.items()
                under = block and base == "<mo>∑</mo>" and mark == "_"
                tag = "munder" if under else {"_": "msub", "^": "msup"}[mark]
                base = f"<{tag}>{base}{inner}</{tag}>"
            out.append(base)
        at += 1
        return "".join(out)

    return f'<math display="{"block" if block else "inline"}">{row()}</math>'


def target(link):
    if re.match(r"https?:|#", link):
        return link
    path, _, anchor = link.partition("#")
    full = (HERE / path).resolve()
    if not full.exists() and full.suffix != ".pdf":
        raise ValueError(f"broken link {link}")
    kind = "tree" if full.is_dir() else "blob"
    return f"{REPO}/{kind}/main/{full.relative_to(HERE.parent)}" + (f"#{anchor}" if anchor else "")


def inline(text):
    kept = []

    def keep(markup):
        kept.append(markup)
        return f"\0{len(kept) - 1}\0"

    text = re.sub(r"\$`(.+?)`\$", lambda m: keep(mathml(m[1])), text)
    text = re.sub(r"`([^`]+)`", lambda m: keep(f"<code>{html.escape(m[1])}</code>"), text)
    text = html.escape(text, quote=False)
    text = re.sub(r"\b([pP]) (=|&lt;) (?=\d)", "\\1\u00a0\\2\u00a0", text)
    text = re.sub(r"\b([Ss]ection|[Tt]ier) (?=\d)", "\\1\u00a0", text)
    text = re.sub(r"\[(MEASURED|SIM)\]", r'<span class="tag">[\1]</span>', text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", lambda m: f'<a href="{html.escape(target(m[2]))}">{m[1]}</a>', text)
    text = re.sub(r"\[(\d+(?:, \d+)*)\]", lambda m: "[" + ", ".join(
        f'<a href="#ref{n}">{n}</a>' for n in m[1].split(", ")) + "]", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*(.+?)\*", r"<em>\1</em>", text)
    while "\0" in text:
        text = re.sub(r"\0(\d+)\0", lambda m: kept[int(m[1])], text)
    parts = re.split(r"(<code>.*?</code>|<math.*?</math>|<[^>]*>)", text)
    quotes = itertools.cycle("\u201c\u201d")
    for n in range(0, len(parts), 2):
        parts[n] = re.sub('"', lambda m: next(quotes), parts[n]).replace("'", "\u2019")
    return "".join(parts)


def table(lines):
    rows = [[cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))] for line in lines]
    align = ["right" if rule.endswith(":") else "left" for rule in rows[1]]

    def cells(row, tag):
        made = [f'<{tag} class="{a}">{inline(c)}</{tag}>' for a, c in zip(align, row, strict=True)]
        return f"<tr>{''.join(made)}</tr>"

    data = "".join(cells(row, "td") for row in rows[2:])
    return f"<table><thead>{cells(rows[0], 'th')}</thead><tbody>{data}</tbody></table>"


def blocks(text):
    """Blank lines separate blocks, except inside a fence."""
    found, fence, current = [], False, []
    for line in text.split("\n"):
        if line.startswith("```"):
            fence = not fence
        if line.strip() or fence:
            current.append(line)
        elif current:
            found.append(current)
            current = []
    return found + ([current] if current else [])


def body(text):
    out, equations, figure, caption = [], 0, None, None
    references = False
    for lines in blocks(text):
        first, joined = lines[0], " ".join(lines)
        if first.startswith("#"):
            level = len(first) - len(first.lstrip("#"))
            title = first.lstrip("# ")
            references = title == "References"
            number = re.match(r"([\d.]+?)\.? (.*)", title)
            label = f'<span class="number">{number[1]}</span>{inline(number[2])}' if number else inline(title)
            out.append(f"<h{level}>{label}</h{level}>")
        elif first.startswith("```math"):
            equations += 1
            out.append(f'<div class="equation">{mathml(" ".join(lines[1:-1]), True)}<span>({equations})</span></div>')
        elif first.startswith("```"):
            out.append("<pre>" + html.escape("\n".join(lines[1:-1])) + "</pre>")
        elif first.startswith("!["):
            alt, source = re.fullmatch(r"!\[(.*)\]\((.*)\)", first).groups()
            layout = LAYOUT.get(Path(source).name.split("-")[0], "full")
            figure = f'<img alt="{html.escape(alt)}" src="{(HERE / source).as_uri()}">'
            if not (HERE / source).exists():
                raise ValueError(f"missing figure {source}")
        elif figure:
            assert first.startswith("**Figure"), first
            out.append(f"<figure class={layout}>{figure}<figcaption>{inline(joined)}</figcaption></figure>")
            figure = None
        elif first.startswith("**Table"):
            caption = inline(joined)
        elif first.startswith("|"):
            grid = table([line for line in lines if line.startswith("|")])
            short = " short" if grid.count("<tr>") < 10 else ""
            out.append(f'<div class="table{short}">{f"<p class=caption>{caption}</p>" if caption else ""}{grid}</div>')
            out += [f"<p>{inline(line)}</p>" for line in lines if not line.startswith("|")]
            caption = None
        elif first.startswith(">"):
            out.append(f"<blockquote>{inline(' '.join(line.lstrip('> ') for line in lines))}</blockquote>")
        elif re.match(r"- |\d+\. ", first):
            kind = "ul" if first.startswith("-") else "ol"
            items = re.split(r"\n(?=- |\d+\. )", "\n".join(lines))
            made = []
            for number, item in enumerate(items, 1):
                anchor = f' id="ref{number}"' if references else ""
                made.append(f"<li{anchor}>{inline(re.sub(r'^(- |[0-9]+[.] )', '', ' '.join(item.split())))}</li>")
            out.append(f'<{kind}{" class=references" if references else ""}>{"".join(made)}</{kind}>')
        else:
            out.append(f"<p>{inline(joined)}</p>")
    assert not figure and not caption, "a figure or table caption stands alone"
    return "\n".join(out)


STYLE = """
@page { size: 8.5in 11in; margin: 1in 0.98in 0.95in;
  @top-left { content: ""; border-bottom: 0.5pt solid #000; margin-bottom: 0.22in; }
  @top-center { content: "RUNNING"; font: 10pt "STIX Two Text"; white-space: nowrap; vertical-align: bottom;
    border-bottom: 0.5pt solid #000; padding-bottom: 3pt; margin-bottom: 0.22in; }
  @top-right { content: "A Preprint"; font: 10pt "STIX Two Text"; font-variant-caps: small-caps; vertical-align: bottom;
    border-bottom: 0.5pt solid #000; padding-bottom: 3pt; margin-bottom: 0.22in; }
  @bottom-center { content: counter(page); font: 10pt "STIX Two Text"; } }
@page :first { @top-left { content: none; border: 0 } @top-center { content: none; border: 0 }
  @top-right { content: none; border: 0 } }
* { box-sizing: border-box }
body { margin: 0; padding: 0 1.5pt; font: 10pt/1.24 "STIX Two Text", "Times New Roman", serif; color: #000;
  text-align: justify;  hyphens: auto; font-variant-numeric: lining-nums; }
p { margin: 0 0 6.5pt; orphans: 2; widows: 2 }
a { color: #1f2f7a; text-decoration: none }
.title { border-top: 2.2pt solid #000; border-bottom: 2.2pt solid #000; margin: 0.28in 0 9pt; padding: 15pt 0 17pt;
  text-align: center; hyphens: none; }
h1, .title p { text-wrap: balance }
h1 { font-size: 18pt; line-height: 1.16; font-weight: 400; font-variant-caps: small-caps; margin: 0; }
.title p { font-size: 12.5pt; line-height: 1.2; font-variant-caps: small-caps; margin: 4pt 0.4in 0; }
.byline { text-align: center; line-height: 1.42; margin-bottom: 15pt; hyphens: none }
.byline .kind { font-size: 10.5pt; font-variant-caps: small-caps; margin-bottom: 11pt }
.byline p { margin: 0 }
.byline .links { font: 8.5pt Menlo, monospace; margin: 3pt 0 7pt }
.abstract { margin: 0 0.52in 9pt }
.abstract h2 { text-align: center; font-size: 11.5pt; font-variant-caps: small-caps; margin: 0 0 5pt }
.abstract p { margin-bottom: 5pt }
h2, h3 { text-align: left; break-after: avoid; hyphens: none; font-weight: 700 }
h2, .table, .equation, pre { clear: both }
h2 { font-size: 12pt; margin: 15pt 0 6pt } h3 { font-size: 10pt; margin: 11pt 0 4pt }
.number { margin-right: 0.9em }
code { font: 0.83em Menlo, monospace; hyphens: none; overflow-wrap: anywhere }
pre { font: 6pt/1.45 Menlo, monospace; background: #f5f5f3; padding: 6pt 8pt; margin: 2pt 0 8pt; text-align: left;
  white-space: pre-wrap; overflow-wrap: anywhere; hyphens: none; break-inside: avoid }
.tag { font: 0.78em Helvetica, Arial, sans-serif; hyphens: none; white-space: nowrap }
blockquote { margin: 4pt 0.3in 8pt; font-style: italic; break-inside: avoid }
blockquote strong { font-style: normal }
ul, ol { margin: 0 0 7pt; padding-left: 0.24in } li { margin-bottom: 3pt }
figure { margin: 9pt 0 11pt; break-inside: avoid } figure img { width: 100%; display: block }
figcaption, .caption { font-size: 9pt; line-height: 1.25; text-align: left; hyphens: none }
.centred img { width: 74%; margin: 0 auto } .centred figcaption { width: 86%; margin: 5pt auto 0 }
.side { float: right; width: 47%; margin: 3pt 0 7pt 15pt }
figcaption { margin-top: 5pt } .caption { margin: 0 0 4pt; break-after: avoid }
.table { margin: 8pt 0 11pt } tr { break-inside: avoid } thead { display: table-header-group }
.short { break-inside: avoid }
table { width: 100%; border-collapse: collapse; font-size: 8.7pt; line-height: 1.24; hyphens: none;
  border-top: 1pt solid #000; border-bottom: 1pt solid #000 }
th { border-bottom: 0.6pt solid #000; vertical-align: bottom } td { vertical-align: top }
th, td { padding: 2.6pt 5pt; text-align: left } th:first-child, td:first-child { padding-left: 0 }
th:last-child, td:last-child { padding-right: 0 } .right { text-align: right; white-space: nowrap }
.equation { display: grid; grid-template-columns: 1fr auto; align-items: center; margin: 3pt 0 9pt;
  break-inside: avoid }
math { font-family: "STIX Two Math"; font-size: 1.04em } .equation math { font-size: 1.12em }
.references { font-size: 9pt; line-height: 1.24; text-align: left; hyphens: none; list-style: none; padding: 0;
  counter-reset: ref }
.references li { counter-increment: ref; padding-left: 0.32in; text-indent: -0.32in; break-inside: avoid }
.references li::before { content: "[" counter(ref) "]"; display: inline-block; width: 0.32in; text-indent: 0 }
"""


def page(name):
    text = (HERE / f"{name}.md").read_text()
    head, rest = text.split("\n## Abstract\n", 1)
    abstract, rest = rest.split("\n## ", 1)
    title = re.match(r"# (.*)", head)[1]
    main, _, sub = title.partition(": ")
    date, kind = re.search(r"· (\w+ \d{4}) · ([^·\n]+)", head).groups()
    notes = abstract.index("**Keywords:**")
    after = abstract[notes:].replace("**Keywords:**", "***Keywords***").replace("***Keywords***", "KEYWORDS")
    after = body(after).replace("KEYWORDS", "<strong><em>Keywords</em></strong>&ensp;")
    markup = body("## " + rest)
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>{html.escape(title)}</title>
<meta name="author" content="Sidney Scott"><style>{STYLE.replace("RUNNING", PAPERS[name])}</style>
<header><div class="title"><h1>{html.escape(main)}</h1><p>{html.escape(sub)}</p></div>
<div class="byline"><p class="kind">A Preprint · {html.escape(kind.strip())}</p><p><strong>Sidney Scott</strong></p>
<p>Reckon Research</p><p class="links"><a href="{REPO}">{REPO.removeprefix("https://")}</a></p><p>{date}</p></div></header>
<section class="abstract"><h2>Abstract</h2>{body(abstract[:notes])}</section>{after}
{markup}</html>"""


def build(name):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        source, out = Path(folder) / "paper.html", HERE / f"{name}.pdf"
        source.write_text(page(name))
        subprocess.run([chrome(), "--headless", f"--user-data-dir={folder}/profile", "--no-first-run",
                        "--no-pdf-header-footer", f"--print-to-pdf={out}", source.as_uri()],
                       check=True, capture_output=True, timeout=60)
    return out


if __name__ == "__main__":
    for paper in PAPERS:
        print(build(paper).relative_to(HERE.parent))
