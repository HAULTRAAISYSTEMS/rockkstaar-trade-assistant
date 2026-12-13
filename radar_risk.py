"""Radar dilution and risk intelligence: what could put new shares on the
market or make a move untradable, with the SEC filing behind each flag.

Sources (all free, SEC EDGAR plus Radar's own quote data):
  filing index    424B prospectuses, S-3/F-3 shelves, S-1/F-1 registrations,
                  EFFECT notices, 8-K items 3.01 (listing deficiency),
                  3.02 (unregistered equity sale) and 5.03 (charter change,
                  often a reverse split), NT 10-K/10-Q late-filing notices
  prospectus text a recent 424B5 that sets up an at-the-market program
  XBRL facts      warrants outstanding, convertible notes / debt
  latest 10-K/Q   "substantial doubt ... going concern" language
  news stream     reverse-split, offering and going-concern stories
  quote data      excessive spreads, low dollar volume, pump-and-dump pattern

Each item says whether dilution is CONFIRMED (shares were issued or an
offering priced) or POTENTIAL (the company has the means to sell). A failed
or partial check is reported as unknown — missing information is never
treated as low risk.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date

logger = logging.getLogger(__name__)

TTL = 6 * 3600
DOC_BYTES = 3_000_000
_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()

SHELF = {"S-3", "S-3/A", "S-3ASR", "F-3", "F-3/A", "F-3ASR"}
REG = {"S-1", "S-1/A", "F-1", "F-1/A"}
PROSPECTUS = re.compile(r"^424B[1-8]$")
_ATM = re.compile(r"at[- ]the[- ]market|equity distribution agreement|sales agreement|controlled equity offering", re.I)
_GOING = re.compile(r"substantial doubt (about|regarding|as to) (the company['’]s|our|its) ability to continue as a going concern", re.I)


def _age(filed: str, today: date) -> int | None:
    try:
        return (today - date.fromisoformat(filed[:10])).days
    except (TypeError, ValueError):
        return None


def from_index(rows: list[dict], *, cik: str, today: date) -> list[dict]:
    """Flags from SEC's filing index (form types and 8-K item numbers)."""
    import filing_signals
    out = []
    for r in rows:
        age = _age(r.get("filed") or "", today)
        if age is None or age < 0:
            continue
        form = (r.get("form") or "").upper()
        items = {x.strip() for x in str(r.get("items") or "").split(",") if x.strip()}
        url = filing_signals._filing_url(cik, r.get("accn", ""), r.get("doc", "")) if cik else ""

        def add(kind, level, dilution, why):
            out.append({"kind": kind, "level": level, "dilution": dilution, "why": why, "form": r.get("form"),
                        "filed": r.get("filed"), "days_ago": age, "url": url, "doc": r.get("doc"), "accn": r.get("accn")})
        if PROSPECTUS.match(form) and age <= 30:
            add("prospectus", "danger", "confirmed", "Prospectus filed — an offering has likely priced")
        elif PROSPECTUS.match(form) and form == "424B5" and age <= 365:
            add("prospectus_supplement", "watch", "potential", "Prospectus supplement under a shelf (could be an ATM program)")
        elif form in SHELF and age <= 3 * 365:
            add("shelf", "watch", "potential", "Shelf registration — the company can sell new shares")
        elif form in REG and age <= 180:
            add("registration", "watch", "potential", "Registration to sell shares")
        elif form == "EFFECT" and age <= 90:
            add("effective", "danger", "potential", "Registration declared effective — registered shares can be sold now")
        elif form in ("NT 10-K", "NT 10-Q", "NT 20-F") and age <= 180:
            add("late_filing", "watch", None, "Late-filing notice — periodic report not filed on time")
        if form.startswith("8-K"):
            if "3.02" in items and age <= 90:
                add("unregistered_sale", "danger", "confirmed", "8-K Item 3.02 — unregistered sale of equity (shares or warrants issued)")
            if "3.01" in items and age <= 365:
                add("delisting", "danger", None, "8-K Item 3.01 — exchange listing deficiency / delisting notice")
            if "5.03" in items and age <= 90:
                add("charter", "watch", None, "8-K Item 5.03 — charter amended (often a reverse split; open the filing to confirm)")
    out.sort(key=lambda x: x["filed"] or "", reverse=True)
    return out


