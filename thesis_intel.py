"""Investment Thesis Intelligence — a structured, company-specific thesis.

Two layers, kept apart on purpose:

  Filed facts (computed here, every figure dated and sourced):
      financial strength, revenue model (segment mix from the 10-K),
      M.C.F.F. score with each gate's evidence, and quantitative conditions
      that would invalidate the thesis (tripwires set from today's numbers,
      plus the investor's own M.C.F.F. thesis checks).

  Analyst narrative (an AI draft, only when the investor asks for it):
      business overview, revenue model, competitive advantages, CEO and
      management, 5-, 10- and 20-year growth opportunities, major
      competitors, principal risks, reasons to own, invalidation conditions.
      The draft is researched with web search, every claim must carry a
      source the search returned, and claims without one are dropped. It is
      labelled AI DRAFT with its date, model and sources, and never changes a
      score, a gate or a valuation.

Nothing here invents a figure: a missing input is named as missing.
"""
from __future__ import annotations

from datetime import date
import json
import logging
import re

logger = logging.getLogger(__name__)

GATE_LABELS = {"moat": "Moat", "ceo": "CEO", "financials": "Financials", "future": "Future"}
SECTIONS = ("overview", "revenue_model", "advantages", "management", "growth_5y", "growth_10y", "growth_20y",
            "competitors", "risks", "reasons", "invalidation")
SECTION_LABELS = {"overview": "Business overview", "revenue_model": "Revenue model",
                  "advantages": "Competitive advantages", "management": "CEO and management",
                  "growth_5y": "5-year opportunities", "growth_10y": "10-year opportunities",
                  "growth_20y": "20-year opportunities", "competitors": "Major competitors",
                  "risks": "Principal risks", "reasons": "Reasons to own", "invalidation": "What would break the thesis"}
MAX_ITEMS = 6
MAX_TEXT = 420


def _num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def _money(v, symbol="$"):
    if v is None:
        return "—"
    a, s = abs(v), "-" if v < 0 else ""
    if a >= 1e9:
        return f"{s}{symbol}{a / 1e9:,.1f}B"
    if a >= 1e6:
        return f"{s}{symbol}{a / 1e6:,.0f}M"
    return f"{s}{symbol}{a:,.0f}"


def _pct(v, d=1):
    return "—" if v is None else f"{v * 100:.{d}f}%"


def _years(fund):
    rows = [r for r in (fund or {}).get("business_history") or [] if r.get("period_end")]
    return sorted(rows, key=lambda r: str(r["period_end"]), reverse=True)


def _two_declines(years):
    """Three adjacent annual observations are needed to prove two declines."""
    if len(years) < 3:
        return None
    try:
        dates = [date.fromisoformat(str(row["period_end"])[:10]) for row in years[:3]]
    except (KeyError, ValueError):
        return None
    revenue = [_num(row.get("revenue")) for row in years[:3]]
    if any(v is None or v < 0 for v in revenue) or any(
            not 330 <= (recent - older).days <= 400 for recent, older in zip(dates, dates[1:])):
        return None
    return revenue[0] < revenue[1] < revenue[2]


