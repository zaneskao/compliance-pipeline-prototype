# Design notes

How the prototype is put together, and why. All companies, products and documents are fictional.

## 1. Start from the decision

The end user is a procurement buyer choosing between supplier quotes for a part. For each quote, they need three answers: **can I buy it, why or why not, and what do I need to chase first?** Every field the pipeline extracts exists because one of those answers depends on it.

## 2. The data contract

The AI fills a fixed template for each supplier declaration (`prototype/schema.py`, `prototype/extraction_prompt.txt`). Anything that doesn't fit the template is rejected before it reaches the database.

| Field | Type | Why procurement needs it |
|---|---|---|
| `supplier_name`, `part_number` | text | Match the document to a quote |
| `issue_date`, `expiry_date` | date (YYYY-MM-DD) | Is the declaration still valid? |
| `signatory` | text | An unsigned declaration isn't valid evidence |
| `battery_replaceability` | `end_user` / `professional` / `not_replaceable` | EU end-user removability rule for mice and keyboards from 2027-02-18 |
| `lead`, `cadmium`, `mercury` | amount + unit (`%`, `ppm`, `mg/kg`) | EU battery substance limits |
| `packaging_heavy_metals` | amount + unit | EU packaging limit (Pb + Cd + Hg + Cr(VI)) |

Every field also carries:

- **page**: the PDF page the value came from
- **quote**: the exact source line, copied word for word
- **confidence**: high, medium or low

If a value isn't in the document, the AI leaves it blank. It never guesses.

## 3. Regulations as data

Regulations are unstructured text too, so they go through the same steps as supplier documents (`prototype/extract_regulations.py`):

1. **Raw data:** the official Official Journal PDFs of Regulation (EU) 2023/1542 (batteries) and Regulation (EU) 2025/40 (packaging), in `prototype/regulations/`.
2. **Cut the relevant articles with fixed rules:** `regulations/sources.json` lists the headings to find (Batteries Art. 6, Art. 11, Art. 96 and Annex I; PPWR Art. 5 and Art. 71). The excerpts keep their page numbers.
3. **AI reads the excerpts into a fixed template** (`RegulationRule` in `schema.py`): requirement, scope, limit and unit, and the date it applies from, each with its page, an exact quote and a confidence level.
4. **Check before use:** the output must fit the template, and every quote must be found on its cited page. A limit that can't be traced is not loaded, and `load.py` stops if any rule it needs is missing.
5. **A person signs off** the resulting table before it is used. I checked every threshold against the text.

| Rule | Limit | Applies from | Source |
|---|---|---|---|
| Mercury in batteries | 0.0005 % | 2024-02-18 | Batteries Reg. Annex I entry 1; Art. 96(2) |
| Cadmium in portable batteries | 0.002 % | 2024-02-18 | Annex I entry 2; Art. 96(2) |
| Lead in portable batteries | 0.01 % | 2024-08-18 | Annex I entry 3 |
| End-user removable portable battery | required | 2027-02-18 | Art. 11(1); Art. 96(2)(a) |
| Pb + Cd + Hg + Cr(VI) in packaging | 100 mg/kg | 2026-08-12 | PPWR Art. 5(4); Art. 71 |
| Declaration signed, dated and unexpired | internal policy | – | `regulations/internal_policy.json`, not parsed from any regulation |

"Applies from" is the date the 2023 Regulation itself applies; the cadmium and mercury limits already existed under the earlier Batteries Directive. The removability rule covers all products with portable batteries; which product types the prototype checks it for (mice and keyboards; headsets flagged for an exemption check) is a scoping choice in `load.py`, not part of the regulation.

A lesson from this step: the PDF library used for supplier documents returned blank pages for the Batteries Regulation because of how its fonts are embedded, without raising an error. The regulation reader uses a different library and warns whenever a page comes back empty.

In a company setting, new and amended regulations would arrive through a monitoring feed into the same step, and the compliance team would own the sign-off.

## 4. Key design decisions

**AI only reads; rules and people decide.** The model's only job is to copy values out of documents. Every verdict comes from fixed rules or a human reviewer, so the same data always gives the same answer, and every decision can be explained.

**A mismatch goes to a person, not to a verdict.** After extraction, the system searches for each quoted line on the cited PDF page. If it isn't there, the value might be misread, so the item goes to human review instead of blocking or approving the supplier. A wrong reading shouldn't become a wrong decision.

**Uncertain is not the same as non-compliant.** Low confidence, a missing required field, or a mismatched quote all lead to review. Only a confirmed value over a limit leads to BLOCKED.

**One status per document, most severe wins:**

`BLOCKED` > `REJECTED_REQUEST_NEW_DOC` > `EXPIRED` > `NEEDS_REVIEW` > `EXPIRING` > `COMPLIANT`

**Units and lab qualifiers are normalised before comparison.** Suppliers report in `%`, `ppm`, `mg/kg`, or non-detect (`ND` / `< MDL`) in lab reports; everything is normalised to one unit and logged.

**Value-to-quote consistency is checked deterministically.** In addition to checking that the quoted line appears on its cited PDF page, the rule engine parses dates and numbers out of the quote itself to verify that the extracted value matches its own supporting text.

**Unverified fields do not produce automated PASS/FAIL verdicts.** If a field fails grounding or value-to-quote verification, it is recorded as `UNVERIFIED` and routed to the review queue rather than evaluated against regulatory thresholds using an untrusted value. Missing required evidence (`missing_evidence`) cannot be approved without requesting a new declaration.

**One set of logic.** All business logic lives in SQL views (`prototype/views.sql`). The dashboard, a direct query and the Excel export read the same views, so they can't disagree.

