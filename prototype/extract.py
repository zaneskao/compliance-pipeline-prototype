"""
Step 2: PDF -> structured JSON, validated by the Pydantic schema.

Mode A (needs an Anthropic API key):
    export ANTHROPIC_API_KEY="sk-ant-..."
    python extract.py --api
Mode B (no API key: paste the PDFs + extraction_prompt.txt into Claude or ChatGPT,
        save the JSON answer as data/chat_extraction.json):
    python extract.py --manual data/chat_extraction.json
Output: data/extractions.json (valid records) + data/extraction_errors.json (rejected ones)
"""
import json, os, sys
from pathlib import Path
import pdfplumber
from pydantic import ValidationError
from schema import ComplianceDeclaration

DOCS = Path("mock_docs")
OUT = Path("data")
MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-20250514")

def pdf_text(path):
    with pdfplumber.open(path) as pdf:
        return "\n".join(f"=== PAGE {i} ===\n{p.extract_text() or ''}" for i, p in enumerate(pdf.pages, 1))

def ask_claude(path):
    import anthropic
    client = anthropic.Anthropic()
    prompt = Path("extraction_prompt.txt").read_text(encoding="utf-8")
    tool = {"name": "record_declaration",
            "description": "Record the fields extracted from one supplier compliance declaration.",
            "input_schema": ComplianceDeclaration.model_json_schema()}
    msg = client.messages.create(
        model=MODEL, max_tokens=2000, tools=[tool],
        tool_choice={"type": "tool", "name": "record_declaration"},
        messages=[{"role": "user", "content":
            f"{prompt}\n\nFile name: {path.name}. doc_id is the D-number at the start of the file name.\n\n"
            + pdf_text(path)}])
    return next(b.input for b in msg.content if b.type == "tool_use")

def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("--api", "--manual"):
        sys.exit(__doc__)
    if sys.argv[1] == "--api":
        raw = []
        for p in sorted(DOCS.glob("*.pdf")):
            print("extracting", p.name)
            raw.append(ask_claude(p))
    else:
        raw = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    ok, bad = [], []
    for r in raw:
        try:
            ok.append(ComplianceDeclaration.model_validate(r).model_dump(mode="json"))
        except ValidationError as e:
            bad.append({"doc_id": r.get("doc_id"), "raw": r, "errors": json.loads(e.json())})
            print(f"REJECTED {r.get('doc_id')}: {e.error_count()} schema error(s)")
    OUT.mkdir(exist_ok=True)
    (OUT / "extractions.json").write_text(json.dumps(ok, indent=1, ensure_ascii=False))
    (OUT / "extraction_errors.json").write_text(json.dumps(bad, indent=1, ensure_ascii=False))
    print(f"{len(ok)} valid, {len(bad)} rejected -> data/extractions.json")

if __name__ == "__main__":
    main()