def financial_strength(fund):
    """Filed figures that say whether the business can fund itself."""
    fund = fund or {}
    provenance = {"currency": fund.get("currency"), "warning": fund.get("annual_warning"), "report": fund.get("annual_report"),
                  "pending": fund.get("pending_report")}
    years = _years(fund)
    if not years:
        return {**provenance, "available": False, "missing": ["annual filings"], "rows": []}
    y = years[0]
    prev = years[1] if len(years) > 1 else {}
    if prev:
        try:
            gap = (date.fromisoformat(y["period_end"]) - date.fromisoformat(prev["period_end"])).days
            if not 300 <= gap <= 400:
                prev = {}
        except (TypeError, ValueError):
            prev = {}
    rev, gp, oi, ni = (_num(y.get(k)) for k in ("revenue", "gross_profit", "operating_income", "net_income"))
    cfo, capex, sbc = _num(y.get("cfo")), _num(y.get("capex")), _num(y.get("sbc"))
    cash, debt = _num(y.get("cash")), _num(y.get("debt"))
    # A trailing or quarterly balance cannot fill a hole in an annual report.
    cap = {} if provenance["report"] or provenance["warning"] else (fund.get("capital") or {})
    equity = _num(y.get("equity", cap.get("equity")))
    fcf = cfo - abs(capex) if cfo is not None and capex is not None else None
    sh, sh0 = _num(y.get("diluted_shares")), _num(prev.get("diluted_shares"))
    share_change = sh / sh0 - 1 if sh and sh0 else None
    share_digits = 3 if share_change and abs(share_change) < .0005 else 1
    rev0 = _num(prev.get("revenue"))
    period = str(y.get("period_end"))[:10]

    def row(label, value, note=""):
        return {"label": label, "value": value, "note": note}
    def money(value):
        from fundamentals_engine import currency_symbol
        return _money(value, currency_symbol(fund.get("currency") or "USD"))

    rows = [
        row("Revenue", money(rev), f"{_pct(rev / rev0 - 1)} vs prior year" if rev and rev0 else ""),
        row("Gross margin", _pct(gp / rev) if gp is not None and rev else "—"),
        row("Operating margin", _pct(oi / rev) if oi is not None and rev else "—"),
        row("Net margin", _pct(ni / rev) if ni is not None and rev else "—"),
        row("Free cash flow", money(fcf), (f"{_pct(fcf / rev)} of revenue" if fcf is not None and rev else "")
            + (f" · stock pay {money(sbc)}" if sbc is not None else "")),
        row("Net cash (debt)", money(cash - debt) if cash is not None and debt is not None else "—",
            f"cash {money(cash)} · debt {money(debt)}" if cash is not None and debt is not None else ""),
        row("Debt / equity", f"{debt / equity:.2f}x" if debt is not None and equity and equity > 0 else "—"),
        row("Share count (1 yr)", _pct(share_change, share_digits),
            "dilution" if sh and sh0 and sh > sh0 else ("buybacks" if sh and sh0 and sh < sh0 else "")),
    ]
    flags = []
    if fcf is not None and fcf < 0:
        flags.append("Free cash flow is negative: the business needs outside funding or cash on hand.")
    if cash is not None and debt is not None and fcf and fcf > 0 and debt - cash > 3 * fcf:
        flags.append("Net debt is more than three years of free cash flow.")
    if sh and sh0 and round(sh / sh0 - 1, 6) > 0.03:
        flags.append(f"Share count grew {_pct(sh / sh0 - 1)} in a year — owners are being diluted.")
    return {**provenance, "available": True, "period": period, "rows": rows, "flags": flags,
            "source": f"SEC annual filing, fiscal year ending {period}",
            "metrics": {"two_declines": _two_declines(years),
                        "revenue_growth": rev / rev0 - 1 if rev and rev0 else None,
                        "gross_margin": gp / rev if gp is not None and rev else None,
                        "operating_margin": oi / rev if oi is not None and rev else None,
                        "fcf": fcf, "net_debt": debt - cash if cash is not None and debt is not None else None,
                        "dilution": sh / sh0 - 1 if sh and sh0 else None}}


def revenue_mix(segments):
    """Revenue by segment from the latest annual report, if it adds up."""
    for axis in ("Segments", "Products & services", "Geography"):
        for a in (segments or {}).get("axes") or []:
            if a.get("axis") == axis and a.get("years"):
                y = a["years"][0]
                return {"available": True, "axis": axis, "period": y.get("period_end"),
                        "rows": [{"name": m["name"], "value": _money(m["value"]), "share": f"{m['share']:.0%}",
                                  "yoy": f"{m['yoy']:+.0%}" if m.get("yoy") is not None else "—"}
                                 for m in y.get("members") or []],
                        "source": f"{(segments or {}).get('form') or '10-K'} filed {(segments or {}).get('filed') or '—'}"}
    return {"available": False, "note": (segments or {}).get("note") or "The annual report doesn't break revenue out."}


