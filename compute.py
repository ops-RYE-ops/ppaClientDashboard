"""
compute.py — deterministic maths for the client dashboard.

The LLM is used ONLY to read invoices (see invoice_extract.py). Every number
that ends up in front of a client is computed here, in plain Python, so nothing
is ever invented. Mirrors the modeller's philosophy: extract with AI, calculate
with code.
"""

import statistics

CCL_NOTE = "CCL and VAT are excluded from both sides (CCL is a tax payable under any supplier; VAT is recoverable)."


def _num(v, default=None):
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _split_name(site_name):
    """'Albert's Schloss - Manchester' -> ('Albert's Schloss', 'Manchester')."""
    s = str(site_name or "").strip()
    if " - " in s:
        a, b = s.split(" - ", 1)
        return a.strip(), b.strip()
    return s, ""


def parse_portfolio(df):
    """Map the modeller's portfolio_comparison.csv into the dashboard schema."""
    rows = []
    for _, r in df.iterrows():
        name, city = _split_name(r.get("site_name"))
        note = str(r.get("profile", "") or "")
        short = note.split(" — ")[0].strip() if note else ""
        rows.append({
            "org": str(r.get("organisation", "") or "").strip(),
            "id": str(r.get("site_id", "") or "").strip(),
            "name": name, "city": city,
            "dno": str(r.get("dno", "") or "").strip(),
            "llfc": str(r.get("llfc", "") or "").strip(),
            "tariff": str(r.get("tariff", "") or "").strip(),
            "days": int(_num(r.get("days"), 0) or 0),
            "eac": _num(r.get("eac_kWh"), 0),
            "unit": _num(r.get("est_unit_p_kWh"), 0),
            # Modeller emits `est_annual_cost_gbp`; keep the old `est_annual_cost_£`
            # header as a fallback so pre-rename exports still parse.
            "annual": _num(r.get("est_annual_cost_gbp", r.get("est_annual_cost_£")), 0),
            "r": _num(r.get("red_%"), 0), "a": _num(r.get("amber_%"), 0), "g": _num(r.get("green_%"), 0),
            "fixed": _num(r.get("fixed_Flat"), 0),
            "twoPeak": _num(r.get("two_Peak"), 0), "twoOff": _num(r.get("two_Off"), 0),
            "triR": _num(r.get("tri_Red"), 0), "triA": _num(r.get("tri_Amber"), 0), "triG": _num(r.get("tri_Green"), 0),
            "profile": short,
        })
    return rows


def derive_commodity(portfolio):
    """Commodity block = est_unit - fixed_Flat (verified constant). Falls back to 7.5."""
    diffs = [p["unit"] - p["fixed"] for p in portfolio if p["unit"] and p["fixed"]]
    return round(statistics.median(diffs), 3) if diffs else 7.5


def merge_invoices(rows):
    """Combine several invoices for the SAME site into one. Sums the kWh (so the
    day/night split reflects all the months we have, not just one), and takes the
    median of each fixed rate (robust to a single mis-read). Rates are contract
    values that don't change month to month, so the median just confirms them."""
    if not rows:
        return {}
    if len(rows) == 1:
        return rows[0]

    def total(key):
        return sum((_num(r.get(key), 0) or 0) for r in rows)

    def median(key):
        vals = [_num(r.get(key)) for r in rows]
        vals = [v for v in vals if v is not None]
        return statistics.median(vals) if vals else None

    out = dict(rows[0])
    for k in ("day_kwh", "night_kwh", "single_kwh", "total_consumption_kwh"):
        out[k] = total(k)
    for k in ("day_rate_p", "night_rate_p", "single_rate_p", "standing_p_day",
              "capacity_kva", "capacity_rate_p_kva_day", "ccl_p_kwh"):
        out[k] = median(k)
    out["_n_invoices"] = len(rows)
    return out