def market_risks(row: dict | None) -> list[dict]:
    """Flags from Radar's own quote data for this stock."""
    if not row:
        return []
    out = []
    st = row.get("spread_state")
    if st in ("wide", "unreliable"):
        out.append({"kind": "spread", "level": "danger" if st == "unreliable" else "watch",
                    "why": f"Excessive bid-ask spread ({row.get('spread_pct'):.2f}%)" if row.get("spread_pct") is not None
                    else "Excessive bid-ask spread"})
    avg, price = row.get("avg10_volume"), row.get("price")
    if avg and price and avg * price < 1_000_000:
        out.append({"kind": "liquidity", "level": "watch",
                    "why": f"Low liquidity: about ${avg * price:,.0f} traded on an average day"})
    cat = row.get("catalyst") or {}
    no_news = not cat.get("headline")
    fl = (row.get("float_info") or {}).get("float") or (row.get("float_info") or {}).get("outstanding")
    if (row.get("gain_pct") or 0) >= 100 and no_news:
        out.append({"kind": "pump", "level": "danger",
                    "why": "Pump-and-dump pattern (heuristic): up 100%+ with no company news found"})
    elif fl and fl < 2e6 and (row.get("rvol") or 0) >= 50 and no_news:
        out.append({"kind": "pump", "level": "watch",
                    "why": "Pump-and-dump pattern (heuristic): tiny float, extreme volume, no company news"})
    return out


def news_risks(sym: str, stories: list[dict] | None = None) -> list[dict]:
    """Offering, reverse-split and going-concern stories from the news stream (7 days)."""
    if stories is None:
        try:
            import radar_news
            stories = radar_news.recent(24 * 7, symbol=sym, limit=40)
        except Exception as exc:
            logger.debug("risk news %s: %s", sym, exc)
            return []
    out = []
    for s in stories:
        a = s.get("analysis") or {}
        cat = a.get("category")
        if cat == "offering":
            out.append({"kind": "offering_news", "level": "danger", "dilution": a.get("dilution") or "potential",
                        "why": s["headline"][:160], "url": s.get("url"), "filed": (s.get("published_at") or "")[:10]})
        elif cat == "reverse_split":
            out.append({"kind": "reverse_split", "level": "watch", "dilution": None,
                        "why": s["headline"][:160], "url": s.get("url"), "filed": (s.get("published_at") or "")[:10]})
        elif cat == "going_concern":
            out.append({"kind": "going_concern_news", "level": "danger", "dilution": None,
                        "why": s["headline"][:160], "url": s.get("url"), "filed": (s.get("published_at") or "")[:10]})
    return out


def _latest_fact(facts: dict, tags: list[str]) -> tuple[float | None, str | None]:
    best = None
    for tag in tags:
        units = (((facts.get("facts") or {}).get("us-gaap") or {}).get(tag) or {}).get("units") or {}
        for rows in units.values():
            for f in rows:
                if f.get("val") is None or not f.get("end"):
                    continue
                if best is None or (f.get("filed") or "", f["end"]) > (best.get("filed") or "", best["end"]):
                    best = dict(f, tag=tag)
    return (float(best["val"]), best["end"]) if best else (None, None)


def xbrl_risks(facts: dict | None) -> list[dict]:
    """Warrants and convertible debt from the company's XBRL facts."""
    if not facts:
        return []
    out = []
    w, w_end = _latest_fact(facts, ["ClassOfWarrantOrRightOutstanding"])
    if w and w > 0:
        out.append({"kind": "warrants", "level": "watch", "dilution": "potential",
                    "why": f"{w:,.0f} warrants outstanding (as of {w_end})"})
    c, c_end = _latest_fact(facts, ["ConvertibleNotesPayable", "ConvertibleNotesPayableCurrent", "ConvertibleDebtCurrent",
                                    "ConvertibleDebtNoncurrent", "ConvertibleDebt"])
    if c and c > 0:
        out.append({"kind": "convertible", "level": "watch", "dilution": "potential",
                    "why": f"${c:,.0f} convertible notes / debt (as of {c_end})"})
    return out


def _get(url: str, *, limit: int | None = None):
    import fundamentals_engine as fe
    resp = fe._req_module.get(url, timeout=12, headers=fe._EDGAR_HEADERS, stream=bool(limit))
    if resp.status_code != 200:
        return None
    if limit:
        buf = b""
        for chunk in resp.iter_content(65536):
            buf += chunk
            if len(buf) >= limit:
                break
        return buf.decode("utf-8", "ignore")
    return resp.json()


