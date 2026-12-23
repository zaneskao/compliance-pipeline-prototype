"""
Step 5: decision dashboard.   Run:  streamlit run app.py
Three tabs: executive overview, sourcing decision matrix, audit trail + human review queue.
Approve / Reject writes to the database and the audit log, and the views update immediately.
"""
import sqlite3
from datetime import datetime
import pandas as pd
import streamlit as st

DB = "data/compliance.db"
st.set_page_config(page_title="Supplier compliance intelligence (prototype)", layout="wide")


def q(sql, params=()):
    with sqlite3.connect(DB) as con:
        return pd.read_sql(sql, con, params=params)


def run(sql, params=()):
    with sqlite3.connect(DB) as con:
        con.execute(sql, params)


st.title("Supplier compliance intelligence")
st.caption("Prototype with a fictional company and invented supplier data. "
           "Pipeline: PDF → LLM structured extraction (Pydantic) → rule engine → SQLite → SQL views → this dashboard.")

tab1, tab2, tab3 = st.tabs(["Executive overview", "Sourcing decision matrix", "Audit trail & review queue"])

with tab1:
    o = q("SELECT * FROM v_exec_overview").iloc[0]
    acc = q("SELECT AVG(correct)*100 AS field_acc FROM accuracy_check").iloc[0, 0]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("EU revenue at risk", f"${o.eu_revenue_at_risk_usd/1e6:.1f}M")
    c2.metric("Critical early warnings", int(o.critical_early_warnings))
    c3.metric("Usable as evidence", f"{o.usable_pct:.0f}%")
    c4.metric("Reviews pending", int(o.reviews_pending))
    c5.metric("Guardrail benchmark", f"{acc:.1f}%")
    st.subheader("Finished product BOM readiness (EU market exposure)")
    st.dataframe(q("SELECT product_name, bom_parts, parts_ready, annual_eu_units, annual_eu_revenue_usd, "
                   "eu_readiness, exposed_parts FROM v_product_bom_risk ORDER BY annual_eu_revenue_usd DESC"),
                 use_container_width=True, hide_index=True)
    st.subheader("Early-warning alerts (lead time + 14d buffer vs. deadlines)")
    st.dataframe(q("SELECT alert_level, part_number, used_in, supplier_name, lead_time_days, earliest_eu_arrival, "
                   "status, alert_reason FROM v_early_warning WHERE alert_level != 'OK' ORDER BY alert_level"),
                 use_container_width=True, hide_index=True)
    st.subheader("Documents by status")
    s = q("SELECT status, COUNT(*) AS documents FROM v_doc_status GROUP BY status").set_index("status")
    st.bar_chart(s)
    st.subheader("Documents")
    st.dataframe(q("SELECT doc_id, supplier_name, part_number, expiry_date, status, risk_score, issues "
                   "FROM v_supplier_risk ORDER BY risk_score DESC"), use_container_width=True, hide_index=True)

with tab2:
    parts = q("SELECT DISTINCT part_number || ' — ' || used_in AS p FROM v_sourcing_decision ORDER BY 1").p.tolist()
    pick = st.selectbox("Part", parts)
    part = pick.split(" — ")[0]
    m = q("SELECT supplier_name, unit_price_usd, lead_time_days, carbon_footprint_kg_co2e, annual_spend_usd, "
          "evidence_doc, status, risk_score, risk_adjusted_cost_usd, recommendation, issues "
          "FROM v_sourcing_decision WHERE part_number=? ORDER BY unit_price_usd", (part,))
    st.dataframe(m, use_container_width=True, hide_index=True)
    st.scatter_chart(m, x="unit_price_usd", y="risk_score", color="supplier_name")
    ok = m.dropna(subset=["risk_adjusted_cost_usd"]).sort_values("risk_adjusted_cost_usd")
    cheapest = m.iloc[0]
    if len(ok):
        best = ok.iloc[0]
        delta_annual = (best.unit_price_usd - cheapest.unit_price_usd) * q(
            "SELECT annual_eu_units FROM v_sourcing_decision WHERE part_number=? LIMIT 1", (part,)).iloc[0, 0]
        st.success(f"Cheapest quote: {cheapest.supplier_name} at ${cheapest.unit_price_usd:.2f}. "
                   f"Best risk-adjusted option: {best.supplier_name} at ${best.risk_adjusted_cost_usd:.3f} "
                   f"({best.recommendation}; annualized unit-price delta vs. cheapest: ${delta_annual:,.0f}/yr, "
                   f"PCF: {best.carbon_footprint_kg_co2e:.2f} kg CO2e/unit).")
    else:
        st.warning("No supplier for this part is eligible yet: request or fix documents before awarding.")
    st.caption("Risk-adjusted cost = price × (1 + premium). Premiums are assumptions in the `assumptions` table.")

