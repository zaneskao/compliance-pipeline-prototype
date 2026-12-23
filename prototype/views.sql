-- Step 4: business logic as SQL views. Re-created on every load; review decisions update them live.

-- Document status, recalculated from rule results + human review decisions
CREATE VIEW v_doc_status AS
SELECT d.doc_id, d.document_type, s.supplier_name, d.part_number, d.expiry_date,
  CASE
    WHEN EXISTS(SELECT 1 FROM fact_compliance_records f WHERE f.doc_id=d.doc_id AND f.result='FAIL') THEN 'BLOCKED'
    WHEN EXISTS(SELECT 1 FROM review_queue r WHERE r.doc_id=d.doc_id AND r.status='REJECTED') THEN 'REJECTED_REQUEST_NEW_DOC'
    WHEN EXISTS(SELECT 1 FROM fact_compliance_records f WHERE f.doc_id=d.doc_id AND f.result='EXPIRED') THEN 'EXPIRED'
    WHEN EXISTS(SELECT 1 FROM review_queue r WHERE r.doc_id=d.doc_id AND r.status='PENDING') THEN 'NEEDS_REVIEW'
    WHEN EXISTS(SELECT 1 FROM fact_compliance_records f WHERE f.doc_id=d.doc_id AND f.result='EXPIRING') THEN 'EXPIRING'
    ELSE 'COMPLIANT' END AS status,
  (SELECT group_concat(message, '; ') FROM fact_compliance_records f
    WHERE f.doc_id=d.doc_id AND f.result IN ('FAIL','EXPIRED','EXPIRING')) AS issues
FROM documents d JOIN dim_suppliers s USING(supplier_id);

-- Risk score per document (0 = fine, 100 = cannot ship to the EU)
CREATE VIEW v_supplier_risk AS
SELECT *, CASE status WHEN 'BLOCKED' THEN 100 WHEN 'REJECTED_REQUEST_NEW_DOC' THEN 80 WHEN 'EXPIRED' THEN 60
                      WHEN 'NEEDS_REVIEW' THEN 50 WHEN 'EXPIRING' THEN 20 ELSE 0 END AS risk_score,
          CASE WHEN status IN ('BLOCKED','REJECTED_REQUEST_NEW_DOC') THEN 'High'
               WHEN status IN ('EXPIRED','NEEDS_REVIEW') THEN 'Medium'
               WHEN status = 'EXPIRING' THEN 'Low' ELSE 'None' END AS risk_level
FROM v_doc_status;

-- Sourcing decision: price, carbon footprint, annualized spend, and compliance risk
CREATE VIEW v_sourcing_decision AS
WITH base AS (
  SELECT q.part_number, p.used_in, q.supplier_name, q.unit_price_usd, q.lead_time_days,
         q.carbon_footprint_kg_co2e, fp.annual_eu_units,
         ROUND(q.unit_price_usd * fp.annual_eu_units, 0) AS annual_spend_usd,
         COALESCE(r.doc_id, '-') AS evidence_doc, COALESCE(r.status, 'NO_EVIDENCE') AS status,
         COALESCE(r.risk_score, 90) AS risk_score, r.expiry_date,
         CASE WHEN r.doc_id IS NULL THEN 'no declaration on file'
              WHEN r.issues IS NOT NULL THEN r.issues
              WHEN r.status = 'NEEDS_REVIEW' THEN 'pending human review'
              WHEN r.status = 'REJECTED_REQUEST_NEW_DOC' THEN 'rejected in review, new document requested'
              ELSE '' END AS issues
  FROM sourcing_quotes q
  JOIN dim_products p USING(part_number)
  JOIN dim_finished_products fp ON fp.product_name = p.used_in
  LEFT JOIN v_supplier_risk r ON r.part_number=q.part_number AND r.supplier_name=q.supplier_name)
