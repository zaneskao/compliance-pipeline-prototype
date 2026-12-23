"""
Run extract.py and extract_regulations.py first.

Step 3: deterministic rule engine + load into SQLite (star schema, audit log, review queue).
Step 4: SQL views (views.sql) + accuracy check + Excel export for Power BI.

    python load.py              # as of today
    python load.py 2026-12-24   # as of a fixed date (reproduces the published dashboard)
"""
import json, sqlite3, sys, re
from datetime import date, datetime, timedelta
from pathlib import Path
import pandas as pd
import pdfplumber

DATA, DOCS, REF = Path("data"), Path("mock_docs"), Path("reference")
DB = DATA / "compliance.db"
NOW = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
AS_OF = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today()

# Regulation dimension: every threshold the rules use, in one table people can read.
# Built by extract_regulations.py from the official regulation PDFs, plus one internal policy row.
REG_FILE = DATA / "regulations.json"
if not REG_FILE.exists():
    sys.exit("data/regulations.json not found: run extract_regulations.py first")
_rules = json.loads(REG_FILE.read_text(encoding="utf-8"))
_policy = json.loads(Path("regulations/internal_policy.json").read_text(encoding="utf-8"))
REGULATIONS = [(r["reg_id"], f'{r["regulation"]}, {r["article"]}', r["requirement"],
                r["threshold"]["value"], r["threshold"]["unit"], r["applies_from"]["value"]) for r in _rules] + \
              [(r["reg_id"], r["regulation"], r["requirement"], r["threshold"], r["unit"], r["applies_from"]) for r in _policy]
_missing = {"BATT-PB", "BATT-CD", "BATT-HG", "BATT-REM", "PPWR-HM", "DOC-VALID"} - {r[0] for r in REGULATIONS}
if _missing:
    sys.exit(f"Rules missing from the regulations table: {sorted(_missing)}. A threshold that can't be traced is never used.")
LIMIT = {r[0]: r[3] for r in REGULATIONS}
REM_FROM = next(r[5] for r in REGULATIONS if r[0] == "BATT-REM")
METAL_REG = {"lead": "BATT-PB", "cadmium": "BATT-CD", "mercury": "BATT-HG"}
TO_PCT = {"%": 1.0, "ppm": 0.0001, "mg/kg": 0.0001}
NEEDS_END_USER = {"mouse", "keyboard"}
WARN_DAYS = 90


def squash(s):
    return re.sub(r"\s+", " ", s or "").strip().lower()