**Commercial & early-warning intelligence.** Quotes are joined with finished-product BOM volumes (`dim_finished_products`) and supplier-reported product carbon footprints (`carbon_footprint_kg_co2e`) to quantify EU revenue at risk (`v_product_bom_risk`), annualized spend deltas, and lead-time early-warning alerts (`v_early_warning`, flagging shipments whose `as_of_date + lead_time_days + 14d buffer` arrives after the `2027-02-18` removability requirement while end-user removability is not yet confirmed, or after a verified certificate expiry date; a date still awaiting human review raises a "confirm first" warning instead of a deadline alert).

**Risk-adjusted cost is explicit about its assumptions.** Quotes with paperwork to fix get a small premium: 5 % expired, 3 % pending review, 1 % expiring within 90 days. These numbers are placeholders, kept in an `assumptions` table, to be agreed with procurement and finance.

## 5. Data model

A star schema: documents and their check results in the middle, linked to suppliers, parts and regulations, plus quotes, the review queue and the audit log.

```mermaid
erDiagram
  dim_suppliers ||--o{ documents : submits
  dim_products ||--o{ documents : covers
  documents ||--o{ fact_compliance_records : "checked as"
  dim_regulations ||--o{ fact_compliance_records : "limit from"
  documents ||--o{ review_queue : "flags for"
  documents ||--o{ audit_logs : "logged in"
  dim_products ||--o{ sourcing_quotes : "quoted for"
  dim_finished_products ||--o{ dim_products : "contains"

  dim_suppliers {
    int supplier_id PK
    text supplier_name
  }
  dim_finished_products {
    text product_name PK
    int annual_eu_units
    real annual_eu_revenue_usd
  }
  dim_products {
    text part_number PK
    text description
    text used_in FK
    text product_category
  }
  dim_regulations {
    text reg_id PK
    text regulation
    text requirement
    real threshold
    text unit
    date applies_from
  }
  documents {
    text doc_id PK
    text document_type
    int supplier_id FK
    text part_number FK
    date issue_date
    date expiry_date
    text status
  }
  fact_compliance_records {
    int record_id PK
    text doc_id FK
    text reg_id FK
    text field
    text value_raw
    real value_norm
    int page
    text source_quote
    text confidence
    int quote_found_in_pdf
    text result
    text message
  }
  review_queue {
    int review_id PK
    text doc_id FK
    text field
    text review_type
    text reason
    text status
    text reviewer
    text corrected_value
    text note
  }
  sourcing_quotes {
    text part_number FK
    text supplier_name
    real unit_price_usd
    int lead_time_days
    real carbon_footprint_kg_co2e
  }
  audit_logs {
    int log_id PK
    text logged_at
    text actor
    text doc_id FK
    text action
    text detail
  }
```

Three helper tables sit outside the star: `assumptions` (risk premiums and the transit buffer), `run_metadata` (the as-of date of each run) and `accuracy_check` (AI output compared with the answer key).

## 6. Fault-injection testing & guardrails

`prototype/reference/gold_answers.json` is a manually verified ground-truth dataset for all eight documents (64 populated fields). To test both the accuracy-tracking pipeline and the guardrails, two deliberate extraction errors are injected into `prototype/data/sample_chat_extraction.json`:

1. **Fabricated value & quote (`D04`, cadmium):** `0.0018 %` instead of `0.0008 %` — caught by the PDF page-level quote check (`quote_found_in_pdf = 0`), marked `UNVERIFIED`, and routed to human review.
2. **Transposed date with valid quote (`D07`, expiry date):** `2027-01-02` parsed from `Valid until: 20 Jan 2027` — caught by the deterministic value-to-quote consistency check (`value_matches_quote`) and routed to human review.

| Measure | Result |
|---|---|
| Benchmark field-level accuracy (with 2 injected errors) | 96.9 % (62 of 64 fields) |
| Benchmark document-level accuracy (with 2 injected errors) | 75.0 % (6 of 8 documents) |
| Guardrail interception rate on injected errors | 100 % (2 of 2 routed to human review) |

Document-level accuracy is the operational KPI to monitor alongside field-level accuracy, because one misread field can alter a sourcing decision.

## 7. Governance operating model (production target)

Designed for 8–10 active cross-functional users with clear ownership and a 5-business-day escalation SLA:

| Role / Stakeholder | Primary View | Ownership & SLA |
|---|---|---|
| Sourcing Managers (3–4) | Sourcing decision matrix (`v_sourcing_decision`) | Compare quotes, carbon footprint, and risk-adjusted spend; hold POs on `BLOCKED` or `NO_EVIDENCE` parts |
| Compliance / QA Engineers (2) | Audit trail & review queue (`v_review_queue`) | Triage `extraction_check` overrides and `missing_evidence` rejections within 2 business days |
| Sustainability / ESG Lead (1–2) | Regulations table & BI export (`dim_regulations`, `powerbi_export.xlsx`) | Sign off regulatory threshold updates; feed verified supplier PCF and compliance logs into CSRD / ESRS annual reporting |
| Commercial & Operations Leadership (2) | Executive overview (`v_exec_overview`, `v_product_bom_risk`, `v_early_warning`) | Review EU revenue at risk and `CRITICAL` early-warning alerts; resolve escalations within 5 business days |

## 8. Limits and what a production version would change

| Prototype | Production |
|---|---|
| Run by hand | Triggered when a supplier uploads a document |
| Local SQLite | Company data warehouse |
| Some rules in code | Rules read from a table the compliance team maintains |
| Suppliers matched by name | Supplier IDs from the ERP |
| Digital PDFs only | Document-parsing service for scans and other languages |
| Eight documents | Batching, monitoring and regular sampled accuracy checks |

What stays the same: start from the decision, turn both the reports and the rules into structured data, and make every number traceable and reviewable.
