"""
Step 1b: regulation text -> structured regulations table.

The same pattern as the supplier documents: raw text in, AI fills a fixed template,
the template is validated, and every value must trace back to its page and quote.

1. Cut the relevant articles out of the official PDFs (fixed rules in regulations/sources.json).
2. AI reads those excerpts into the RegulationRule template (schema.py).
3. Validate the shape, then check that every quote really appears on the cited page.
   A threshold that can't be traced is never loaded.

Mode A (needs an Anthropic API key):
    export ANTHROPIC_API_KEY="sk-ant-..."
    python extract_regulations.py --api
Mode B (no API key: paste data/regulation_sections.txt + regulation_prompt.txt into an AI chat,
        save the JSON answer, then):
    python extract_regulations.py --manual data/sample_regulation_extraction.json

Output: data/regulation_sections.txt (the excerpts the AI read)
        data/regulations.json         (rules that passed every check; load.py reads this)
A person still signs off the thresholds before they are used in production.
"""
import json, os, re, sys
from pathlib import Path
from pypdf import PdfReader          # pdfplumber can't read the fonts in the Batteries Regulation PDF
from pydantic import ValidationError
from schema import RegulationRule

REG = Path("regulations")
OUT = Path("data")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-20250514")


def squash(s):
    return re.sub(r"\s+", " ", s or "").strip().lower()


def read_pages(path):
    pages = [p.extract_text() or "" for p in PdfReader(path).pages]
    empty = [i for i, t in enumerate(pages, 1) if len(t.strip()) < 50]
    if empty:  # a parser that returns blank pages fails silently, so say it out loud
        print(f"WARNING {path.name}: no text on pages {empty}")
    return pages


def cut_sections(src, pages_by_doc):
    """Fixed rules, no AI: find each section by its heading and keep the page numbers."""
    out = []
    for s in src["sections"]:
        pages = pages_by_doc[s["doc"]]
        joined = "".join(f"\n=== PAGE {i} ===\n{t}" for i, t in enumerate(pages, 1))
        m = re.search(s["start"], joined)
        if not m:
            sys.exit(f"Section {s['id']}: heading not found. Check regulations/sources.json")
        end = re.compile(s["end"]).search(joined, m.end())
        body = joined[m.start(): end.start() if end else len(joined)]
        first = joined[:m.start()].count("=== PAGE ")
        body = body.replace("\n=== PAGE ", f"\n=== {s['id']} | PAGE ")
        out.append(f"=== {s['id']} | PAGE {first} ===\n{body.strip()}")
    text = "\n\n".join(out)
    return re.sub(r"\n=== [^\n]+ ===\s*(?=\n\n===|$)", "", text)  # drop page markers with nothing after them


def ask_claude(sections_text):
    import anthropic
    client = anthropic.Anthropic()
    tool = {"name": "record_rules", "description": "Record the regulation rules.",
            "input_schema": {"type": "object", "properties": {
                "rules": {"type": "array", "items": RegulationRule.model_json_schema()}}, "required": ["rules"]}}
    msg = client.messages.create(
        model=MODEL, max_tokens=4000, tools=[tool], tool_choice={"type": "tool", "name": "record_rules"},
        messages=[{"role": "user", "content": Path("regulation_prompt.txt").read_text() + "\n\n" + sections_text}])
    return next(b.input for b in msg.content if b.type == "tool_use")["rules"]


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("--api", "--manual"):
        sys.exit(__doc__)
    src = json.loads((REG / "sources.json").read_text())
    pages_by_doc = {k: read_pages(REG / d["file"]) for k, d in src["documents"].items()}
    sections = cut_sections(src, pages_by_doc)
    OUT.mkdir(exist_ok=True)
    (OUT / "regulation_sections.txt").write_text(sections, encoding="utf-8")
    print(f"cut {len(src['sections'])} sections -> data/regulation_sections.txt")

    raw = ask_claude(sections) if sys.argv[1] == "--api" else json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    doc_of = {"BATT": "BATT", "PPWR": "PPWR"}
    ok, problems = [], []
    for r in raw:
        try:
            rule = RegulationRule.model_validate(r)
        except ValidationError as e:
            problems.append(f"{r.get('reg_id')}: {e.error_count()} schema error(s)")
            continue
        pages = pages_by_doc[doc_of[rule.reg_id.split("-")[0]]]
        issues = []
        for name in ("threshold", "applies_from"):
            ev = getattr(rule, name)
            if name == "threshold" and ev.value is None and ev.quote is None:
                continue  # a rule without a numeric limit, e.g. removability
            if not ev.quote or not ev.page or not (1 <= ev.page <= len(pages)):
                issues.append(f"{name}: no quote or page")
            elif squash(ev.quote) not in squash(pages[ev.page - 1]):
                issues.append(f"{name}: quote not found on page {ev.page}")
            elif ev.confidence != "high":
                issues.append(f"{name}: confidence {ev.confidence}")
        if issues:
            problems.append(f"{rule.reg_id}: " + "; ".join(issues))
        else:
            ok.append(rule.model_dump(mode="json"))

    (OUT / "regulations.json").write_text(json.dumps(ok, indent=1, ensure_ascii=False))
    print(f"{len(ok)} rules passed every check -> data/regulations.json")
    for p in problems:
        print("NOT LOADED, needs a person:", p)


if __name__ == "__main__":
    main()