def assess(sym: str, row: dict | None = None, *, fetch=None, today: date | None = None,
           stories: list[dict] | None = None) -> dict:
    """The full risk picture for one symbol. Never raises. SEC parts cached 6 h."""
    today = today or date.today()
    with _lock:
        hit = _cache.get(sym)
    sec = hit[1] if hit and time.time() - hit[0] < TTL else None
    if sec is None:
        sec = _sec_part(sym, fetch=fetch or _get, today=today)
        with _lock:
            _cache[sym] = (time.time(), sec)
    items = list(sec["items"]) + news_risks(sym, stories) + [dict(x, dilution=None) for x in market_risks(row)]
    dil = [i.get("dilution") for i in items]
    if "confirmed" in dil:
        summary = "confirmed"
    elif "potential" in dil:
        summary = "potential"
    elif not sec["available"] or sec["partial"]:
        summary = "unknown"
    else:
        summary = "none_found"
    level = ("danger" if any(i["level"] == "danger" for i in items) else
             "watch" if items else ("unknown" if summary == "unknown" else "clear"))
    return {"available": sec["available"], "partial": sec["partial"], "reason": sec.get("reason"),
            "dilution": summary, "level": level, "items": items[:14], "checked": sec.get("checked", []),
            "note": ("“None found” means no offering filings, warrants or convertibles turned up in the windows "
                     "checked — not that the risk is low." if summary == "none_found" else
                     "Some checks could not run; missing information is not treated as low risk."
                     if summary == "unknown" else "")}


def _sec_part(sym: str, *, fetch, today: date) -> dict:
    import filing_signals
    import fundamentals_engine as fe
    checked, partial = [], False
    try:
        cik, _name = fe._edgar_cik(sym)
    except Exception as exc:
        return {"available": False, "partial": True, "items": [], "reason": f"SEC lookup failed ({type(exc).__name__})"}
    if not cik:
        return {"available": False, "partial": True, "items": [], "reason": "not found at SEC"}
    try:
        subs = fetch(filing_signals._SUBMISSIONS_URL.format(cik=cik))
    except Exception as exc:
        subs = None
        logger.debug("risk subs %s: %s", sym, exc)
    if not subs:
        return {"available": False, "partial": True, "items": [], "reason": "SEC filing index unavailable"}
    rows = filing_signals._rows(((subs or {}).get("filings") or {}).get("recent") or {})
    items = from_index(rows, cik=cik, today=today)
    checked.append("filing index (offerings, shelves, 8-K items 3.01/3.02/5.03, late filings)")
    # An ATM program shows in the prospectus supplement's text.
    for it in [i for i in items if i["kind"] == "prospectus_supplement"][:2]:
        try:
            text = fetch(it["url"], limit=DOC_BYTES) if it.get("url") else None
        except Exception as exc:
            text = None
            logger.debug("risk 424b5 %s: %s", sym, exc)
        if text is None:
            partial = True
        elif _ATM.search(text):
            it.update(kind="atm", level="danger", dilution="potential",
                      why="At-the-market (ATM) program — the company can sell shares into the market at any time")
    checked.append("recent 424B5 text for ATM programs")
    try:
        facts = fetch(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json")
        items += xbrl_risks(facts)
        checked.append("XBRL warrants and convertible debt")
    except Exception as exc:
        partial = True
        logger.debug("risk facts %s: %s", sym, exc)
    periodic = next((r for r in rows if r["form"] in ("10-K", "10-Q", "20-F", "10-K/A")), None)
    if periodic:
        url = filing_signals._filing_url(cik, periodic["accn"], periodic["doc"])
        try:
            text = fetch(url, limit=DOC_BYTES)
        except Exception as exc:
            text = None
            logger.debug("risk periodic %s: %s", sym, exc)
        if text is None:
            partial = True
        elif _GOING.search(text):
            items.append({"kind": "going_concern", "level": "danger", "dilution": None, "form": periodic["form"],
                          "filed": periodic["filed"], "url": url,
                          "why": f"Going-concern doubt stated in the latest {periodic['form']}"})
        checked.append(f"latest {periodic['form']} for going-concern language")
    return {"available": True, "partial": partial, "items": items, "checked": checked}
