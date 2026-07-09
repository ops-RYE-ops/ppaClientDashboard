"""
app.py — RYE Client Dashboard Builder (Streamlit front-end)
================================================================
Turns the PPA modeller's portfolio_comparison.csv + supplier invoices into a
self-contained client dashboard (the 3-tab RYE template).

Pipeline:
  1. Upload the modeller CSV               (the RYE-side numbers)
  2. Drop invoice PDFs -> Claude extracts  (non-standard bills, read by LLM)
  3. Review / correct the extracted values (human-in-the-loop)
  4. Generate -> deterministic builder fills the template -> download HTML

The LLM only READS invoices. Every figure is computed in compute.py.

Run locally:
    pip install -r requirements.txt
    # put ANTHROPIC_API_KEY in .streamlit/secrets.toml
    streamlit run app.py
================================================================
"""

import json

import pandas as pd
import streamlit as st

import compute
import dashboard_builder as builder
from invoice_extract import extract_invoice, FIELDS, MODEL

st.set_page_config(page_title="RYE · Client Dashboard Builder", page_icon="⚡", layout="wide")
st.markdown("""<style>
.stApp{background:#000;color:#ededed;font-family:'Geist',system-ui,sans-serif}
h1,h2,h3{letter-spacing:-.02em}
section[data-testid="stSidebar"]{background:#0a0a0a;border-right:1px solid #1f1f1f}
</style>""", unsafe_allow_html=True)

st.markdown("# ⚡ Client Dashboard Builder")
st.caption("RYE · turns modeller output + invoices into a client-ready dashboard")

API_KEY = st.secrets.get("ANTHROPIC_API_KEY")

# ----------------------------------------------------------------------
# Sidebar: client, model, market figures
# ----------------------------------------------------------------------
with st.sidebar:
    st.markdown("### Setup")
    client = st.text_input("Client name", value="Client")
    model = st.text_input("Claude model", value=MODEL,
                          help="Whichever model your API key can use. Haiku is "
                               "cheaper and has a higher rate limit.")
    if not API_KEY:
        st.warning("No ANTHROPIC_API_KEY in secrets — invoice extraction disabled. "
                   "Add it to .streamlit/secrets.toml (local) or the Streamlit Cloud "
                   "secrets box (deployed).")

    st.markdown("### Market figures")
    st.caption("Refresh weekly. Drives the Market-context tab.")
    try:
        market = json.load(open("market.json"))
    except FileNotFoundError:
        market = {"spotNow": 100.0, "power2026": [], "power5y": [], "gas3m": [], "gasContracts": []}
    market.pop("_comment", None)
    market["spotNow"] = st.number_input("Power spot now (£/MWh)", value=float(market.get("spotNow", 100)), step=0.5)
    with st.expander("Advanced: series & gas contracts (JSON)"):
        raw = st.text_area("market overrides", value=json.dumps(
            {k: market[k] for k in ("power2026", "power5y", "gas3m", "gasContracts") if k in market}, indent=1), height=180)
        try:
            market.update(json.loads(raw))
        except json.JSONDecodeError:
            st.error("market JSON invalid — using last good values")

# ----------------------------------------------------------------------
# Step 1 — modeller output
# ----------------------------------------------------------------------
st.markdown("### 1 · Modeller output")
st.caption("Upload the PPA modeller's portfolio_comparison.csv.")
csv_up = st.file_uploader("portfolio_comparison.csv", type=["csv"], key="csv")
port_df = None
if csv_up is not None:
    port_df = pd.read_csv(csv_up)
    st.dataframe(port_df, use_container_width=True, hide_index=True)

st.caption("Optional: portfolio_profiles.csv (adds the average-weekday load "
           "chart with band overlay to each site).")
prof_up = st.file_uploader("portfolio_profiles.csv", type=["csv"], key="profcsv")
prof_df = pd.read_csv(prof_up) if prof_up is not None else None

# ----------------------------------------------------------------------
# Step 2 — invoices -> Claude extraction
# ----------------------------------------------------------------------
st.markdown("### 2 · Invoices (optional — for the savings tab)")
st.caption("Drop supplier PDF invoices — multiple per site is fine, they're "
           "combined. Claude reads them; you review before anything is used.")
inv_files = st.file_uploader("Invoice PDFs", type=["pdf"], accept_multiple_files=True, key="inv")

if "invoices" not in st.session_state:
    st.session_state.invoices = []

if inv_files and API_KEY and st.button("Extract invoices with Claude"):
    rows, warns = [], []
    prog = st.progress(0.0)
    for i, f in enumerate(inv_files):
        data, w = extract_invoice(f.read(), API_KEY, model=model, filename=f.name)
        rows.append(data)
        warns += [f"{f.name}: {x}" for x in w]
        prog.progress((i + 1) / len(inv_files))
    st.session_state.invoices = rows
    for w in warns:
        st.warning(w)

# ----------------------------------------------------------------------
# Step 3 — review extracted invoice values
# ----------------------------------------------------------------------
inv_by_mpan = {}
if st.session_state.invoices:
    st.markdown("### 3 · Review extracted values")
    st.caption("Correct anything the model mis-read before generating.")
    cols = FIELDS + ["_source"]
    inv_df = pd.DataFrame([{c: r.get(c) for c in cols} for r in st.session_state.invoices])
    edited = st.data_editor(inv_df, use_container_width=True, hide_index=True, key="inv_edit")

    # Group by MPAN, then merge multiple invoices per site (sums kWh, keeps rates)
    groups = {}
    for _, r in edited.iterrows():
        mpan = str(r.get("mpan") or "").strip()
        if mpan and mpan.lower() != "nan":
            groups.setdefault(mpan, []).append(r.to_dict())
    for mpan, rws in groups.items():
        inv_by_mpan[mpan] = compute.merge_invoices(rws)
        if len(rws) > 1:
            st.caption(f"↳ {mpan}: combined {len(rws)} invoices for a fuller day/night split.")

# ----------------------------------------------------------------------
# Step 4 — generate
# ----------------------------------------------------------------------
st.markdown("### 4 · Generate dashboard")
if port_df is None:
    st.info("Upload the modeller CSV to enable generation.")
else:
    if st.button("Generate dashboard", type="primary"):
        rye = compute.build_rye_data(client, port_df, inv_by_mpan, market, prof_df)
        html = builder.build_html(rye)
        if not rye["savings"]:
            st.info("No matched invoices — dashboard built without the savings tab data "
                    "(the tab will show empty). Add invoices to populate it.")
        st.download_button("⬇ Download dashboard HTML", html,
                           file_name=f"{client.replace(' ', '_')}_energy_dashboard.html",
                           mime="text/html")
        with st.expander("Preview", expanded=True):
            st.components.v1.html(html, height=900, scrolling=True)