with tab3:
    st.subheader("Human review queue")
    reviewer = st.text_input("Reviewer name", "Zane")
    pend = q("SELECT * FROM v_review_queue WHERE status='PENDING'")
    if pend.empty:
        st.info("No pending reviews.")
    for _, r in pend.iterrows():
        with st.container(border=True):
            badge = "Missing evidence" if r.review_type == "missing_evidence" else "Extraction check"
            st.markdown(f"**{r.doc_id}** · {r.supplier_name} · {r.part_number} · field `{r.field}` · page {r.page} · *{badge}*")
            st.write(f"Reason: {r.reason}")
            st.code(r.source_quote or "(no quote: value missing in the document)", language=None)
            corrected = ""
            if r.review_type != "missing_evidence":
                corrected = st.text_input("Verified / corrected value (optional)", key=f"c{r.review_id}")
            note = st.text_input("Note", key=f"n{r.review_id}")
            a, b, _ = st.columns([1.4, 1.8, 5])
            if r.review_type != "missing_evidence":
                if a.button("Approve & verify", key=f"APPROVED{r.review_id}"):
                    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    run("UPDATE review_queue SET status=?, reviewer=?, decided_at=?, corrected_value=?, note=? WHERE review_id=?",
                        ("APPROVED", reviewer, now, corrected or None, note, int(r.review_id)))
                    detail = f"{r.field}: verified={corrected or 'as-extracted'}" + (f" ({note})" if note else "")
                    run("INSERT INTO audit_logs(logged_at, actor, doc_id, action, detail) VALUES(?,?,?,?,?)",
                        (now, reviewer, r.doc_id, "review_approved", detail))
                    st.rerun()
            else:
                a.caption("Missing required evidence cannot be approved without a new document.")
            if b.button("Reject & request new doc", key=f"REJECTED{r.review_id}"):
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                run("UPDATE review_queue SET status=?, reviewer=?, decided_at=?, note=? WHERE review_id=?",
                    ("REJECTED", reviewer, now, note, int(r.review_id)))
                run("INSERT INTO audit_logs(logged_at, actor, doc_id, action, detail) VALUES(?,?,?,?,?)",
                    (now, reviewer, r.doc_id, "review_rejected", f"{r.field}: {note or 'new declaration requested'}"))
                st.rerun()
    st.subheader("Field lineage: every value back to its PDF page and quote")
    doc = st.selectbox("Document", q("SELECT doc_id FROM documents ORDER BY 1").doc_id.tolist())
    st.dataframe(q("SELECT field, reg_id, value_raw, unit, value_norm, page, source_quote, confidence, "
                   "quote_found_in_pdf, result, message FROM fact_compliance_records WHERE doc_id=?", (doc,)),
                 use_container_width=True, hide_index=True)
    st.subheader("Audit log")
    st.dataframe(q("SELECT logged_at, actor, doc_id, action, detail FROM audit_logs ORDER BY log_id DESC"),
                 use_container_width=True, hide_index=True)
