"""Check the numbers an AI draft states against the filed figures.

The AI writes prose ("ROIC has ranged 30-44%", "revenue compounded 10.2%/yr").
This reads each such number and compares it with what the filings data holds,
so a conflict is visible before anyone confirms the draft. It never edits the
draft and never marks a claim verified: "matches the filing data" only says the
number agrees with figures already on the page, "differs" says it does not, and
"not checked" says there is nothing filed to compare it with.
"""
from __future__ import annotations

import re

MARGIN_TOL = 1.5      # percentage points around the filed range
LATEST_TOL = 1.5
GROWTH_TOL = 1.0
SHARE_TOL = 0.7

_GROWTH_WORDS = re.compile(r"compound|grew|growth|cagr|/yr|per year|annually|a year|increase")
_NUM = r"(-?\d+(?:\.\d+)?)"
_RANGE = re.compile(_NUM + r"\s*%?\s*(?:–|—|-|to)\s*" + _NUM + r"\s*%")
_ONE = re.compile(_NUM + r"\s*%")

# keyword -> metric. First match in a sentence wins; order matters.
_KEYS = (
    ("gross margin", "gross_margin"),
    ("operating margin", "operating_margin"),
    ("net margin", "net_margin"),
    ("roic", "roic"),
    ("return on invested capital", "roic"),
    ("roe", "roe"),
    ("return on equity", "roe"),
    ("share count", "shares"),
    ("diluted share", "shares"),
    ("revenue", "revenue_growth"),
)
LABELS = {"gross_margin": "Gross margin", "operating_margin": "Operating margin", "net_margin": "Net margin",
          "roic": "ROIC", "roe": "ROE", "shares": "Share count change", "revenue_growth": "Revenue growth per year"}


