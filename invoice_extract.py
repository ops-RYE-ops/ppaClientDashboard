"""
invoice_extract.py — read a supplier electricity invoice with Claude.

Invoices are non-standard, so we let the model do the *reading* — but only the
reading. It returns values against a FIXED schema (verbatim, null where absent,
never invented). All arithmetic happens later in compute.py.

Token efficiency: we send the invoice's *text* rather than the PDF image, which
is far cheaper (a whole bill is ~1-2k tokens vs several thousand as an image),
so a client's invoices go through in one run without tripping rate limits. We
send the FULL text (rates can appear on later pages for some suppliers — never
assume they're near the front), capped only to bound a pathological long PDF.
If a bill is a scan with no text layer, we fall back to sending the PDF pages,
and rate-limit errors are retried with backoff.
"""

import base64
import io
import json
import re
import time

import anthropic

try:
    import pypdf
except ImportError:                     # pragma: no cover
    pypdf = None

# Haiku: cheaper and a higher tokens-per-minute limit than Sonnet, and plenty
# accurate for structured invoice reading. Override in the app sidebar if needed.
MODEL = "claude-haiku-4-5-20251001"

MAX_TEXT_CHARS = 20000    # ~5k tokens; a bound for pathological long PDFs, not a page cap
MAX_PDF_PAGES = 8         # only used for the scan fallback (no text layer)

FIELDS = [
    "mpan", "supplier", "tariff_name", "period_start", "period_end", "days",
    "day_kwh", "day_rate_p", "night_kwh", "night_rate_p",
    "single_kwh", "single_rate_p",
    "standing_p_day", "capacity_kva", "capacity_rate_p_kva_day",
    "ccl_p_kwh", "total_consumption_kwh", "total_excl_vat_gbp",
]

# Fields that must be numbers. The model sometimes returns "19.74p" or "£16,813.42"
# as strings; we coerce these to floats so nothing downstream mis-handles them.
NUMERIC_FIELDS = [
    "days", "day_kwh", "day_rate_p", "night_kwh", "night_rate_p",
    "single_kwh", "single_rate_p", "standing_p_day", "capacity_kva",
    "capacity_rate_p_kva_day", "ccl_p_kwh", "total_consumption_kwh", "total_excl_vat_gbp",
]

SYSTEM = (
    "You are an assistant that extracts data from UK commercial electricity "
    "invoices. Extract values EXACTLY as printed. Do not calculate, infer or "
    "invent anything. If a field is not present, return null for it. Rates are "
    "in pence (p/kWh or p/day); amounts in GBP. Return ONLY a JSON object."
)

PROMPT = (
    "Extract these fields as a single JSON object (use null if absent):\n"
    + json.dumps(FIELDS)
    + "\n\nNotes:\n"
    "- Return every numeric field as a plain JSON number, no units or currency "
    "symbols (19.74, not \"19.74p\").\n"
    "- mpan: the 13-digit supply number (the bottom row of the S-number block).\n"
    "- The unit rates may appear anywhere in the invoice, including later pages — "
    "read the whole thing.\n"
    "- day/night: if the bill has a single unit rate, put it in single_kwh / "
    "single_rate_p and leave day/night null.\n"
    "- standing_p_day: the fixed standing charge in pence per day.\n"
    "- capacity_kva / capacity_rate_p_kva_day: agreed capacity and its p/kVA/day rate.\n"
    "- total_excl_vat_gbp: 'Charges excluding VAT'.\n"
    "Return JSON only, no prose."
)


def _to_number(v):
    """Best-effort convert a value to float. '19.74p' -> 19.74, '£16,813.42' ->
    16813.42, 19.74 -> 19.74, None/'' -> None. Never raises."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^0-9.\-]", "", str(v))
    if s in ("", "-", ".", "-.", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _invoice_text(pdf_bytes):
    """Full text of every page (rates can be anywhere), capped for safety."""
    if pypdf is None:
        return ""
    try:
        r = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        text = "\n".join((p.extract_text() or "") for p in r.pages).strip()
        return text[:MAX_TEXT_CHARS]
    except Exception:
        return ""


def _trimmed_pdf(pdf_bytes, max_pages=MAX_PDF_PAGES):
    """Scan fallback: trim to the first N pages so images don't blow the budget."""
    if pypdf is None:
        return pdf_bytes
    try:
        r = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        if len(r.pages) <= max_pages:
            return pdf_bytes
        w = pypdf.PdfWriter()
        for p in r.pages[:max_pages]:
            w.add_page(p)
        buf = io.BytesIO()
        w.write(buf)
        return buf.getvalue()
    except Exception:
        return pdf_bytes


def _call(client, model, content, retries=4):
    """messages.create with backoff on rate-limit / transient errors."""
    for attempt in range(retries):
        try:
            return client.messages.create(model=model, max_tokens=1500,
                                          system=SYSTEM,
                                          messages=[{"role": "user", "content": content}])
        except (anthropic.RateLimitError, anthropic.APIStatusError):
            if attempt == retries - 1:
                raise
            time.sleep(20 * (attempt + 1))      # 20s, 40s, 60s


def _plausible(inv):
    """Cheap sanity checks. inv values are already coerced to numbers, but the
    range test stays defensive so a stray string can never crash the app."""
    w = []

    def rng(k, lo, hi, unit=""):
        v = _to_number(inv.get(k))
        if v is None:
            return
        if not (lo <= v <= hi):
            w.append(f"{k}={v}{unit} outside expected {lo}-{hi}{unit}")

    rng("day_rate_p", 3, 60, "p"); rng("night_rate_p", 3, 60, "p")
    rng("single_rate_p", 3, 60, "p")
    rng("standing_p_day", 0, 100000, "p")
    rng("ccl_p_kwh", 0, 3, "p")
    if not inv.get("mpan"):
        w.append("no MPAN found — this row won't match a site")
    if inv.get("day_rate_p") is None and inv.get("single_rate_p") is None:
        w.append("no unit rate found — check the invoice / raise MAX_TEXT_CHARS")
    return w


def extract_invoice(pdf_bytes, api_key, model=MODEL, filename=""):
    """Send one invoice to Claude (as text where possible), return (data, warnings)."""
    client = anthropic.Anthropic(api_key=api_key)

    text = _invoice_text(pdf_bytes)
    if len(text) >= 200:                                   # has a real text layer
        content = [{"type": "text", "text": PROMPT + "\n\nINVOICE TEXT:\n" + text}]
    else:                                                   # scan — send trimmed PDF
        b64 = base64.standard_b64encode(_trimmed_pdf(pdf_bytes)).decode("ascii")
        content = [
            {"type": "document",
             "source": {"type": "base64", "media_type": "application/pdf", "data": b64}},
            {"type": "text", "text": PROMPT},
        ]

    msg = _call(client, model, content)
    out = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    m = re.search(r"\{.*\}", out, re.S)
    if not m:
        return {"_source": filename, "_error": "no JSON returned"}, ["model returned no JSON"]
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError as e:
        return {"_source": filename, "_error": str(e)}, [f"bad JSON: {e}"]

    data = {k: data.get(k) for k in FIELDS}
    # coerce numeric fields ("19.74p" -> 19.74) so validation and compute are safe
    for k in NUMERIC_FIELDS:
        data[k] = _to_number(data.get(k))
    if data.get("mpan") is not None:
        data["mpan"] = re.sub(r"\D", "", str(data["mpan"]))
    data["_source"] = filename
    return data, _plausible(data)
