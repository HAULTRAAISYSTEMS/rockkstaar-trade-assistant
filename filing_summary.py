"""Supplemental SEC figures for issuers without a full annual/quarterly history.

Only display matched statement tables in their reported currency. No annualizing,
splicing interim periods into the DCF, or guessing a depositary ratio.
"""
from datetime import datetime
from html import unescape
import logging
import re

log = logging.getLogger(__name__)


def _tables(text):
    for table in re.findall(r"<table\b[^>]*>(.*?)</table>", text, re.I | re.S):
        lines = []
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.I | re.S):
            line = " ".join(unescape(re.sub("<[^>]*>", " ", row)).split())
            if line:
                lines.append(re.sub(r"\.{3,}", "", line).strip())
        if len(lines) >= 5:
            yield lines


def _amounts(rows, label, n):
    values = []
    for line in rows:
        if not line.lower().startswith(label.lower() + " "):
            continue
        fields = line[len(label):].replace("$", "").replace(" )", ")").split()
        if len(fields) == n and all(re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+|\([\d,]+\))", s) for s in fields):
            values.append([int(x.replace(",", "").replace("(", "-").replace(")", "")) * 1_000_000 for x in fields])
    return values[0] if len(values) == 1 else None


def parse(content, doc):
    candidates = []
    text = content.decode("utf-8", "replace")
    for rows in _tables(text):
        head = " ".join(rows[:3]).lower()
        # Consolidated financial summary, current interim and two annual columns.
        if doc["form"] == "6-K" and "consolidated subsidiaries" in head:
            currency = next((c for word, c in (("won", "KRW"), ("yen", "JPY"), ("new taiwan dollars", "TWD"))
                             if "millions of " + word in head), None)
            dates = re.findall(r"for the (three months|six months|nine months|year) ended ([a-z]+ \d+, \d{4})", head)
            if not currency or len(dates) != 3 or dates[0][0] == "year" or any(x[0] != "year" for x in dates[1:]):
                continue
            ends = [datetime.strptime(d, "%B %d, %Y").date() for _, d in dates]
            n, offset, duration = 3, 1, dates[0][0].capitalize()
            op, net = "Operating profit", "Profit for the period"
        # US offering summary with an interim pair followed by three annuals.
        elif doc["form"] == "424B4" and "in millions" in head and "except per share" in head:
            pattern = r"(three|six|nine) months ended ([a-z]+ \d+), year ended ([a-z]+ \d+),"
            match = re.fullmatch(pattern, rows[0].lower())
            if not match or not re.fullmatch(r"\d{4}(?: \d{4}){4}", rows[1]) or "$" not in rows[3]:
                continue
            years = rows[1].split()
            if years[1] != years[2] or int(years[0]) != int(years[1]) + 1:
                continue
            ends = [datetime.strptime(d + " " + y, "%B %d %Y").date()
                    for d, y in zip([match[2]] * 2 + [match[3]] * 3, years)]
            currency, n, offset, duration = "USD", 5, 2, match[1].capitalize() + " months"
            op, net = "Income (loss) from operations", "Net income (loss)"
        else:
            continue
        rev, profit, income = (_amounts(rows, label, n) for label in ("Revenue", op, net))
        if not rev or not profit or not income or min(rev) <= 0:
            continue
        if currency == "USD":
            costs = _amounts(rows, "Total costs and expenses", n)
            if not costs or any(abs(r-c-p) > 1e6 for r, c, p in zip(rev, costs, profit)):
                continue
        if (ends[0].isoformat() > doc["filed"] or ends[0] <= ends[offset]
                or any(not 330 <= (a-b).days <= 400 for a,b in zip(ends[offset:], ends[offset+1:]))):
            continue
        values = [dict(period_end=d.isoformat(), revenue=rev[i], operating_income=profit[i], net_income=income[i])
                  for i,d in enumerate(ends)]
        candidates.append(dict(report=dict(doc, period_end=values[offset]["period_end"]), currency=currency,
                               interim=dict(values[0], duration=duration), years=values[offset:]))
    if candidates and all(c == candidates[0] for c in candidates):
        return candidates[0]


def fetch(ticker, cik):
    import filing_signals as fs
    import fundamentals_engine as fe
    import valuation_filing
    try:
        index = fs.fetch_filing_signals(ticker)
        if index.get("annual_reports"):
            return None
        for doc in index.get("summary_documents", []):
            if str(int(cik)) != str(int(doc["cik"])):
                continue
            with fe.edgar_facts_slot() as ok:
                if not ok:
                    return None
                try:
                    body = valuation_filing.archive_document(doc["url"], get=fe._req_module.get,
                                                             headers=fe._EDGAR_HEADERS, limit=16*1024*1024)
                    result = parse(body, doc)
                    del body
                    if result:
                        return result
                except (ValueError, OSError) as exc:
                    log.info("Statement summary %s: %s", ticker, exc)
    except Exception as exc:
        log.info("Statement index %s: %s", ticker, exc)
    return None