SELECT *,
  CASE WHEN status IN ('BLOCKED','REJECTED_REQUEST_NEW_DOC','NO_EVIDENCE') THEN NULL
       ELSE ROUND(unit_price_usd * (1 + CASE status
            WHEN 'EXPIRED' THEN (SELECT value FROM assumptions WHERE name='premium_expired')
            WHEN 'NEEDS_REVIEW' THEN (SELECT value FROM assumptions WHERE name='premium_pending_review')
            WHEN 'EXPIRING' THEN (SELECT value FROM assumptions WHERE name='premium_expiring') ELSE 0 END), 3)
  END AS risk_adjusted_cost_usd,
  CASE WHEN status IN ('BLOCKED','REJECTED_REQUEST_NEW_DOC','NO_EVIDENCE') THEN NULL
       ELSE ROUND(unit_price_usd * annual_eu_units * (1 + CASE status
            WHEN 'EXPIRED' THEN (SELECT value FROM assumptions WHERE name='premium_expired')
            WHEN 'NEEDS_REVIEW' THEN (SELECT value FROM assumptions WHERE name='premium_pending_review')
            WHEN 'EXPIRING' THEN (SELECT value FROM assumptions WHERE name='premium_expiring') ELSE 0 END), 0)
  END AS annual_risk_adjusted_usd,
  CASE WHEN status IN ('BLOCKED','REJECTED_REQUEST_NEW_DOC') THEN 'Not eligible for EU'
       WHEN status = 'NO_EVIDENCE' THEN 'Request declaration first'
       WHEN status IN ('EXPIRED','NEEDS_REVIEW') THEN 'Eligible after fix'
       ELSE 'Eligible' END AS recommendation
FROM base;

-- Finished product BOM roll-up: EU revenue exposure when any BOM component lacks an eligible supplier
CREATE VIEW v_product_bom_risk AS
WITH part_ready AS (
  SELECT p.used_in AS product_name, p.part_number,
         MAX(CASE WHEN s.recommendation = 'Eligible' THEN 1 ELSE 0 END) AS has_eligible_supplier,
         MAX(CASE WHEN s.recommendation IN ('Eligible','Eligible after fix') THEN 1 ELSE 0 END) AS has_fixable_supplier
  FROM dim_products p
  LEFT JOIN v_sourcing_decision s USING(part_number)
  GROUP BY p.used_in, p.part_number)
SELECT fp.product_name,
       COUNT(pr.part_number) AS bom_parts,
       SUM(pr.has_eligible_supplier) AS parts_ready,
       fp.annual_eu_units,
       fp.annual_eu_revenue_usd,
       CASE WHEN SUM(pr.has_eligible_supplier) = COUNT(pr.part_number) THEN 'READY'
            WHEN SUM(pr.has_fixable_supplier) = COUNT(pr.part_number) THEN 'AT_RISK_NEEDS_FIX'
            ELSE 'BLOCKED' END AS eu_readiness,
       COALESCE((SELECT group_concat(part_number, ', ') FROM part_ready x
                 WHERE x.product_name = fp.product_name AND x.has_eligible_supplier = 0), '-') AS exposed_parts
FROM dim_finished_products fp
JOIN part_ready pr USING(product_name)
GROUP BY fp.product_name, fp.annual_eu_units, fp.annual_eu_revenue_usd;

-- Early-warning alerts: lead time + transit buffer vs. the EU removability date or a verified certificate expiry.
-- Only verified values can raise a deadline alert: a date still waiting for human review gives a "confirm first" warning instead.
CREATE VIEW v_early_warning AS
WITH params AS (
  SELECT (SELECT value FROM run_metadata WHERE key='as_of_date') AS as_of,
         CAST((SELECT value FROM assumptions WHERE name='transit_buffer_days') AS INTEGER) AS buf,
         (SELECT applies_from FROM dim_regulations WHERE reg_id='BATT-REM') AS rem_date),