def mcff_summary(evaluation):
    gates = (evaluation or {}).get("gates") or {}
    rows, passed, known = [], 0, 0
    for g in ("moat", "ceo", "financials", "future"):
        e = gates.get(g) or {}
        ok = e.get("passed")
        known += ok is not None
        passed += ok is True
        evidence, risks = e.get("evidence") or e.get("detail") or "", e.get("risks") or ""
        if isinstance(evidence, list):
            # The Financials gate carries scored rows, not prose: summarise them.
            rows_ok = [r for r in evidence if isinstance(r, dict)]
            failing = [r.get("label") for r in rows_ok if r.get("passed") is False]
            evidence = (f"{e.get('coverage') or str(len(rows_ok)) + ' metrics scored'} from SEC filings · "
                        f"{len(rows_ok) - len(failing)} of {len(rows_ok)} checks pass"
                        + (f" (misses: {', '.join(str(x) for x in failing[:4])})" if failing else "") + ".")
            hard = [x for x in (e.get("risks") or []) if x not in (e.get("warnings") or [])]
            risks = "; ".join(hard) if hard else ""
            if e.get("note"):
                evidence += " " + e["note"]
        elif isinstance(risks, list):
            risks = "; ".join(str(x) for x in risks)
        rows.append({"gate": GATE_LABELS[g], "passed": ok, "score": e.get("score"),
                     "evidence": evidence,
                     "risks": risks, "sources": e.get("sources") or [],
                     "origin": e.get("origin") or ("filings" if g == "financials" else None)})
    return {"passed": passed, "known": known, "status": (evaluation or {}).get("status"), "rows": rows}


def tripwires(strength, user_checks=None):
    """Conditions that would invalidate the thesis, set from today's filed numbers.
    The investor's own M.C.F.F. thesis checks come first."""
    out = []
    for c in user_checks or []:
        rule = c.get("rule") or c.get("label")
        if rule:
            out.append({"text": rule, "origin": "Your M.C.F.F. thesis check",
                        "status": "breached" if c.get("ok") is False else ("holding" if c.get("ok") else "unchecked")})
    if (strength or {}).get("warning"):
        return out + [{"text": "Verify the annual figures before evaluating financial checks.",
                       "origin": "Annual filing", "status": "unchecked"}]
    m = (strength or {}).get("metrics") or {}
    if m.get("gross_margin") is not None:
        out.append({"text": f"Gross margin falls more than 5 points below the annual margin of {_pct(m['gross_margin'])} "
                            "for two straight years (pricing power eroding).", "origin": "From the annual filing",
                    "status": "watch"})
    if m.get("revenue_growth") is not None:
        out.append({"text": "Revenue declines for two consecutive fiscal years "
                            f"(latest change {_pct(m['revenue_growth'])}). Check for one-time causes.",
                    "origin": "Annual filings",
                    "status": ("unchecked" if m.get("two_declines") is None else
                               "breached" if m["two_declines"] else "watch")})
    if m.get("dilution") is not None:
        out.append({"text": f"Share count rises more than 3% a year (last year: {_pct(m['dilution'])}).",
                    "origin": "From the annual filing", "status": "breached" if round(m["dilution"], 6) > 0.03 else "watch"})
    if m.get("fcf") is not None:
        out.append({"text": "Annual free cash flow falls below zero. Review capital spending and guidance.",
                    "origin": "Annual filings", "status": "breached" if m["fcf"] < 0 else "watch"})
    return out


def facts(ticker, fund, *, segments=None, evaluation=None, user_checks=None):
    strength = financial_strength(fund)
    d = fund or {}
    return {"ticker": ticker, "company": d.get("company_name") or ticker, "sector": d.get("sector"),
            "industry": d.get("industry"), "strength": strength, "revenue_mix": revenue_mix(segments),
            "mcff": mcff_summary(evaluation), "tripwires": tripwires(strength, user_checks)}


# ── AI narrative draft ────────────────────────────────────────────────────

SYSTEM = (
    "You are a long-term equity research analyst writing an investment thesis for a 10-20 year holder. "
    "Use web search to read the company's latest 10-K, latest earnings release and proxy statement. "
    "Every item must be supported by a page you actually retrieved; put its URL in the item's sources. "
    "If you cannot support an item, leave it out — never guess figures, dates, names or market shares. "
    "Be specific to this company; no generic statements that would fit any business. Plain English.")

ITEM = {"type": "object", "properties": {"text": {"type": "string"},
                                         "sources": {"type": "array", "items": {"type": "string"}}},
        "required": ["text", "sources"]}
TOOL = {"name": "submit_thesis", "description": "Record the structured investment thesis.",
        "input_schema": {"type": "object", "properties": {s: {"type": "array", "items": ITEM} for s in SECTIONS},
                         "required": list(SECTIONS)}}