def cached(ticker):
    """Read already collected evidence. The decision card never starts a second download."""
    import intel_hub as hub
    conn, _ = hub._conn()
    try:
        snap = hub.get_snapshot(conn, ticker, "quarters", "latest")
        return (snap or {}).get("data") or {}
    finally:
        conn.close()


def overview(d, ticker, ctx):
    """Describe the evidence behind an unavailable base case. Never unlock entries."""
    import intel_hub as hub
    import intrinsic_research as ir
    import intrinsic_value as iv
    import thesis_intel as ti
    from fundamentals_engine import currency_symbol

    full = ctx.get("full") or {}
    data = full.get("inputs") or {}
    snapshot = cached(ticker)
    rows = snapshot.get("quarters") or []
    summary = snapshot.get("summary") or {}
    latest = rows[-1] if rows else {}
    interim = summary.get("interim") or {}
    report = summary.get("report") or {}
    if interim and (latest.get("source") != "SEC XBRL" or interim["period_end"] > latest.get("period_end", "")):
        latest = dict(interim, currency=summary["currency"], form=report["form"], url=report["url"])
    if not latest:
        fund = ctx.get("data") or {}
        years = ti._years(fund)
        if years:
            latest = dict(years[0], duration="Fiscal year", currency=fund.get("currency"))
    if latest:
        code = latest.get("currency") or ("USD" if latest.get("source") == "SEC XBRL" else None)
        values = []
        revenue = iv.positive(latest.get("revenue"))
        for field, label in (("revenue", "Revenue"), ("operating_income", "Operating income"),
                             ("net_income", "Net income"), ("fcf", "Free cash flow"), ("cash", "Cash")):
            if field == "cash" and latest.get("cash_tag") == hub.COMBINED_CASH:
                label = "Cash including restricted funds"
            value = iv.number(latest.get(field))
            if value is not None and code:
                values.append((label, ti._money(value, currency_symbol(code))))
        if revenue and iv.number(latest.get("operating_income")) is not None:
            values.append(("Operating margin", ti._pct(latest["operating_income"] / revenue)))
        if values:
            d["reported"] = dict(rows=values, end=latest["period_end"], unit=code,
                                 source=latest.get("form") or latest.get("source") or "Statements",
                                 url=latest.get("url"), duration=latest.get("duration") or "Quarter")
    if d.get("building"):
        return
    if full.get("failure"):
        d.update(verdict_label="Model limit", verdict_text=full["failure"], missing=data.get("missing") or [])
    elif snapshot and (not data or (not data.get("filed_basis") and not ir._four(rows))):
        if not ir._four(rows):
            d.update(verdict_label="Limited filing history",
                     verdict_text="Four consecutive comparable quarters are needed for a trailing-year valuation.",
                     missing=["Four comparable quarterly reports"])
        if latest.get("currency") and latest["currency"] != "USD":
            d.update(verdict_label="Local financials available",
                     verdict_text="The listing trades in dollars. The statements use another currency.",
                     missing=["Comparable quarterly figures, exchange rate and verified share conversion"])
        elif not rows and not latest:
            d.update(verdict_label="Filing data unavailable",
                     verdict_text="The latest search returned no usable statements. Retry the filing lookup.",
                     missing=[])
    elif data.get("missing"):
        d["missing"] = list(dict.fromkeys(data["missing"]))
    if full.get("failure") != "Terminal owner cash flow must be positive." or (full.get("release") or {}).get("pending"):
        return
    # The operating-margin model can fail even with positive cash generation.
    # The independently calculated owner path remains a scenario only.
    import buy_decision
    import valuation_blend
    base = (full.get("assumptions") or {}).get("base") or {}
    if (data.get("method") != "fcff" or data.get("missing") or not data.get("filed_basis")
            or not data.get("share_basis_verified") or data.get("currency") != "USD"
            or not (ctx.get("point") or {}).get("financial_current")
            or data.get("software_capex_incomplete") or not iv.positive(data.get("fcff"))
            or data.get("cash") is None or data.get("debt") is None or not data.get("debt_basis")):
        return
    owner = buy_decision.owner_earnings_value(data, base.get("discount"), base.get("growth"))
    if not iv.positive(owner.get("value")):
        return
    # Roll forward five years, retaining cash without interest or payouts.
    fair, paid = valuation_blend._cash_path(
        dict(total=5, discount=owner["discount"], div_ps={i: 0 for i in range(1, 6)}, cash_yield=0),
        owner["value"], dict(enumerate(owner["cash_path"], 1)), owner["net_cash_per_share"])
    if not iv.positive(fair[5]):
        return
    math = valuation_blend.target_math(dict(fair=fair, div_ps=paid, margin_of_safety=.20))
    d.update(cash_scenario=True, fair_value=owner["value"], target_math=math,
             verdict_label="Owner cash scenario",
             verdict_text="The DCF ends with nonpositive cash flow. This separate estimate uses cash after investment and stock pay.",
             fair_basis=f'{owner["growth_1_5"]:.1%} initial growth · {owner["discount"]:.1%} discount rate · {owner["terminal_growth"]:.1%} terminal growth',
             confidence={"level": "low", "reasons": ["The primary operating model could not establish a positive terminal value."]},
             missing=[], actionable=False, live=False)
