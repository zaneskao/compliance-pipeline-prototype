# Supplier compliance pipeline: a prototype

A working prototype that turns unstructured supplier compliance documents and EU regulation text into a sourcing decision page procurement can trust.

- **How it works (start here):** https://zaneskao.github.io/compliance-pipeline-prototype/
- **Dashboard:** https://zaneskao.github.io/compliance-pipeline-prototype/dashboard.html
- **Design notes:** [DESIGN.md](DESIGN.md)

All companies, products and documents are fictional.

## The problem

A wireless mouse needs a battery, and three suppliers quote $1.45, $1.52 and $1.60. Whether procurement can take the cheapest depends on EU battery rules, and the answers are buried in supplier declarations written as plain text. This prototype turns those documents into a page that shows, for every quote, whether it can be bought, why, and what to chase first.

## How it works

```
Supplier PDFs ──► AI reads into a fixed template ──► format check ──┐
Parts & quotes ─────────────────────────────────────────────────────┼──► one database ──► SQL views ──► dashboard
Regulation PDFs ─► AI reads into a rules table ──► quote check ─────┘         ▲
                                                     rule engine: limits, expiry, quote check, human review
```

**Principle:** AI only reads. Fixed rules and people make every decision, and every value traces back to its PDF page and source line.

## Repository

| Path | What it is |
|---|---|
| `index.html` | Walkthrough page (problem, pipeline, trust, limits) |
| `dashboard.html` | Static HTML version of the Streamlit dashboard, same data and rules |
| `DESIGN.md` | Data contract, decision rules, data model, testing, limits |
| [`prototype-summary.pdf`](prototype-summary.pdf) | One-page summary |
| `prototype/` | The working Python prototype |

## Run the prototype

Requires Python 3.10+.

```bash
cd prototype
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python extract.py --manual data/sample_chat_extraction.json
python extract_regulations.py --manual data/sample_regulation_extraction.json
python load.py 2026-12-24
streamlit run app.py
```

The `--manual` options use saved AI outputs, so no API key is needed. To extract with a live model instead, see the notes at the top of `extract.py` and `extract_regulations.py`. Running `load.py` with `2026-12-24` reproduces the published dashboard exactly.

## Built with

Python, Pydantic (data contract), SQLite (star schema and SQL views), Streamlit (dashboard). I wrote the code with AI assistance; the data model, rules and checks are my design.

Shu-Hsuan (Zane) Kao · December 2026