def _current_annual(inv, eac):
    """Annualise a supplier invoice onto the given EAC, excl VAT & CCL.
    Handles day/night or single-rate. Returns (annual_gbp, allin_p_kwh)."""
    day_k = _num(inv.get("day_kwh"), 0) or 0
    night_k = _num(inv.get("night_kwh"), 0) or 0
    single_k = _num(inv.get("single_kwh"), 0) or 0
    day_r = _num(inv.get("day_rate_p"))
    night_r = _num(inv.get("night_rate_p"))
    single_r = _num(inv.get("single_rate_p"))

    if single_k and single_r is not None:
        energy = eac * single_r / 100.0
    else:
        tot = day_k + night_k
        dayf = (day_k / tot) if tot else 1.0
        nightf = 1.0 - dayf
        energy = eac * (dayf * (day_r or 0) + nightf * (night_r or 0)) / 100.0

    standing = (_num(inv.get("standing_p_day"), 0) or 0) / 100.0 * 365
    cap = (_num(inv.get("capacity_rate_p_kva_day"), 0) or 0) * (_num(inv.get("capacity_kva"), 0) or 0) / 100.0 * 365
    annual = energy + standing + cap          # excl VAT & CCL
    allin = annual * 100.0 / eac if eac else 0
    return annual, allin


def build_savings(portfolio, invoices_by_mpan, commodity):
    """Actual invoice where we have one; standardised incumbent non-comm
    (EAC-weighted from the invoiced sites) where we don't. [] if no invoices."""
    actual = []
    for p in portfolio:
        inv = invoices_by_mpan.get(p["id"])
        if not inv:
            continue
        annual, allin = _current_annual(inv, p["eac"])
        actual.append((p, inv, annual, allin))

    if not actual:
        return []

    tot_eac = sum(p["eac"] for p, *_ in actual)
    std_noncomm = sum(p["eac"] * (allin - commodity) for p, _i, _a, allin in actual) / tot_eac
    std_allin = commodity + std_noncomm

    def _fmt_pday(p_day):
        return f"£{p_day/100:.2f}/day"

    rows = []
    for p in portfolio:
        inv = invoices_by_mpan.get(p["id"])
        if inv:
            annual, allin = _current_annual(inv, p["eac"])
            day_k = _num(inv.get("day_kwh"), 0) or 0
            night_k = _num(inv.get("night_kwh"), 0) or 0
            tot = day_k + night_k
            dayp = f"{_num(inv.get('day_rate_p'),0):.2f}p"
            nightp = f"{_num(inv.get('night_rate_p'),0):.2f}p"
            cap_kva = _num(inv.get("capacity_kva"), 0) or 0
            cap_r = _num(inv.get("capacity_rate_p_kva_day"), 0) or 0
            rows.append({
                "name": (p["name"] + " · " + p["city"]).strip(" ·"),
                "mpan": p["id"], "eac": p["eac"], "ours": p["annual"], "inc": round(annual),
                "curP": round(allin, 2), "ourP": p["unit"], "basis": "actual",
                "day": f"{dayp} · {round(day_k/tot*100) if tot else 100}%",
                "night": f"{nightp} · {round(night_k/tot*100) if tot else 0}%",
                "stand": _fmt_pday(_num(inv.get("standing_p_day"), 0) or 0),
                "cap": f"{cap_kva:g} kVA @ {cap_r:g}p/kVA/day",
            })
        else:
            inc = round(p["eac"] * std_allin / 100.0)
            rows.append({
                "name": (p["name"] + " · " + p["city"]).strip(" ·"),
                "mpan": p["id"], "eac": p["eac"], "ours": p["annual"], "inc": inc,
                "curP": round(std_allin, 2), "ourP": p["unit"], "basis": "estimated",
            })
    return rows


def parse_profiles(df):
    """portfolio_profiles.csv -> {site_id: [{slot, hhmm, kwh, band} x48]} sorted by slot."""
    if df is None:
        return {}
    prof = {}
    for _, r in df.iterrows():
        sid = str(r.get("site_id", "") or "").strip()
        if not sid or sid.lower() == "nan":
            continue
        prof.setdefault(sid, []).append({
            "slot": int(_num(r.get("slot"), 0) or 0),
            "hhmm": str(r.get("hhmm", "")),
            "kwh": _num(r.get("avg_weekday_kwh"), 0) or 0,
            "band": str(r.get("band", "") or "Green"),
        })
    for sid in prof:
        prof[sid].sort(key=lambda x: x["slot"])
    return prof


def build_rye_data(client, df_portfolio, invoices_by_mpan, market, df_profiles=None):
    """Assemble the full data object injected into the dashboard template."""
    portfolio = parse_portfolio(df_portfolio)
    commodity = derive_commodity(portfolio)
    savings = build_savings(portfolio, invoices_by_mpan or {}, commodity)
    return {
        "client": client,
        "commodity": commodity,
        "portfolio": portfolio,
        "savings": savings,
        "market": market,
        "profiles": parse_profiles(df_profiles),
    }