def prompt(f):
    s = f.get("strength") or {}
    lines = [f"Company: {f['company']} ({f['ticker']}). Sector: {f.get('sector') or 'unknown'}; "
             f"industry: {f.get('industry') or 'unknown'}."]
    if s.get("warning"):
        lines.append(s["warning"] + " Verify the annual report before making financial claims.")
    elif s.get("available"):
        lines.append(f"Filed figures (fiscal year ending {s['period']}): "
                     + "; ".join(f"{r['label']} {r['value']}" for r in s["rows"] if r["value"] != "—") + ".")
    mix = f.get("revenue_mix") or {}
    if mix.get("available"):
        lines.append("Revenue by " + mix["axis"].lower() + ": " + "; ".join(f"{r['name']} {r['share']}" for r in mix["rows"]) + ".")
    lines.append("Write each section as 1-6 short items (one or two sentences each), every item with sources: "
                 + ", ".join(f"{k} = {SECTION_LABELS[k]}" for k in SECTIONS) + ". "
                 "growth_5y/10y/20y are opportunities over each horizon; invalidation lists the specific, "
                 "observable conditions under which the thesis would be wrong. Then call submit_thesis once.")
    return "\n".join(lines)


_URL = re.compile(r"^https?://[^\s]+$")


def clean(raw, allowed_urls=None):
    """Keep only items with at least one source the web search actually returned."""
    allowed = {u.rstrip("/") for u in (allowed_urls or [])}
    out, dropped = {}, 0
    for k in SECTIONS:
        items = []
        for it in (raw or {}).get(k) or []:
            if not isinstance(it, dict):
                continue
            text = str(it.get("text") or "").strip()[:MAX_TEXT]
            srcs = [str(u).strip() for u in it.get("sources") or [] if _URL.match(str(u).strip())]
            if allowed:
                srcs = [u for u in srcs if u.rstrip("/") in allowed]
            if text and srcs:
                items.append({"text": text, "sources": srcs[:3]})
            elif text:
                dropped += 1
        out[k] = items[:MAX_ITEMS]
    return out, dropped


def search_urls(content):
    urls = []
    for b in content or []:
        if getattr(b, "type", "") == "web_search_tool_result":
            for r in getattr(b, "content", None) or []:
                u = getattr(r, "url", None)
                if u:
                    urls.append(u)
    return urls


def run(client, model, f, searches=4):
    """One researched draft. Returns {ok, sections, sources, dropped, cost, model}."""
    import mcff_research
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": searches}, TOOL]
    user = {"role": "user", "content": prompt(f)}
    resp = client.messages.create(model=model, max_tokens=4000, system=SYSTEM, tools=tools, messages=[user])
    content = list(resp.content or [])
    spent = mcff_research.cost(model, getattr(resp, "usage", None))
    for _ in range(2):
        if getattr(resp, "stop_reason", None) != "pause_turn":
            break
        resp = client.messages.create(model=model, max_tokens=4000, system=SYSTEM, tools=tools,
                                      messages=[user, {"role": "assistant", "content": content}])
        content += list(resp.content or [])
        spent += mcff_research.cost(model, getattr(resp, "usage", None))
    urls = search_urls(content)
    raw = next((b.input for b in content if getattr(b, "type", "") == "tool_use"
                and getattr(b, "name", "") == "submit_thesis" and isinstance(getattr(b, "input", None), dict)), None)
    if raw is None:
        notes = mcff_research._text(content)[:12000]
        raw, fix = mcff_research.tool_call(client, model, SYSTEM,
                                           f"Research notes on {f['ticker']}:\n\n{notes}\n\nRecord them as the thesis. "
                                           "Keep the source URLs exactly as they appear.", TOOL)
        spent += mcff_research.cost(model, getattr(fix, "usage", None))
    if not isinstance(raw, dict):
        return {"ok": False, "error": "The AI didn't return a readable thesis.", "cost": round(spent, 4)}
    sections, dropped = clean(raw, urls)
    if not any(sections.values()):
        return {"ok": False, "error": "No sourced findings came back — try again or use Deep.", "cost": round(spent, 4)}
    return {"ok": True, "sections": sections, "sources": sorted(set(urls))[:20], "dropped": dropped,
            "cost": round(spent, 4), "model": model}


def to_json(x):
    return json.dumps(x, default=str)
