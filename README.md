# PPA Client Dashboard Builder

Turns the [PPA modeller](https://github.com/ops-RYE-ops/passthroughCosts)'s
`portfolio_comparison.csv` plus supplier invoices into a self-contained,
client-ready HTML dashboard (portfolio cost, savings vs incumbent, market context)
on the RYE design system.

**Separation of concerns:** the modeller produces verified cost numbers; this app
presents them. The only link between the two is the CSV schema — treat it as a
stable contract.

## How it works

```
modeller CSV ─┐
              ├─► compute.py (all the maths) ─► dashboard_builder.py ─► dashboard.html
invoices ─► Claude (reads only) ─► review ─┘        template.html + market.json
```

The LLM only **reads** invoices (they're non-standard). Every number a client sees
is calculated in `compute.py` in plain Python — nothing is invented.

## Files

| File | What it is |
|------|------------|
| `app.py` | Streamlit UI (upload CSV, drop invoices, review, generate) |
| `invoice_extract.py` | Claude call: invoice PDF → fixed-schema JSON + validation flags |
| `compute.py` | Deterministic maths: parse portfolio, standardise, savings |
| `dashboard_builder.py` | Injects the data into `template.html` |
| `template.html` | The locked 3-tab dashboard (data-driven) |
| `market.json` | Weekly wholesale figures for the Market-context tab |

## Run locally

```bash
pip install -r requirements.txt
cp .streamlit/secrets.toml.example .streamlit/secrets.toml   # then add your key
streamlit run app.py
```

## Deploy (Streamlit Cloud)

1. Push to GitHub (secrets are git-ignored — never committed).
2. Create the app on share.streamlit.io, pointing at `app.py`.
3. Add `ANTHROPIC_API_KEY` in the app's **Secrets** box.

## Workflow

1. **Modeller output** — upload `portfolio_comparison.csv`.
2. **Invoices** (optional) — drop PDFs, click *Extract*, Claude reads them.
3. **Review** — correct anything mis-read (invoices are messy; the 1 kVA quirk is real).
4. **Generate** — download the dashboard, or push it to a hosted viewer.

Without invoices the portfolio and market tabs still build; the savings tab needs
at least one matched invoice.

## Notes

- Costs exclude VAT (recoverable) and CCL (payable under any supplier).
- Sites without an invoice are estimated from the invoiced sites' standardised
  non-commodity rate, and flagged as estimated on the dashboard.
- Update `MODEL` in `invoice_extract.py` to whichever Claude model your key uses.
