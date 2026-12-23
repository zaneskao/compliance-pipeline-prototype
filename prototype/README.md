# Prototype: Python + Pydantic + LLM + SQLite + Streamlit

Fictional company "Nordlys Gear"; all suppliers, documents and values are invented.

| File | Stage | What it does |
|---|---|---|
| `mock_docs/` | input | Eight supplier declaration PDFs |
| `reference/` | input | Parts list, finished products with annual EU volumes and revenue (`products.csv`, fictional), price quotes with carbon footprints, and the hand-checked answer key |
| `regulations/` | input | Official EU regulation PDFs, which sections to read (`sources.json`) and one internal policy rule |
| `extraction_prompt.txt` | 1 · read | Instructions for the AI: fill the template, copy the source line, never guess |
| `schema.py` | 2 · check | Pydantic data contract; outputs that don't fit are rejected |
| `extract.py` | 1–2 | Supplier PDF → JSON, then validation (`--manual` with a saved AI answer, or `--api` with a live model) |
| `regulation_prompt.txt` | 1 · read | Instructions for the AI reading regulation text |
| `extract_regulations.py` | 1–2 | Regulation PDF → relevant articles → AI → validated regulations table; every limit must be found on its cited page |
| `load.py` | 3–4 · decide & store | Unit normalisation, rule engine, quote check, review queue, audit log, accuracy check, SQLite star schema, Excel export |
| `views.sql` | 5 · use | Document status, risk score, sourcing decision, product BOM readiness (`v_product_bom_risk`), lead-time early warnings (`v_early_warning`), review queue, overview |
| `app.py` | 5 · use | Streamlit dashboard with three tabs |
| `data/sample_chat_extraction.json` | test | Saved AI output for the supplier documents, with two deliberate errors |
| `data/sample_regulation_extraction.json` | test | Saved AI output for the regulation excerpts |

## Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python extract.py --manual data/sample_chat_extraction.json
python extract_regulations.py --manual data/sample_regulation_extraction.json
python load.py 2026-12-24
streamlit run app.py
```

`load.py` takes an "as of" date for the expiry checks. Using `2026-12-24` reproduces the published dashboard. Generated files (`data/compliance.db`, `data/extractions.json`, `data/regulations.json`, `data/regulation_sections.txt`, `data/powerbi_export.xlsx`) are not committed.

The regulation PDFs are the Official Journal versions of Regulation (EU) 2023/1542 (OJ L 191, 28.7.2023) and Regulation (EU) 2025/40 (OJ L, 22.1.2025), reproduced from EUR-Lex with acknowledgement of the source. Later amendments are not included.