def parse_dates_in_text(text):
    """Extract calendar dates mentioned in a quoted line across common EU/US/ISO formats."""
    found = set()
    s = text or ""
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", s):
        try:
            found.add(date(int(m[1]), int(m[2]), int(m[3])))
        except ValueError:
            pass
    for m in re.finditer(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", s):
        try:
            found.add(date(int(m[3]), int(m[2]), int(m[1])))
        except ValueError:
            pass
    for fmt, pat in [
        ("%d %b %Y", r"\b\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\b"),
        ("%d %B %Y", r"\b\d{1,2}\s+[A-Za-z]{4,9}\s+\d{4}\b"),
        ("%b %d, %Y", r"\b[A-Za-z]{3}\s+\d{1,2},\s*\d{4}\b"),
        ("%B %d, %Y", r"\b[A-Za-z]{4,9}\s+\d{1,2},\s*\d{4}\b"),
    ]:
        for m in re.finditer(pat, s):
            try:
                found.add(datetime.strptime(re.sub(r"\s+", " ", m[0]), fmt).date())
            except ValueError:
                pass
    return found


def value_matches_quote(field, val, quote):
    """Deterministic check: does the parsed value actually appear in its own extracted quote?"""
    if val is None or not quote:
        return True
    if field in ("issue_date", "expiry_date"):
        dates = parse_dates_in_text(quote)
        return not dates or date.fromisoformat(str(val)) in dates
    if field in ("lead", "cadmium", "mercury", "packaging_heavy_metals"):
        nums = [float(n.replace(",", ".")) for n in re.findall(r"\d+(?:[.,]\d+)?", quote)]
        return not nums or any(abs(float(val) - n) < 1e-9 for n in nums)
    return True


def page_texts(doc_id):
    pdf = next(DOCS.glob(f"{doc_id}_*.pdf"), None)
    if not pdf:
        return {}
    with pdfplumber.open(pdf) as p:
        return {i: squash(pg.extract_text()) for i, pg in enumerate(p.pages, 1)}


def main():
    recs = json.loads((DATA / "extractions.json").read_text(encoding="utf-8"))
    parts = pd.read_csv(REF / "parts.csv")
    products = pd.read_csv(REF / "products.csv")
    quotes = pd.read_csv(REF / "sourcing_quotes.csv")
    cat = dict(zip(parts.part_number, parts.product_category))
    DB.unlink(missing_ok=True)
    db = sqlite3.connect(DB)
    db.executescript("""
    CREATE TABLE dim_suppliers(supplier_id INTEGER PRIMARY KEY, supplier_name TEXT UNIQUE);
    CREATE TABLE dim_finished_products(product_name TEXT PRIMARY KEY, annual_eu_units INTEGER, annual_eu_revenue_usd REAL);
    CREATE TABLE dim_products(part_number TEXT PRIMARY KEY, description TEXT, used_in TEXT REFERENCES dim_finished_products, product_category TEXT);
    CREATE TABLE dim_regulations(reg_id TEXT PRIMARY KEY, regulation TEXT, requirement TEXT, threshold REAL, unit TEXT, applies_from TEXT);
    CREATE TABLE documents(doc_id TEXT PRIMARY KEY, document_type TEXT, supplier_id INTEGER REFERENCES dim_suppliers,
        part_number TEXT REFERENCES dim_products, issue_date TEXT, expiry_date TEXT, status TEXT, processed_at TEXT);
    CREATE TABLE fact_compliance_records(record_id INTEGER PRIMARY KEY, doc_id TEXT REFERENCES documents,
        supplier_id INTEGER, part_number TEXT, reg_id TEXT REFERENCES dim_regulations, field TEXT,
        value_raw TEXT, unit TEXT, value_norm REAL, page INTEGER, source_quote TEXT, confidence TEXT,
        quote_found_in_pdf INTEGER, result TEXT, severity TEXT, message TEXT);
    CREATE TABLE review_queue(review_id INTEGER PRIMARY KEY, doc_id TEXT, field TEXT, review_type TEXT, reason TEXT,
        page INTEGER, source_quote TEXT, status TEXT DEFAULT 'PENDING', reviewer TEXT, decided_at TEXT,
        corrected_value TEXT, note TEXT);
    CREATE TABLE sourcing_quotes(part_number TEXT, supplier_name TEXT, unit_price_usd REAL, lead_time_days INTEGER,
        carbon_footprint_kg_co2e REAL);
    CREATE TABLE assumptions(name TEXT PRIMARY KEY, value REAL, meaning TEXT);
    CREATE TABLE run_metadata(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE audit_logs(log_id INTEGER PRIMARY KEY, logged_at TEXT, actor TEXT, doc_id TEXT, action TEXT, detail TEXT);
    """)
    products.to_sql("dim_finished_products", db, if_exists="append", index=False)
    parts.to_sql("dim_products", db, if_exists="append", index=False)
    quotes.to_sql("sourcing_quotes", db, if_exists="append", index=False)
    db.executemany("INSERT INTO dim_regulations VALUES(?,?,?,?,?,?)", REGULATIONS)
    db.executemany("INSERT INTO run_metadata VALUES(?,?)", [("as_of_date", AS_OF.isoformat()), ("loaded_at", NOW)])
    db.executemany("INSERT INTO assumptions VALUES(?,?,?)", [
        ("premium_expired", 0.05, "Extra cost/time to chase an expired declaration (assumption)"),
        ("premium_pending_review", 0.03, "Extra cost while a document waits for review (assumption)"),
        ("premium_expiring", 0.01, "Renewal admin for a declaration expiring within 90 days (assumption)"),
        ("transit_buffer_days", 14.0, "Shipping and assembly buffer added to supplier lead time for early-warning checks")])
    log = lambda actor, doc, action, detail="": db.execute(
        "INSERT INTO audit_logs(logged_at, actor, doc_id, action, detail) VALUES(?,?,?,?,?)", (NOW, actor, doc, action, detail))

    for r in recs:
        did, F = r["doc_id"], r["fields"]
        pkg = r["document_type"] == "packaging_declaration"
        name = F["supplier_name"]["value"]
        db.execute("INSERT OR IGNORE INTO dim_suppliers(supplier_name) VALUES(?)", (name,))
        sid = db.execute("SELECT supplier_id FROM dim_suppliers WHERE supplier_name=?", (name,)).fetchone()[0]
        part = F["part_number"]["value"]
        texts = page_texts(did)
        log("pipeline", did, "loaded", f"{r['document_type']}, {len(texts)} PDF pages")
        results = []

        def rec(field, reg, result, severity, message, norm=None, review_type="extraction_check"):
            f = F[field]
            q = f.get("quote")
            found = None if not q else int(squash(q) in texts.get(f.get("page"), ""))
            db.execute("""INSERT INTO fact_compliance_records(doc_id, supplier_id, part_number, reg_id, field, value_raw,
                unit, value_norm, page, source_quote, confidence, quote_found_in_pdf, result, severity, message)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (did, sid, part, reg, field, None if f.get("value") is None else str(f["value"]), f.get("unit"),
                 norm, f.get("page"), q, f.get("confidence"), found, result, severity, message))
            results.append(result)
            if result == "NEEDS_REVIEW":
                db.execute("INSERT INTO review_queue(doc_id, field, review_type, reason, page, source_quote) VALUES(?,?,?,?,?,?)",
                           (did, field, review_type, message, f.get("page"), q))
            if result != "PASS":
                log("rule_engine", did, result, f"{field}: {message}")

        # --- governance checks on every field: completeness, confidence, grounding, value-in-quote ---
        required = ["supplier_name", "part_number", "issue_date", "expiry_date", "signatory"] + \
                   (["packaging_heavy_metals"] if pkg else ["battery_replaceability", "lead", "cadmium", "mercury"])
        unverified = set()
        for k in required:
            f = F[k]
            if f.get("value") is None and f.get("qualifier") != "ND":
                unverified.add(k)
                rec(k, "DOC-VALID", "NEEDS_REVIEW", "REVIEW", "required field missing", review_type="missing_evidence")
            elif f.get("confidence") != "high":
                unverified.add(k)
                rec(k, "DOC-VALID", "NEEDS_REVIEW", "REVIEW", f"AI confidence {f['confidence']}")
            elif f.get("quote") and squash(f["quote"]) not in texts.get(f.get("page"), ""):
                unverified.add(k)
                rec(k, "DOC-VALID", "NEEDS_REVIEW", "REVIEW", "quote not found on that PDF page (possible hallucination)")
            elif not value_matches_quote(k, f.get("value"), f.get("quote")):
                unverified.add(k)
                rec(k, "DOC-VALID", "NEEDS_REVIEW", "REVIEW", f"parsed value '{f.get('value')}' does not match quoted text")
        if part not in cat:
            unverified.add("part_number")
            rec("part_number", "DOC-VALID", "NEEDS_REVIEW", "REVIEW", "part not in product master")

        # --- validity ---
        exp = F["expiry_date"]["value"]
        exp = date.fromisoformat(exp) if exp else None
        if "expiry_date" in unverified:
            rec("expiry_date", "DOC-VALID", "UNVERIFIED", "REVIEW", "expiry date awaiting human verification")
        elif exp and exp < AS_OF:
            rec("expiry_date", "DOC-VALID", "EXPIRED", "MEDIUM", f"expired on {exp}")
        elif exp and exp <= AS_OF + timedelta(days=WARN_DAYS):
            rec("expiry_date", "DOC-VALID", "EXPIRING", "LOW", f"expires on {exp}")
        elif exp:
            rec("expiry_date", "DOC-VALID", "PASS", "NONE", "valid")

        # --- regulatory thresholds ---
        if pkg:
            f = F["packaging_heavy_metals"]
            if "packaging_heavy_metals" in unverified:
                rec("packaging_heavy_metals", "PPWR-HM", "UNVERIFIED", "REVIEW", "awaiting human verification before threshold check")
            elif f.get("qualifier") == "ND":
                rec("packaging_heavy_metals", "PPWR-HM", "PASS", "NONE", f"packaging heavy metals ND (below detection limit) vs limit {LIMIT['PPWR-HM']:g}", 0.0)
            elif f.get("value") is not None:
                n = float(f["value"])
                lim = LIMIT["PPWR-HM"]
                rec("packaging_heavy_metals", "PPWR-HM", "FAIL" if n > lim else "PASS",
                    "HIGH" if n > lim else "NONE", f"packaging heavy metals {n} mg/kg vs limit {lim:g}", n)
        else:
            for k, reg in METAL_REG.items():
                f = F[k]
                if k in unverified:
                    rec(k, reg, "UNVERIFIED", "REVIEW", f"{k}: awaiting human verification before threshold check")
                elif f.get("qualifier") == "ND":
                    rec(k, reg, "PASS", "NONE", f"{k} ND (below detection limit) vs limit {LIMIT[reg]} %", 0.0)
                elif f.get("value") is not None and f.get("unit") in TO_PCT:
                    n = round(float(f["value"]) * TO_PCT[f["unit"]], 6)
                    lim = LIMIT[reg]
                    if f["unit"] != "%":
                        log("pipeline", did, "normalized", f"{k}: {f['value']} {f['unit']} -> {n} %")
                    rec(k, reg, "FAIL" if n > lim else "PASS", "HIGH" if n > lim else "NONE", f"{k} {n} % vs limit {lim} %", n)
            rv, c = F["battery_replaceability"]["value"], cat.get(part)
            if rv and c in NEEDS_END_USER:
                bad = rv != "end_user"
                rec("battery_replaceability", "BATT-REM", "FAIL" if bad else "PASS", "HIGH" if bad else "NONE",
                    f"{c}: '{rv}', end-user removal required from {REM_FROM}")
            elif rv and c == "headset":
                rec("battery_replaceability", "BATT-REM", "INFO", "INFO",
                    "headset: check Art. 11 exemption criteria (wet-environment / professional-use guidance)")

        status = ("BLOCKED" if "FAIL" in results else "EXPIRED" if "EXPIRED" in results else
                  "NEEDS_REVIEW" if "NEEDS_REVIEW" in results else
                  "EXPIRING" if "EXPIRING" in results else "COMPLIANT")
        db.execute("INSERT INTO documents VALUES(?,?,?,?,?,?,?,?)", (did, r["document_type"], sid, part,
                   F["issue_date"]["value"], F["expiry_date"]["value"], status, NOW))
        log("pipeline", did, "status", status)

    db.executescript(Path("views.sql").read_text())
    db.commit()

    # --- accuracy vs answer key (the >95% KPI is measured, not assumed) ---
    gold = {g["doc_id"]: g["fields"] for g in json.loads((REF / "gold_answers.json").read_text(encoding="utf-8"))}
    rows = []
    for r in recs:
        for k, gf in gold.get(r["doc_id"], {}).items():
            af = r["fields"].get(k, {})
            g, a = gf.get("value"), af.get("value")
            gq, aq = gf.get("qualifier"), af.get("qualifier")
            if g is None and a is None and gq is None and aq is None:
                continue
            val_same = str(g) == str(a) or (isinstance(g, float) and a is not None and abs(g - float(a)) < 1e-9)
            same = val_same and (gq == aq)
            rows.append(dict(doc_id=r["doc_id"], field=k, ai_value=aq or a, correct_value=gq or g, correct=same))
    acc = pd.DataFrame(rows)
    acc.to_sql("accuracy_check", db, index=False)
    fa = acc.correct.mean() * 100
    da = acc.groupby("doc_id").correct.all().mean() * 100
    log("pipeline", "-", "accuracy", f"field {fa:.1f} %, document {da:.1f} %")
    db.commit()

    # --- export for Power BI (web Power BI cannot open SQLite, but can import Excel) ---
    with pd.ExcelWriter(DATA / "powerbi_export.xlsx") as x:
        for t in ["v_exec_overview", "v_product_bom_risk", "v_early_warning", "v_sourcing_decision",
                  "v_review_queue", "fact_compliance_records", "documents", "dim_suppliers",
                  "dim_finished_products", "dim_products", "dim_regulations", "accuracy_check", "audit_logs"]:
            pd.read_sql(f"SELECT * FROM {t}", db).to_excel(x, sheet_name=t[:31], index=False)

    print(pd.read_sql("SELECT status, COUNT(*) n FROM documents GROUP BY status", db).to_string(index=False))
    print(f"\nAI accuracy: field {fa:.1f} % ({acc.correct.sum()}/{len(acc)}), document {da:.1f} %")
    print(acc[~acc.correct].to_string(index=False))
    print("\nWrote data/compliance.db and data/powerbi_export.xlsx")


if __name__ == "__main__":
    main()
