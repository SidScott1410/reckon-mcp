# Papers

| | |
|---|---|
| [**The Oversight Tax**](01-the-oversight-tax-positioning.md) | Position paper. Why agents need a sense of what they spend and limits they can't talk their way past, with five predictions dated June 30, 2027. [PDF](01-the-oversight-tax-positioning.pdf) |
| [**The Meter and the Brake**](02-reckon-methodology-and-results.md) | Methods and results. The specification of both tiers, the registered protocols, every result, and how to reproduce them for $0.00. [PDF](02-reckon-methodology-and-results.pdf) |

The Markdown is the source. [`build_figures.py`](build_figures.py) draws the figures from the raw logs, and [`build_pdf.py`](build_pdf.py) typesets the PDFs. Both need Google Chrome. The figures also need this repository installed with its development extras, and a checkout of `reckon-proxy` beside it.

```bash
.venv/bin/python papers/build_figures.py
```

```bash
.venv/bin/python papers/build_pdf.py
```

The protocols and their code locks can be checked against [`protocols.sha256`](protocols.sha256):

```bash
shasum -a 256 -c papers/protocols.sha256
```
