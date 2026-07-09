"""
invoice_extract.py — read a supplier electricity invoice with Claude.

Invoices are non-standard, so we let the model do the *reading* — but only the
reading. It returns values against a FIXED schema (verbatim, null where absent,
never invented). All arithmetic happens later in compute.py.

Returns a dict per invoice plus a list of validation warnings so obvious
mis-reads surface loudly for the human review step.
"""

import base64
import json
import re

import anthropic

# Adjust to whichever model your key has access to. Sonnet is a good
# accuracy/cost balance for document extraction; Haiku is cheaper.
MODEL = "claude-sonnet-5"

FIELDS = [
    "mpan", "supplier", "tariff_name", "period_start", "period_end", "days",
    "day_kwh", "day_rate_p", "night_kwh", "night_rate_p",
    "single_kwh", "single_rate_p",
    "standing_p_day", "capacity_kva", "capacity_rate_p_kva_day",
    "ccl_p_kwh", "total_consumption_kwh", "total_excl_vat_gbp",
]

SYSTEM = (
    "You are an assistant that extracts data from UK commercial electricity "
    "invoices. Extract values EXACTLY as printed. Do not calculate, infer or "
    "invent anything. If a field is not present, return null for it. Rates are "
    "in pence (p/kWh or p/day); amounts in GBP. Return ONLY a JSON object."
)

PROMPT = (
    "Extract these fields as a single JSON object (use null if absent):\n"
    + json.dumps(FIELDS, indent=0)
    + "\n\nNotes:\n"
    "- mpan: the 13-digit supply number (the bottom row of the S-number block).\n"
    "- day/night: if the bill has a single unit rate, put it in single_kwh / "
    "single_rate_p and leave day/night null.\n"
    "- standing_p_day: the fixed standing charge in pence per day.\n"
    "- capacity_kva / capacity_rate_p_kva_day: agreed capacity and its p/kVA/day rate.\n"
    "- total_excl_vat_gbp: 'Charges excluding VAT'.\n"
    "Return JSON only, no prose."
)


def _plausible(inv):
    """Cheap sanity checks — flag values that look like mis-reads."""
    w = []
    def rng(k, lo, hi, unit=""):
        v = inv.get(k)
        if v is not None and not (lo <= v <= hi):
            w.append(f"{k}={v}{unit} outside expected {lo}-{hi}{unit}")
    rng("day_rate_p", 3, 60, "p"); rng("night_rate_p", 3, 60, "p")
    rng("single_rate_p", 3, 60, "p")
    rng("standing_p_day", 0, 100000, "p")
    rng("ccl_p_kwh", 0, 3, "p")
    if not inv.get("mpan"):
        w.append("no MPAN found — this row won't match a site")
    return w


def extract_invoice(pdf_bytes, api_key, model=MODEL, filename=""):
    """Send one invoice PDF to Claude, return (data_dict, warnings)."""
    client = anthropic.Anthropic(api_key=api_key)
    b64 = base64.standard_b64encode(pdf_bytes).decode("ascii")
    msg = client.messages.create(
        model=model, max_tokens=1500, system=SYSTEM,
        messages=[{"role": "user", "content": [
            {"type": "document",
             "source": {"type": "base64", "media_type": "application/pdf", "data": b64}},
            {"type": "text", "text": PROMPT},
        ]}],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    m = re.search(r"\{.*\}", text, re.S)          # strip any stray prose/fences
    if not m:
        return {"_source": filename, "_error": "no JSON returned"}, ["model returned no JSON"]
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return {"_source": filename, "_error": str(e)}, [f"bad JSON: {e}"]

    data = {k: data.get(k) for k in FIELDS}       # keep only known fields
    if data.get("mpan") is not None:
        data["mpan"] = re.sub(r"\D", "", str(data["mpan"]))   # digits only
    data["_source"] = filename
    return data, _plausible(data)