def _num(x):
    try:
        v = float(str(x).replace("%", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return v


def _pct(a, b):
    return None if a is None or b in (None, 0) else a / b * 100


def facts(fund) -> dict:
    """Filed figures by metric: {"series": [pct, ...] newest first, "latest": pct | None}."""
    out: dict = {}
    rows = sorted([r for r in (fund or {}).get("business_history") or [] if isinstance(r, dict) and r.get("period_end")],
                  key=lambda r: r["period_end"], reverse=True)

    def series(num, den="revenue"):
        vals = [_pct(_num(r.get(num)), _num(r.get(den))) for r in rows[:6]]
        return [round(v, 2) for v in vals if v is not None]

    for key, num in (("gross_margin", "gross_profit"), ("operating_margin", "operating_income"),
                     ("net_margin", "net_income")):
        s = series(num)
        if s:
            out[key] = {"series": s, "latest": s[0]}
    rev = [(_num(r.get("revenue"))) for r in rows]
    growth = {}
    for n in (3, 4, 5):
        if len(rev) > n and rev[0] and rev[n] and rev[0] > 0 and rev[n] > 0:
            growth[n] = ((rev[0] / rev[n]) ** (1 / n) - 1) * 100
    if growth:
        out["revenue_growth"] = {"by_years": growth}
    sh = [(_num(r.get("diluted_shares"))) for r in rows]
    change = {}
    for n in (3, 4, 5):
        if len(sh) > n and sh[0] and sh[n]:
            change[n] = (sh[0] / sh[n] - 1) * 100
    if change:
        out["shares"] = {"by_years": change}
    ratios = {r.get("key"): r for s in (fund or {}).get("sections") or [] for r in s.get("rows") or []
              if isinstance(r, dict)}
    for key in ("roic", "roe"):
        v = _num((ratios.get(key) or {}).get("value"))
        if v is not None:
            out[key] = {"series": [v], "latest": v}
    return out


def claims(text) -> list[dict]:
    """Percent claims tied to a metric word in the same sentence."""
    out = []
    for sentence in re.split(r"(?<=[.;])\s+|\n+", str(text or "")):
        low = sentence.lower()
        metric = next((m for k, m in _KEYS if re.search(r"\b" + re.escape(k) + r"\b", low)), None)
        if not metric:
            continue
        # "revenue" alone also appears in customer-concentration and segment sentences.
        if metric == "revenue_growth" and not _GROWTH_WORDS.search(low):
            continue
        span = _RANGE.search(sentence)
        if span:
            a, b = float(span.group(1)), float(span.group(2))
            out.append({"metric": metric, "low": min(a, b), "high": max(a, b), "text": span.group(0).strip(),
                        "sentence": sentence.strip()})
            continue
        one = _ONE.search(sentence)
        if one:
            v = float(one.group(1))
            out.append({"metric": metric, "low": v, "high": v, "text": one.group(0).strip(),
                        "sentence": sentence.strip()})
    return out


def _verdict(claim, fact) -> dict:
    m, lo, hi = claim["metric"], claim["low"], claim["high"]
    base = {"metric": LABELS[m], "claim": claim["text"], "sentence": claim["sentence"]}
    if not fact:
        return {**base, "status": "not_checked", "detail": "No filed figure to compare with."}
    if "by_years" in fact:
        tol = GROWTH_TOL if m == "revenue_growth" else SHARE_TOL
        got = fact["by_years"]
        if m == "shares":      # "declined 3.1%" means -3.1
            decl = re.search(r"declin|fell|shrank|reduc|lower|down|buyback", claim["sentence"].lower())
            lo, hi = (-abs(lo), -abs(hi)) if decl else (lo, hi)
            lo, hi = min(lo, hi), max(lo, hi)
        ok = any(lo - tol <= v <= hi + tol for v in got.values())
        shown = ", ".join(f"{v:+.1f}% over {n}y" for n, v in sorted(got.items()))
        return {**base, "status": "matches" if ok else "differs", "detail": f"Filed figures: {shown}."}
    tol = MARGIN_TOL if fact["series"] and len(fact["series"]) > 1 else LATEST_TOL
    s = fact["series"]
    span_lo, span_hi = min(s), max(s)
    if lo == hi:
        ok = span_lo - tol <= lo <= span_hi + tol
    elif len(s) > 1:
        ok = lo >= span_lo - tol and hi <= span_hi + tol and hi >= span_lo - tol and lo <= span_hi + tol
    else:
        ok = lo - tol <= s[0] <= hi + tol
    detail = (f"Filed range {span_lo:.1f}% to {span_hi:.1f}% over {len(s)} years." if len(s) > 1
              else f"Latest filed figure {s[0]:.1f}%.")
    return {**base, "status": "matches" if ok else "differs", "detail": detail}


def _stated_differently(a, b) -> bool:
    ra, rb = a["low"] != a["high"], b["low"] != b["high"]
    if ra == rb:
        return abs(a["low"] - b["low"]) > MARGIN_TOL or abs(a["high"] - b["high"]) > MARGIN_TOL
    point, span = (b, a) if ra else (a, b)
    return not span["low"] - MARGIN_TOL <= point["low"] <= span["high"] + MARGIN_TOL


def check(drafts: dict, fund) -> dict:
    """{gate: {"claims": [verdicts], "conflicts": [..]}} for {gate: text}."""
    f = facts(fund)
    per = {g: [_verdict(c, f.get(c["metric"])) | {"_c": c} for c in claims(t)] for g, t in (drafts or {}).items()}
    out = {}
    for g, rows in per.items():
        out[g] = {"claims": [{k: v for k, v in r.items() if k != "_c"} for r in rows], "conflicts": []}
    # The same metric stated differently by two gates.
    seen: dict = {}
    for g, rows in per.items():
        for r in rows:
            c = r["_c"]
            if c["metric"] in ("revenue_growth", "shares"):
                continue
            for og, oc in seen.get(c["metric"], []):
                if og != g and _stated_differently(c, oc):
                    out[g]["conflicts"].append(
                        f"{LABELS[c['metric']]}: this draft says {c['text']}, the {og} draft says {oc['text']}. "
                        "They cannot both be right; check the filing.")
            seen.setdefault(c["metric"], []).append((g, c))
    return out