s2 AS (
  SELECT s.*,
         date(p.as_of, '+' || (s.lead_time_days + p.buf) || ' days') AS earliest_eu_arrival,
         p.rem_date,
         -- removability confirmed = the declaration states end-user (or headset info) and nobody still has to check it
         CASE WHEN EXISTS (SELECT 1 FROM fact_compliance_records f WHERE f.doc_id = s.evidence_doc
                             AND f.field = 'battery_replaceability' AND f.result IN ('PASS','INFO'))
               AND NOT EXISTS (SELECT 1 FROM review_queue r WHERE r.doc_id = s.evidence_doc
                             AND r.field = 'battery_replaceability' AND r.status = 'PENDING')
              THEN 1 ELSE 0 END AS removability_confirmed,
         CASE WHEN EXISTS (SELECT 1 FROM review_queue r WHERE r.doc_id = s.evidence_doc
                             AND r.field = 'expiry_date' AND r.status = 'PENDING') THEN 0 ELSE 1 END AS expiry_verified,
         COALESCE((SELECT r.corrected_value FROM review_queue r WHERE r.doc_id = s.evidence_doc AND r.field = 'expiry_date'
                     AND r.status = 'APPROVED' AND r.corrected_value IS NOT NULL AND r.corrected_value != ''),
                  s.expiry_date) AS expiry_checked
  FROM v_sourcing_decision s CROSS JOIN params p
  WHERE s.status NOT IN ('BLOCKED','REJECTED_REQUEST_NEW_DOC'))
SELECT part_number, used_in, supplier_name, lead_time_days, earliest_eu_arrival, status,
       CASE
         WHEN part_number LIKE 'BAT-%' AND removability_confirmed = 0 AND earliest_eu_arrival >= rem_date THEN 'CRITICAL'
         WHEN expiry_verified = 1 AND expiry_checked IS NOT NULL AND earliest_eu_arrival >= expiry_checked THEN 'CRITICAL'
         WHEN expiry_verified = 0 THEN 'WARNING'
         WHEN status IN ('EXPIRED','NEEDS_REVIEW','EXPIRING','NO_EVIDENCE') THEN 'WARNING'
         ELSE 'OK' END AS alert_level,
       CASE
         WHEN part_number LIKE 'BAT-%' AND removability_confirmed = 0 AND earliest_eu_arrival >= rem_date
           THEN 'End-user removability not confirmed, and the next shipment arrives after the ' || rem_date || ' requirement; escalate within 5 business days'
         WHEN expiry_verified = 1 AND expiry_checked IS NOT NULL AND earliest_eu_arrival >= expiry_checked
           THEN 'Declaration expires (' || expiry_checked || ') before next shipment arrives in EU'
         WHEN expiry_verified = 0
           THEN 'Expiry date awaiting human verification; confirm it before the next PO'
         WHEN status IN ('EXPIRED','NEEDS_REVIEW','EXPIRING','NO_EVIDENCE')
           THEN 'Documentation action needed before next PO (' || status || ')'
         ELSE 'No delivery-window conflict' END AS alert_reason
FROM s2;

CREATE VIEW v_review_queue AS
SELECT r.review_id, r.doc_id, s.supplier_name, d.part_number, r.field, r.review_type, r.reason, r.page,
       r.source_quote, r.status, r.reviewer, r.decided_at, r.corrected_value, r.note
FROM review_queue r JOIN documents d USING(doc_id) JOIN dim_suppliers s USING(supplier_id);

CREATE VIEW v_exec_overview AS
SELECT (SELECT COUNT(*) FROM documents) AS documents_processed,
       (SELECT COUNT(*) FROM v_doc_status WHERE status IN ('COMPLIANT','EXPIRING')) AS documents_usable,
       ROUND(100.0 * (SELECT COUNT(*) FROM v_doc_status WHERE status IN ('COMPLIANT','EXPIRING'))
             / (SELECT COUNT(*) FROM documents), 1) AS usable_pct,
       (SELECT COUNT(DISTINCT part_number) FROM v_sourcing_decision WHERE risk_score >= 80) AS parts_with_high_risk_quotes,
       (SELECT COUNT(*) FROM review_queue WHERE status='PENDING') AS reviews_pending,
       COALESCE((SELECT SUM(annual_eu_revenue_usd) FROM v_product_bom_risk WHERE eu_readiness != 'READY'), 0) AS eu_revenue_at_risk_usd,
       (SELECT COUNT(*) FROM v_early_warning WHERE alert_level = 'CRITICAL') AS critical_early_warnings;
