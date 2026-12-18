"""Tradestaar Thesis view: bear/base/bull targets, est. upside, factor flags.

The one screen that answers "should I own this, and what's the upside" —
built from the same EDGAR fundamentals and 0-40 scorecard as Company
Research, repackaged for an investing decision instead of a trading one.

The valuation is a deliberately simple scenario model: forward earnings
(or free cash flow, or sales when there are no profits yet) capitalized at
scenario multiples. Every assumption is shown on screen. It is a starting
point for judgment, not a prediction — verify the fundamentals yourself.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Scenario growth adjustments. Multiples scale with the company's own
# historical growth: a 10% grower earns an 18x base multiple, a 30% grower
# 30x, a flat business 12x. Bear assumes the growth story breaks (slower
# growth, compressed multiple); bull assumes it accelerates.
_SCENARIO_G_ADJ = {"bear": -0.05, "base": 0.00, "bull": 0.05}
_SCENARIO_MULT = {"bear": 0.60, "base": 1.00, "bull": 1.35}

_GROWTH_MIN, _GROWTH_MAX = -0.10, 0.30


def _base_multiple(growth: float) -> float:
    """Fair multiple for a business growing at `growth` (PEG-style)."""
    return max(10.0, min(32.0, 12.0 + max(growth, _GROWTH_MIN) * 60.0))


def _base_ps(growth: float) -> float:
    """Base price/sales for the no-profits fallback, growth-scaled."""
    return max(1.0, min(6.0, 2.0 + max(growth, _GROWTH_MIN) * 10.0))


def _fmt_money(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "-" if value < 0 else ""
    v = abs(value)
    for unit, div in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if v >= div:
            return f"{sign}${v / div:,.1f}{unit}"
    return f"{sign}${v:,.0f}"


def _fmt_price(value: float | None) -> str:
    return f"${value:,.2f}" if value is not None else "—"


def _median_positive(values: list) -> float | None:
    vals = sorted(v for v in values if isinstance(v, (int, float)) and v > 0)
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2


def _history_series(data: dict) -> list[dict]:
    """Annual revenue / net income / FCF, newest first, as raw numbers."""
    out = []
    for row in data.get("history") or []:
        if not isinstance(row, dict):
            continue
        out.append({
            "revenue": row.get("revenue_num"),
            "net_income": row.get("net_income_num"),
            "fcf": row.get("fcf_num"),
            "sbc": row.get("sbc_num"),
        })
    return out


def _revenue_cagr_raw(history: list[dict]) -> float | None:
    revs = [h["revenue"] for h in reversed(history)
            if isinstance(h["revenue"], (int, float)) and h["revenue"] > 0]
    if len(revs) < 2:
        return None
    years = len(revs) - 1
    try:
        return (revs[-1] / revs[0]) ** (1 / years) - 1
    except (ZeroDivisionError, ValueError):
        return None


def _revenue_cagr(history: list[dict]) -> float:
    g = _revenue_cagr_raw(history)
    if g is None:
        return 0.0
    return max(_GROWTH_MIN, min(_GROWTH_MAX, g))


# Above this size a company can't keep compounding like a small one; the
# page says so when the model is leaning on a capped growth rate.
_MEGA_CAP = 500e9


def model_cautions(history: list[dict], price: float | None, shares: float | None,
                   currency: str | None = None, cyclical_note: str | None = None) -> list[dict]:
    """Plain-English warnings about where the simple model is a stretch."""
    out = []
    raw = _revenue_cagr_raw(history)
    foreign = bool(currency) and currency.upper() != "USD"
    # With a foreign reporting currency the share count can come from a
    # market cap stated in that currency, so price x shares isn't dollars
    # (SKHY read "$942.8T"). Say so instead of printing a wrong size.
    cap = (price * shares) if price and shares and not foreign else None
    if foreign:
        out.append({"key": "currency", "text": (
            f"Reported in {currency.upper()}. The model values the company in its own currency and "
            "compares it with the market's own valuation, so the exchange rate and ADS ratio cancel out — "
            "but treat the levels as approximate.")})
    if cyclical_note:
        out.append({"key": "cyclical", "text": cyclical_note})
    if raw is not None and raw > _GROWTH_MAX:
        out.append({"key": "growth_cap", "text": (
            f"Revenue has grown {raw * 100:.0f}% a year, so the model holds growth at its "
            f"{_GROWTH_MAX * 100:.0f}% cap. Even capped, that assumes the boom keeps going.")})
    if cap and cap >= _MEGA_CAP:
        out.append({"key": "mega_cap", "text": (
            f"At about ${cap / 1e12:.1f}T, this is one of the largest companies in the world. "
            "Growth this big is hard to keep up — treat the upper zones with extra caution."
            if cap >= 1e12 else
            f"At about ${cap / 1e9:.0f}B, this is a very large company; fast growth gets harder at this size.")})
    return out


SPIKE = 1.25   # an intraday high 25%+ above every close around it is a bad print


def clean_extremes(highs: list, lows: list, closes: list, window: int = 3) -> tuple[list, list]:
    """Highs and lows with bad prints replaced by the bar's close.

    One unadjusted or erroneous tick around a stock split (KLAC, June 2026:
    an intraday "high" of $307 when the split-adjusted stock never traded above
    ~$220) set the all-time high, the 52-week high and every "% from the high"
    on the page. A high is kept only if some close within `window` bars is
    within SPIKE of it; lows likewise."""
    n = len(closes)
    if not n:
        return highs, lows
    out_h = list(highs) if len(highs) == n else highs
    out_l = list(lows) if lows and len(lows) == n else lows
    for i in range(n):
        near = [c for c in closes[max(0, i - window):i + window + 1] if c]
        if not near:
            continue
        if out_h is not highs and out_h[i] and out_h[i] > max(near) * SPIKE:
            out_h[i] = closes[i] or max(near)
        if out_l is not lows and out_l[i] and out_l[i] < min(near) / SPIKE:
            out_l[i] = closes[i] or min(near)
    return out_h, out_l


def trading_range(bars: dict | None) -> dict | None:
    """Actual 52-week high and low from the daily candles."""
    if not bars:
        return None
    ch, cl = clean_extremes(bars.get("highs") or [], bars.get("lows") or [], bars.get("closes") or [])
    highs = [h for h in ch[-252:] if h]
    lows = [x for x in (cl or [])[-252:] if x]
    if len(highs) < 20 or len(lows) < 20:
        return None
    return {"high": max(highs), "low": min(lows),
            "high_fmt": _fmt_price(max(highs)), "low_fmt": _fmt_price(min(lows))}


def _earnings_power(history: list[dict], growth: float) -> tuple[float | None, str]:
    """Normalized earnings power from annual history.

    Growing businesses are valued on their current run-rate (most recent
    profitable year); declining ones on the cycle median, so a peak year
    doesn't flatter a fading business. Falls back to free cash flow, then
    to sales for companies with no profits yet.
    """
    positives = [h["net_income"] for h in history
                 if isinstance(h["net_income"], (int, float)) and h["net_income"] > 0]
    if positives:
        power = positives[0] if growth >= 0 else _median_positive(positives)
        return power, "net income"
    fcf_pos = [h["fcf"] for h in history
               if isinstance(h["fcf"], (int, float)) and h["fcf"] > 0]
    if fcf_pos:
        power = fcf_pos[0] if growth >= 0 else _median_positive(fcf_pos)
        return power, "free cash flow"
    revs = [h["revenue"] for h in history
            if isinstance(h["revenue"], (int, float)) and h["revenue"] > 0]
    if revs:
        return revs[0], "sales (no profits yet)"
    return None, ""


def _fcf_power(history: list[dict], growth: float) -> float | None:
    fcf_pos = [h["fcf"] for h in history
               if isinstance(h["fcf"], (int, float)) and h["fcf"] > 0]
    if not fcf_pos:
        return None
    return fcf_pos[0] if growth >= 0 else _median_positive(fcf_pos)


# Free cash flow this far above reported profit means non-cash charges
# (acquisition amortization, stock pay, write-downs) are holding profit down;
# cash earned is the fairer yardstick then.
_FCF_OVER_NI_SWITCH = 1.3


# Trailing free cash flow more than this multiple of the last fiscal year's is
# almost always working capital, not earning power: customer down payments
# and reservation fees (GEV 2026: $10.5B in two quarters against $3.7B for all
# of FY2025), a tax refund, or a one-off collection. Valuing the stock on it
# reads a deposit as profit and shows a deep "discount" that isn't there.
_FCF_SURGE = 2.0


def fcf_surge(history: list[dict], ttm: dict | None) -> float | None:
    """TTM FCF ÷ last fiscal-year FCF when it exceeds _FCF_SURGE, else None."""
    t = (ttm or {}).get("fcf")
    last = next((h["fcf"] for h in history if isinstance(h.get("fcf"), (int, float))), None)
    if not isinstance(t, (int, float)) or not last or last <= 0:
        return None
    r = t / last
    return r if r > _FCF_SURGE else None


def _choose_power(history: list[dict], growth: float, basis: str,
                  ttm: dict | None = None) -> tuple[float | None, str, str]:
    """(power, basis label, basis key) for the requested yardstick.

    basis: "earnings" (reported net income), "fcf" (free cash flow) or
    "auto" — earnings unless cash earned runs well above reported profit.
    For a growing business the trailing twelve months replace the last
    fiscal year (fresher by up to three quarters); a shrinking one keeps
    the cycle median, so one good stretch doesn't flatter it.
    """
    ni_power, ni_basis = _earnings_power(history, growth)
    fcf_power = _fcf_power(history, growth)
    ttm = ttm or {}
    if growth >= 0:
        if ni_basis == "net income" and ttm.get("net_income"):
            ni_power = ttm["net_income"]
        elif not ni_basis.startswith("net") and ttm.get("net_income"):
            ni_power, ni_basis = ttm["net_income"], "net income"
        if ttm.get("fcf"):
            fcf_power = ttm["fcf"]
    if basis == "fcf" and fcf_power:
        return fcf_power, "free cash flow", "fcf"
    if basis == "earnings" and ni_basis == "net income":
        return ni_power, ni_basis, "earnings"
    # Cash flow replaces profit only when it has run above profit for years
    # (non-cash charges); one year's surge is usually working capital — Dell's
    # AI-server customer deposits made a $917 "fair value" at 13x earnings.
    pairs = [(h["fcf"], h["net_income"]) for h in history[:5]
             if isinstance(h.get("fcf"), (int, float)) and isinstance(h.get("net_income"), (int, float))]
    long_run = (sum(f for f, _ in pairs) / sum(n for _, n in pairs)
                if len(pairs) >= 3 and sum(n for _, n in pairs) > 0 else None)
    if (basis == "auto" and ni_basis == "net income" and fcf_power and fcf_power > ni_power * _FCF_OVER_NI_SWITCH
            and (long_run is None or long_run >= _FCF_OVER_NI_SWITCH)):
        return fcf_power, "free cash flow", "fcf"
    key = "fcf" if ni_basis == "free cash flow" else ("sales" if ni_basis.startswith("sales") else "earnings")
    return ni_power, ni_basis, key


_CYCLICAL_GROWTH_CAP = 0.10


def cycle_peak(history: list[dict]) -> dict | None:
    """Latest net margin far above the company's typical one (median of the
    years on file): {"latest", "median", "factor"} with factor = median/latest,
    or None. Needs three years, and a positive typical margin to scale to."""
    m = [h["net_income"] / h["revenue"] for h in history
         if isinstance(h.get("net_income"), (int, float)) and isinstance(h.get("revenue"), (int, float)) and h["revenue"] > 0]
    if len(m) < 3:
        return None
    latest, med = m[0], sorted(m)[len(m) // 2] if len(m) % 2 else sum(sorted(m)[len(m) // 2 - 1:len(m) // 2 + 1]) / 2
    if med <= 0 or latest <= 0 or not (latest > med * 1.4 and latest - med > 0.08):
        return None
    return {"latest": latest, "median": med, "factor": med / latest}


# SEC quarters older than this (days since the newest quarter ended) are stale.
SEC_TTM_MAX_AGE = 135


def sec_ttm(data: dict | None, today=None) -> dict | None:
    """Trailing-twelve-month net income and diluted EPS from SEC filings.

    The last four single quarters (10-Q / 10-K, Q4 derived from the annual
    figure) over the newest diluted weighted share count. Market-data P/E
    disagreed with the filings: TSLA's Finnhub P/E of 488x at $356.45 implied
    $0.73 a share; its last four 10-Q/10-K quarters sum to ~$3.2B, ~$0.85.
    None unless four back-to-back quarters exist and the newest is recent."""
    from datetime import date, datetime as _dt
    d = data or {}
    qs = ((d.get("quarterly") or {}).get("net_income") or [])[:4]
    if len(qs) < 4 or any(not isinstance(q.get("val"), (int, float)) for q in qs):
        return None
    try:
        ends = [_dt.strptime(str(q["end"])[:10], "%Y-%m-%d").date() for q in qs]
    except ValueError:
        return None
    if any(not 80 <= (a - b).days <= 100 for a, b in zip(ends, ends[1:])):
        return None
    today = today or date.today()
    if (today - ends[0]).days > SEC_TTM_MAX_AGE:
        return None
    shares = (d.get("business_ttm") or {}).get("diluted_shares")
    src = "diluted weighted shares, newest 10-Q"
    if not isinstance(shares, (int, float)) or shares <= 0:
        cover = d.get("shares_outstanding") or {}
        shares, src = cover.get("value"), "cover-page shares"
    if not isinstance(shares, (int, float)) or shares <= 0:
        return None
    ni = sum(q["val"] for q in qs)
    return {"net_income": ni, "eps": ni / shares, "shares": shares, "period_end": str(qs[0]["end"])[:10],
            "derived_q4": any(q.get("derived") for q in qs),
            "source": f"SEC filings: 4 quarters to {str(qs[0]['end'])[:10]}, {src}"}


def apply_sec_ttm(valuation: dict, data: dict | None) -> dict:
    """Replace the market-data trailing P/E with one from SEC quarters at the
    valuation's price, keeping the original for reference. Loss-makers get no
    P/E rather than a market-data one."""
    val = dict(valuation or {})
    t = sec_ttm(data)
    price = val.get("price")
    if not t or not isinstance(price, (int, float)) or price <= 0 or (data or {}).get("currency", "USD") != "USD":
        return val
    val["pe_market_data"] = val.get("pe")
    val["pe"] = price / t["eps"] if t["eps"] > 0 else None
    val["pe_source"] = t["source"]
    val["ttm_eps_sec"] = t["eps"]
    return val


# Earnings this far under their usual level are a trough, not a run-rate.
TROUGH_RATIO = 0.5


def earnings_trough(history: list[dict], power: float | None, basis_key: str) -> dict | None:
    """Today's earnings (or free cash flow) far below the company's usual level.

    Every method that multiplies today's earnings — the fair-multiple model,
    its own P/E history, peers' P/E — then reads an exaggerated premium, and
    "growth needed" explodes (TSLA, Dec 2026: 488x P/E, "+1,450%/yr"). Usual =
    the median of the last five positive annual figures; needs three."""
    if basis_key not in ("earnings", "fcf") or not power or power <= 0:
        return None
    key = "net_income" if basis_key == "earnings" else "fcf"
    vals = [h[key] for h in (history or [])[:5] if isinstance(h.get(key), (int, float)) and h[key] > 0]
    if len(vals) < 3:
        return None
    usual = sorted(vals)[len(vals) // 2] if len(vals) % 2 else sum(sorted(vals)[len(vals) // 2 - 1:len(vals) // 2 + 1]) / 2
    if power >= usual * TROUGH_RATIO:
        return None
    label = "earnings" if basis_key == "earnings" else "free cash flow"
    return {"latest": power, "usual": usual, "ratio": power / usual, "label": label,
            "text": (f"Today's {label} ({_fmt_money(power)}) is {power / usual:.0%} of its usual level "
                     f"({_fmt_money(usual)}, median of the last {len(vals)} years). Methods that value today's "
                     f"{label} overstate how expensive the stock is if it recovers, and understate it if it doesn't.")}


NORMAL_TAX_RATE = 0.21


def tax_normalized(pretax_margin, net_margin, operating_margin=None) -> float | None:
    """Factor that turns reported net income into core profit, or None.

    Two one-offs sit below the operating line and get capitalized as if
    they'll repeat:
      • a tax benefit — net margin above pretax margin (GEV, Q4 2025);
      • investment gains — pretax margin well above operating margin
        (Alphabet 2026: a $112B quarter from marking up SpaceX).
    Core profit = the smaller of pretax and operating profit, taxed at 21%."""
    if not all(isinstance(x, (int, float)) for x in (pretax_margin, net_margin)):
        return None
    gains = (isinstance(operating_margin, (int, float)) and operating_margin > 0
             and pretax_margin > operating_margin * 1.15 and pretax_margin - operating_margin > 3)
    base = operating_margin if gains else pretax_margin
    if base <= 0 or net_margin <= 0:
        return None
    if not gains and net_margin <= pretax_margin * 1.05:
        return None
    return base * (1 - NORMAL_TAX_RATE) / net_margin


def _ttm_values(ticker: str) -> dict:
    """Trailing-12-month net income and free cash flow (USD) from Finnhub.

    Annual filings can be up to a year old; the last four quarters are not.
    Net income comes from market cap / trailing P/E (both Finnhub, so they
    describe the same moment); free cash flow from freeCashFlowTTM, or market
    cap / trailing P/FCF. {} when unavailable — the model then uses the
    latest fiscal year.
    """
    try:
        from finnhub_ttm import fetch_finnhub_metrics
        raw = (fetch_finnhub_metrics(ticker) or {}).get("_raw_metric") or {}
    except Exception as exc:
        logger.debug("thesis TTM unavailable for %s: %s", ticker, exc)
        return {}

    def pos(v):
        return float(v) if isinstance(v, (int, float)) and v > 0 else None
    cap_m = pos(raw.get("marketCapitalization"))
    pe = pos(raw.get("peTTM")) or pos(raw.get("peExclExtraTTM"))
    pfcf = pos(raw.get("pfcfShareTTM"))
    out = {}
    rg = raw.get("revenueGrowthTTMYoy")
    if isinstance(rg, (int, float)) and -95 < rg < 1000:
        out["revenue_growth"] = rg / 100.0          # Finnhub: percent
    if cap_m and pe:
        out["net_income"] = cap_m * 1e6 / pe
        adj = tax_normalized(raw.get("pretaxMarginTTM"), raw.get("netProfitMarginTTM"),
                             raw.get("operatingMarginTTM"))
        if adj:
            # A one-time tax benefit (GEV: $2.9B valuation-allowance release in
            # Q4 2025) roughly doubled trailing profit. Value the stock on
            # pretax profit taxed at a normal rate instead.
            out["tax_benefit"] = {"reported": out["net_income"], "factor": adj}
            out["net_income"] *= adj
    fcf_m = pos(raw.get("freeCashFlowTTM"))
    if fcf_m:
        out["fcf"] = fcf_m * 1e6
    elif cap_m and pfcf:
        out["fcf"] = cap_m * 1e6 / pfcf
    return out


# A cover-page count older than this (days) is stale; market data is used instead.
_COVER_MAX_AGE = 200


def _cover_shares(data: dict | None) -> tuple[float, str] | None:
    """Shares outstanding from the newest SEC filing's cover page, if fresh.

    The report card's market cap and share section already use this count;
    per-share values used Finnhub's, so one page showed two market caps (TSLA:
    $1.4T and "about $1.6T") and divided value by a different count than it
    displayed. Foreign filers (ADS prices over home shares) are left to market data."""
    d = data or {}
    cover = d.get("shares_outstanding") or {}
    v, as_of = cover.get("value"), str(cover.get("as_of") or "")
    if (d.get("currency") or "USD").upper() != "USD" or not isinstance(v, (int, float)) or v <= 0:
        return None
    try:
        from datetime import datetime, timezone
        age = (datetime.now(timezone.utc).date() - datetime.strptime(as_of[:10], "%Y-%m-%d").date()).days
    except ValueError:
        return None
    if age > _COVER_MAX_AGE:
        return None
    return float(v), f"SEC cover page, {as_of[:10]}"


def _shares_outstanding(ticker: str, price: float | None) -> float | None:
    """Market-data share count (fallback when the SEC cover page isn't fresh).
    Never fatal — the model degrades."""
    try:
        from finnhub_ttm import fetch_finnhub_metrics
        metrics = fetch_finnhub_metrics(ticker) or {}
        raw = metrics.get("_raw_metric") or {}
        shares = raw.get("shareOutstanding")
        if isinstance(shares, (int, float)) and shares > 0:
            return float(shares) * 1e6  # Finnhub reports in millions
        cap_m = raw.get("marketCapitalization")  # Finnhub: USD millions
        if (isinstance(cap_m, (int, float)) and cap_m > 0
                and isinstance(price, (int, float)) and price > 0):
            return float(cap_m) * 1e6 / price
    except Exception as exc:
        logger.debug("thesis share count unavailable for %s: %s", ticker, exc)
    return None


def _price_read(price: float | None, targets: dict) -> dict | None:
    """One plain-English line: where today's price sits among the scenarios."""
    if not price:
        return None
    bear, base, bull = targets["bear"], targets["base"], targets["bull"]
    if price > bull:
        return {"tone": "neg", "text": (
            f"Today's price is {price / bull - 1:.0%} above even the bull case. The market "
            "is paying for more growth than this model assumes — expensive on these numbers.")}
    if price > base:
        return {"tone": "warn", "text": (
            "Today's price is between the base and bull cases: fully valued. "
            "You are paying for things going better than the base case.")}
    if price >= bear:
        return {"tone": "pos", "text": (
            f"Today's price is {1 - price / base:.0%} below the base case: a discount "
            "if the base-case growth holds.")}
    return {"tone": "pos", "text": (
        "Today's price is below even the bear case. Either a deep discount or "
        "the business is breaking — check the red flags below.")}


# Share count drift beyond this (per year) is a split or a merger, not
# buybacks or stock pay; it is left out rather than read as dilution.
_SHARE_DRIFT_MAX = 0.10


def share_drift(capital: dict | None) -> float | None:
    """Annual change in diluted shares (negative = buybacks), or None."""
    series = [x for x in ((capital or {}).get("diluted_shares") or []) if x]
    if len(series) < 2:
        return None
    new, old, years = series[0], series[-1], len(series) - 1
    if not (0.6 < new / old < 1.6):
        return None
    d = (new / old) ** (1 / years) - 1
    return d if abs(d) <= _SHARE_DRIFT_MAX else None


def net_cash(capital: dict | None, sector: str = "") -> float | None:
    """Cash and short-term investments minus total debt (USD), or None.
    Skipped for financial companies, whose debt is their raw material."""
    if "financ" in (sector or "").lower() or "bank" in (sector or "").lower():
        return None
    c, d = (capital or {}).get("cash"), (capital or {}).get("debt")
    if not isinstance(c, (int, float)):
        return None
    return float(c) - float(d if isinstance(d, (int, float)) else 0)


SPIKE_MIN = 0.35        # a last-12-month jump at least this big...
SPIKE_OVER_TREND = 3.0  # ...and over 3x the trend (+15 pts) is a spike, not a new normal
SPIKE_TTM_WEIGHT = 0.25


def is_growth_spike(history_cagr: float | None, ttm_growth: float | None) -> bool:
    return (history_cagr is not None and ttm_growth is not None and ttm_growth >= SPIKE_MIN
            and ttm_growth > SPIKE_OVER_TREND * max(history_cagr, 0.0) + 0.15)


def blended_growth(history_cagr: float | None, ttm_growth: float | None) -> tuple[float, str]:
    """Half the multi-year revenue trend, half the last 12 months, clamped.
    The trend alone reacts a year late to an acceleration or a slowdown.

    A one-year spike far above the trend (DELL: ~4%/yr for five years, then
    +60%+ on AI servers) gets a quarter weight. The earning power the model
    starts from already contains the spike; letting it also set the growth
    rate counted it twice and priced a 12x hardware maker at 30x."""
    if history_cagr is None and ttm_growth is None:
        return 0.0, "none"
    if ttm_growth is None:
        g, src = history_cagr, "history"
    elif history_cagr is None:
        g, src = ttm_growth, "ttm"
    elif is_growth_spike(history_cagr, ttm_growth):
        g, src = (1 - SPIKE_TTM_WEIGHT) * history_cagr + SPIKE_TTM_WEIGHT * ttm_growth, "spike"
    else:
        g, src = (history_cagr + ttm_growth) / 2, "blend"
    return max(_GROWTH_MIN, min(_GROWTH_MAX, g)), src


def build_targets(data: dict, ticker: str, basis: str = "auto") -> dict:
    """Bear/base/bull price targets from the fundamentals history.

    Returns {"available": bool, ...} — always safe to render.
    """
    import financial_consistency as consistency
    assessment = consistency.audit(data)
    if assessment["blocking"]:
        return {"available": False, "note": consistency.note(assessment), "financial_consistency": assessment}
    data = consistency.masked(data, assessment)
    history = _history_series(data)
    valuation = data.get("valuation") or {}
    price = valuation.get("price")
    price = float(price) if isinstance(price, (int, float)) and price > 0 else None

    ttm = _ttm_values(ticker)
    sec = sec_ttm(data) if (data.get("currency") or "USD") == "USD" else None
    if sec and sec["net_income"] > 0:
        # Trailing profit from the filings, not market data (see sec_ttm).
        factor = (ttm.get("tax_benefit") or {}).get("factor")
        ttm["net_income"] = sec["net_income"] * (factor or 1.0)
        if ttm.get("tax_benefit"):
            ttm["tax_benefit"] = dict(ttm["tax_benefit"], reported=sec["net_income"])
    tax_adj = ttm.get("tax_benefit")
    surge = fcf_surge(history, ttm)
    if surge:
        ttm = {k: v for k, v in ttm.items() if k != "fcf"}
    g0 = _revenue_cagr(history)
    power, basis_label, basis_key = _choose_power(history, g0, basis, ttm)
    uses_ttm = g0 >= 0 and ((basis_key == "earnings" and bool(ttm.get("net_income")))
                            or (basis_key == "fcf" and bool(ttm.get("fcf"))))
    basis = basis_label + (", last 12 months" if uses_ttm else "")
    if tax_adj and basis_key == "earnings" and uses_ttm:
        basis += " (one-time items removed)"
    ni_check = _earnings_power(history, g0)
    fcf_check = _fcf_power(history, g0) or (ttm.get("fcf") if g0 >= 0 else None)
    basis_options = [k for k, ok in (("earnings", ni_check[1] == "net income" or bool(g0 >= 0 and ttm.get("net_income"))),
                                     ("fcf", bool(fcf_check))) if ok]
    shares = ((_cover_shares(data) or (None,))[0] or _shares_outstanding(ticker, price)) if power else None

    if power is None or not shares:
        note = ("Not enough history to model targets." if power is None
                else "Share count unavailable — targets need per-share math.")
        return {"available": False, "note": note, "price": price}

    hist_raw = _revenue_cagr_raw(history)
    growth, growth_src = blended_growth(hist_raw, ttm.get("revenue_growth"))
    peak = cycle_peak(history)
    cyclical_note = None
    if peak and basis_key in ("earnings", "fcf"):
        # Memory chips, commodities: record margins don't last. Value on the
        # company's typical margin and cap growth, or the top of the cycle
        # reads as an 80%+ discount (SKHY).
        power *= peak["factor"]
        growth = min(growth, _CYCLICAL_GROWTH_CAP)
        cyclical_note = (f"Net margin {peak['latest']:.0%} is far above its {peak['median']:.0%} typical level — "
                         "likely a cyclical peak. Valued on the typical margin, with growth capped at "
                         f"{_CYCLICAL_GROWTH_CAP:.0%}.")
    capital = data.get("capital") or {}
    drift = share_drift(capital)
    cash = net_cash(capital, data.get("sector") or "")
    cash_ps = (cash / shares) if cash is not None else 0.0
    per_share = 1 / (1 + drift) if drift is not None else 1.0
    sales_based = basis_key == "sales"
    base_mult = _base_ps(growth) if sales_based else _base_multiple(growth)
    targets, scenario_rows = {}, []
    for key, label in (("bear", "Bear"), ("base", "Base"), ("bull", "Bull")):
        adj = _SCENARIO_G_ADJ[key]
        g = min(growth, 0.0) + adj if key == "bear" else growth + adj
        multiple = base_mult * _SCENARIO_MULT[key]
        # Earnings value per share (buybacks shrink the share count, dilution
        # grows it) plus the net cash each share owns.
        target = max(0.0, power * (1 + g) * per_share * multiple / shares + cash_ps)
        multiple_label = f"{multiple:.1f}x" + (" sales" if sales_based else "")
        targets[key] = target
        scenario_rows.append({
            "key": key, "label": label,
            "growth": g, "growth_pct": f"{g * 100:+.1f}%",
            "multiple": multiple_label, "target": target,
            "target_fmt": _fmt_price(target),
            "upside": (target / price - 1) if price else None,
            "upside_pct": (f"{(target / price - 1) * 100:+.1f}%" if price else "—"),
        })

    base = targets["base"]
    # Range-bar geometry: pad the bear..bull span so markers never sit on the edge.
    lo = min(targets["bear"], price or targets["bear"]) * 0.94
    hi = max(targets["bull"], price or targets["bull"]) * 1.06
    span = hi - lo if hi > lo else 1.0
    bar = {
        "bear_pct": round((targets["bear"] - lo) / span * 100, 1),
        "base_pct": round((base - lo) / span * 100, 1),
        "bull_pct": round((targets["bull"] - lo) / span * 100, 1),
        "price_pct": round((price - lo) / span * 100, 1) if price else None,
    }
    # Labels sit under their own marks; marks closer than ~18% of the bar
    # take turns on a second row so the text never overlaps.
    labels, last_pct, row = [], None, 0
    for key, label in (("bear", "Bear"), ("base", "Base"), ("bull", "Bull")):
        pct = bar[key + "_pct"]
        row = (1 - row) if last_pct is not None and pct - last_pct < 18 else 0
        labels.append({"key": key, "text": f"{label} {_fmt_price(targets[key])}",
                       "pct": pct, "row": row})
        last_pct = pct
    bar["labels"] = labels
    return {
        "available": True,
        "price": price,
        "price_fmt": _fmt_price(price),
        "read": _price_read(price, targets),
        "bear": targets["bear"], "base": base, "bull": targets["bull"],
        "bear_fmt": _fmt_price(targets["bear"]),
        "base_fmt": _fmt_price(base),
        "bull_fmt": _fmt_price(targets["bull"]),
        "bar": bar,
        "upside": (base / price - 1) if price else None,
        "upside_pct": (f"{(base / price - 1) * 100:+.1f}%" if price else "—"),
        "upside_tone": ("pos" if price and base >= price else "neg") if price else "neutral",
        "basis": basis,
        "basis_key": basis_key,
        "uses_ttm": uses_ttm,
        "growth_source": growth_src,
        "growth_history": hist_raw,
        "growth_ttm": ttm.get("revenue_growth"),
        "share_drift": drift,
        "net_cash": cash,
        "net_cash_ps": cash_ps,
        "net_cash_fmt": _fmt_money(abs(cash)) if cash is not None else "—",
        "basis_options": basis_options,
        "shares": shares,
        "power": power,
        "power_fmt": _fmt_money(power),
        "growth": growth,
        "growth_pct": f"{growth * 100:+.1f}%",
        "sales_based": sales_based,
        "base_multiple": base_mult,
        "scenarios": scenario_rows,
        "earnings_trough": earnings_trough(history, power, basis_key),
        "fcf_surge": surge,
        "cyclical_note": cyclical_note,
        "tax_adjusted": bool(tax_adj),
        "note": (f"Forward {basis} capitalized at growth-scaled multiples "
                 f"(base {base_mult:.1f}x). Simple by design — check the "
                 "assumptions, not just the numbers."
                 + (f" Last-12-month free cash flow is {surge:.1f}× the last fiscal year — likely customer "
                    "deposits or other working-capital swings — so it was not used as earning power."
                    if surge else "")
                 + (" Last-12-month profit includes one-time items (a tax benefit or investment gains); "
                    f"it was valued on core profit taxed at {NORMAL_TAX_RATE:.0%}." if tax_adj else "")),
    }


# --- Value zones: "what price do I buy at?" ---------------------------------

# Load the boat starts 25% under the base value: a margin of safety, so the
# position still works if the model is a quarter too optimistic.
MARGIN_OF_SAFETY = 0.25

ZONE_META = {
    "load":       {"label": "Strong buy", "short": "STRONG", "tone": "load",
                   "action": "25%+ under base value. Size up only when every load-the-boat check passes — a low price alone isn't enough."},
    "accumulate": {"label": "Accumulate", "short": "ACCUM", "tone": "accum",
                   "action": "Under base value. Start or add to a position."},
    "fair":       {"label": "Fair", "short": "FAIR", "tone": "fair",
                   "action": "Between base and bull. Hold; add only on strong setups."},
    "pricey":     {"label": "Pricey", "short": "PRICEY", "tone": "pricey",
                   "action": "Above the bull case. Wait for a pullback."},
}


def zone_for(price: float | None, base: float, bull: float, load_top: float | None = None) -> str | None:
    if not price or not base or base <= 0:
        return None
    if price <= (load_top if load_top else base * (1 - MARGIN_OF_SAFETY)):
        return "load"
    if price <= base:
        return "accumulate"
    if price <= bull:
        return "fair"
    return "pricey"


def build_zones(price: float | None, base: float, bull: float, load_top: float | None = None,
                meta: dict | None = None) -> dict:
    """The four zones in dollars, today's zone, and how far to the next buy zone."""
    load_top = load_top if load_top else base * (1 - MARGIN_OF_SAFETY)
    current = zone_for(price, base, bull, load_top)
    meta = meta or ZONE_META
    rows = [
        dict(meta["pricey"], key="pricey", lo=bull, hi=None,
             range_fmt=f"Above {_fmt_price(bull)}"),
        dict(meta["fair"], key="fair", lo=base, hi=bull,
             range_fmt=f"{_fmt_price(base)} – {_fmt_price(bull)}"),
        dict(meta["accumulate"], key="accumulate", lo=load_top, hi=base,
             range_fmt=f"{_fmt_price(load_top)} – {_fmt_price(base)}"),
        dict(meta["load"], key="load", lo=None, hi=load_top,
             range_fmt=f"Under {_fmt_price(load_top)}"),
    ]
    for r in rows:
        r["current"] = r["key"] == current
    to_buy = None
    if price and current in ("fair", "pricey"):
        to_buy = {"price": base, "price_fmt": _fmt_price(base),
                  "pct": base / price - 1, "pct_fmt": f"{(base / price - 1) * 100:.0f}%"}
    return {"current": current, "meta": meta.get(current) if current else None,
            "rows": rows, "load_top": load_top, "accum_top": base, "bull": bull,
            "to_buy_zone": to_buy}


def implied_growth(price: float | None, power: float | None, shares: float | None,
                   sales_based: bool = False, drift: float | None = None,
                   cash_ps: float = 0.0) -> float | None:
    """Growth today's price needs under the model's own pricing rule.

    Solves power * (1 + g) * fair_multiple(g) / shares = price. The fair
    multiple rises with growth (capped), so a richer price needs faster
    growth — this turns "it's expensive" into a number you can judge.
    """
    if not price or not power or not shares or power <= 0:
        return None
    mult = _base_ps if sales_based else _base_multiple
    k = 1 / (1 + drift) if drift is not None else 1.0
    f = lambda g: power * (1 + g) * k * mult(g) / shares + (cash_ps or 0.0)
    lo, hi = -0.95, 20.0
    if f(lo) >= price:
        return lo
    if f(hi) <= price:
        return hi
    for _ in range(80):
        mid = (lo + hi) / 2
        if f(mid) < price:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# One-year growth above this means today's earnings are too small for the
# model to explain the price; the number itself stops meaning anything.
IMPLIED_GROWTH_SANE = 1.0


def required_earnings(price: float | None, targets: dict) -> dict | None:
    """What today's price assumes, stated as earnings rather than a growth rate:
    the earnings per share the price equals at the model's top fair multiple.

    Used when the one-year implied growth is meaningless (TSLA, Dec 2026:
    "+1,450% a year" from a trough in earnings)."""
    if not price or targets.get("sales_based") or not targets.get("power") or not targets.get("shares"):
        return None
    top = _base_multiple(_GROWTH_MAX)
    cash_ps = targets.get("net_cash_ps") or 0.0
    need = max(price - cash_ps, 0.0) / top
    now = targets["power"] / targets["shares"]
    if now <= 0:
        return None
    label = "earnings" if targets.get("basis_key") == "earnings" else "free cash flow"
    return {"per_share": need, "now": now, "times": need / now, "multiple": top, "label": label,
            "text": (f"At {_fmt_price(price)}, the price equals {label} of {_fmt_price(need)} a share at {top:.0f}x — "
                     f"the highest fair multiple this model gives any company — {need / now:.1f}× the "
                     f"{_fmt_price(now)} a share it makes now. The one-year growth figure isn't meaningful here: "
                     f"today's {label} {'is' if label == 'free cash flow' else 'are'} too small for this model to explain the price.")}


def buy_plan(base: float, load_top: float | None = None) -> list[dict]:
    """A three-step ladder through the buy zones: 25% / 25% / 50%."""
    load_top = load_top if load_top else base * (1 - MARGIN_OF_SAFETY)
    steps = [("Starter", 0.25, base), ("Add", 0.25, (base + load_top) / 2),
             ("Third buy", 0.50, load_top)]
    return [{"label": label, "weight": w, "weight_pct": f"{w * 100:.0f}%",
             "price": px, "price_fmt": _fmt_price(px)} for label, w, px in steps]


# --- Valuation against its own past ------------------------------------------

def _ema(values: list[float], n: int) -> list[float]:
    k, out = 2 / (n + 1), []
    for v in values:
        out.append(v if not out else v * k + out[-1] * (1 - k))
    return out


def _rsi(closes: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [max(closes[i] - closes[i - 1], 0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(closes)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def _extend_per_share(points: list, data: dict, key: str) -> list:
    """Fill fiscal years the valuation history doesn't reach.

    The valuation history can carry only the last few fiscal years (KLAC had
    three after its 2026 split), which cut the "own history" to its most
    recent, most expensive stretch. Earlier years come from the 20-year SEC
    history: net income (or free cash flow) over split-adjusted diluted
    shares. Where both sources cover a year they must agree: their ratio is
    measured on the overlap and applied (snapped to a split ratio when it is
    one), and with no agreement the older years are left out, not guessed.
    """
    rows = [r for r in (data.get("business_history") or []) if isinstance(r, dict) and r.get("period_end")]
    derived = {}
    for r in rows:
        sh = r.get("diluted_shares")
        if not isinstance(sh, (int, float)) or sh <= 0:
            continue
        if key == "pfcf":
            cfo, capex = r.get("cfo"), r.get("capex")
            v = (cfo - abs(capex)) if isinstance(cfo, (int, float)) and isinstance(capex, (int, float)) else None
        else:
            v = r.get("net_income")
        if isinstance(v, (int, float)) and v > 0:
            derived[str(r["period_end"])[:10]] = v / sh
    if not derived:
        return points
    have = dict(points)
    first = min(have) if have else None
    overlap = [have[e] / derived[e] for e in have if e in derived and derived[e] > 0]
    factor = 1.0
    if overlap:
        import history_extras
        factor = history_extras._snap(sorted(overlap)[len(overlap) // 2])
        if not (0.8 <= factor <= 1.25) and factor not in (2, 3, 4, 5, 10, 15, 20, 0.5, 0.1):
            return points            # the two sources disagree: don't splice
    elif have:
        return points                # nothing to calibrate against
    out = list(points)
    for end, v in derived.items():
        if end not in have and (first is None or end < first):
            out.append((end, v * factor))
    return out


def multiple_history(data: dict, bars: dict | None, basis_key: str = "earnings") -> dict:
    """Daily P/E (or P/FCF) over the last five years and where today ranks.

    Per-share earnings come from the fiscal year ends in the valuation
    history (price / multiple at each year end); every trading day is then
    priced against the most recent fiscal year in effect.
    """
    out = {"available": False}
    vh = data.get("valuation_history") or {}
    valuation = data.get("valuation") or {}
    key = "pfcf" if basis_key == "fcf" else "pe"
    today_mult = valuation.get(key)
    if not isinstance(today_mult, (int, float)) or today_mult <= 0 or not bars:
        return out
    per_share = []
    for r in vh.get("rows") or []:
        if r.get("is_today") or not r.get("period_end"):
            continue
        m, px = r.get(key), r.get("price")
        if isinstance(m, (int, float)) and m > 0 and isinstance(px, (int, float)) and px > 0:
            per_share.append((str(r["period_end"])[:10], px / m))
    per_share = _extend_per_share(per_share, data, key)
    if not per_share:
        return out
    per_share.sort()
    from datetime import datetime, timezone
    ts, closes = bars.get("timestamps") or [], bars.get("closes") or []
    series = []
    for t, c in zip(ts, closes):
        if not c:
            continue
        day = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
        eps = None
        for end, v in per_share:
            if end <= day:
                eps = v
        if eps and eps > 0:
            series.append((t, c / eps))
    if len(series) < 60:
        return out
    vals = sorted(v for _, v in series)
    below = sum(1 for v in vals if v < today_mult)
    pct = below / len(vals)
    median = vals[len(vals) // 2]
    lo, hi = vals[int(len(vals) * 0.1)], vals[int(len(vals) * 0.9)]
    price = valuation.get("price")
    at_median = price * median / today_mult if isinstance(price, (int, float)) and price > 0 else None
    step = max(1, len(series) // 120)
    spark = [round(v, 2) for _, v in series[::step]]
    label = "P/FCF" if key == "pfcf" else "P/E"
    if pct >= 0.8:
        read = f"Pricier than {pct:.0%} of the last {len(series) // 252 or 1} years' trading days."
    elif pct <= 0.2:
        read = f"Cheaper than {1 - pct:.0%} of the last {len(series) // 252 or 1} years' trading days."
    else:
        read = f"Middle of its own range: pricier than {pct:.0%} of past days."
    return {"available": True, "label": label, "today": today_mult,
            "today_fmt": f"{today_mult:.1f}x", "percentile": pct,
            "percentile_fmt": f"{pct * 100:.0f}", "median": median,
            "median_fmt": f"{median:.1f}x", "low_fmt": f"{lo:.1f}x", "high_fmt": f"{hi:.1f}x",
            "low": lo, "high": hi,
            "price_at_median": at_median, "price_at_median_fmt": _fmt_price(at_median),
            "spark": spark, "spark_min": min(spark), "spark_max": max(spark),
            "series": vals, "years": round(len(series) / 252, 1), "read": read}


# --- When the cash model can't explain the stock at all ---------------------
#
# The model above prices a business on today's earnings (or cash) at a
# growth-scaled multiple capped at 32x. That is a sound value-investor yardstick
# and the right one for most companies. For a company the market prices on a
# distant future (Tesla at ~380x free cash flow) it lands far below every price
# the stock has traded at for years: a "buy at $42" ladder for a $405 stock is
# true to the arithmetic and useless as a plan.
#
# So when the model's base value sits under half the 52-week low, the ladder is
# anchored on the company's OWN valuation history instead: buy where it has been
# cheap for itself, load the boat where it has rarely been, pricey where it has
# rarely been dearer. The page says so plainly and keeps the model's number as a
# warning. Nothing here makes such a stock "cheap"; it says when it is cheap by
# its own standards.

HISTORY_SWITCH = 0.5          # model base under half the 52-week low → history anchor
HISTORY_PCT = {"load": 0.15, "accum": 0.50, "bull": 0.85}

HISTORY_ZONE_META = {
    "load":       {"label": "Strong buy", "short": "STRONG", "tone": "load",
                   "action": "As cheap as it has been on 15% of days in its own history. Size up only when every load-the-boat check passes — a low price alone isn't enough."},
    "accumulate": {"label": "Accumulate", "short": "ACCUM", "tone": "accum",
                   "action": "Cheaper than its usual (median) valuation. Start or add to a position."},
    "fair":       {"label": "Fair", "short": "FAIR", "tone": "fair",
                   "action": "Between its usual valuation and its rich end. Hold; add only on strong setups."},
    "pricey":     {"label": "Pricey", "short": "PRICEY", "tone": "pricey",
                   "action": "Dearer than 85% of its own history. Wait for a pullback."},
}


def _quantile(vals: list[float], q: float) -> float:
    vals = sorted(vals)
    i = max(0, min(len(vals) - 1, int(round(q * (len(vals) - 1)))))
    return vals[i]


def history_anchor(targets: dict, hist: dict | None, rng: dict | None, price: float | None) -> dict | None:
    """History-anchored levels when the cash model is far below every recent
    price, else None. Needs at least two years of the company's own multiple."""
    if not (targets.get("available") and hist and hist.get("available") and rng and price):
        return None
    if targets["base"] >= rng["low"] * HISTORY_SWITCH or (hist.get("years") or 0) < 2:
        return None
    series = hist.get("series") or []
    today = hist.get("today")
    if len(series) < 250 or not today:
        return None
    at = lambda m: price * m / today                       # price at that multiple, today's earnings
    load, accum, bull = (at(_quantile(series, HISTORY_PCT[k])) for k in ("load", "accum", "bull"))
    if not (0 < load < accum < bull):
        return None
    return {"method": "history", "load_top": load, "accum_top": accum, "bull": bull,
            "label": hist["label"], "years": hist["years"],
            "model_base": targets["base"], "model_base_fmt": _fmt_price(targets["base"]),
            "note": (f"The cash-flow model values this company at about {_fmt_price(targets['base'])} a share, "
                     f"less than half of anything it has traded at in a year — the market prices it on growth "
                     f"far beyond today's {targets['basis']}. So these zones use its own {hist['label']} history "
                     f"over {hist['years']} years: cheap or dear by its own standards, not by the model's.")}


def ladder_levels(targets: dict, hist: dict | None, rng: dict | None, price: float | None,
                  data: dict | None = None, bars: dict | None = None) -> dict | None:
    """The levels the ladder, badges, scans and alerts use.

    • The cash-flow model far below every recent price → own history only
      (history_anchor, unchanged: the TSLA case).
    • Both the model and 2+ years of its own multiple available → the
      middle of the two, level by level (load, accumulate top, bull). One
      strict model alone put a quality compounder's buy zone where it almost
      never trades (KLAC: buy under ~$88 while its own usual P/E said ~$158).
    • A method whose buy-zone months did worse than buying every month for
      this stock (buy_price.scorecard) sits out, as on the buy-price card.
    • Otherwise None: the model alone, as before.
    """
    anchor = history_anchor(targets, hist, rng, price)
    if anchor:
        return anchor
    if not (targets.get("available") and hist and hist.get("available") and price):
        return None
    series, today = hist.get("series") or [], hist.get("today")
    if (hist.get("years") or 0) < 2 or len(series) < 250 or not today:
        return None
    at = lambda m: price * m / today
    h = {"load_top": at(_quantile(series, HISTORY_PCT["load"])), "accum_top": at(_quantile(series, HISTORY_PCT["accum"])),
         "bull": at(_quantile(series, HISTORY_PCT["bull"]))}
    mdl = {"load_top": targets["base"] * (1 - MARGIN_OF_SAFETY), "accum_top": targets["base"], "bull": targets["bull"]}
    if not (0 < h["load_top"] < h["accum_top"] < h["bull"]) or not (0 < mdl["load_top"] < mdl["accum_top"] <= mdl["bull"]):
        return None
    parts = {"model": mdl, "history": h}
    failed = set()
    try:
        import buy_price
        card = buy_price.scorecard(data or {}, bars, targets.get("shares"), targets.get("basis_key") or "earnings")
        failed = {m["key"] for m in card.get("methods") or [] if m.get("available") and m.get("grade") == "failed"}
    except Exception:
        card = None
    use = [k for k in ("model", "history") if k not in failed] or ["model", "history"]
    lv = {k: sum(parts[u][k] for u in use) / len(use) for k in ("load_top", "accum_top", "bull")}
    if not (0 < lv["load_top"] < lv["accum_top"] < lv["bull"]):
        return None
    names = {"model": "cash-flow model", "history": f"own {hist['label']} history ({hist['years']} yrs)"}
    dropped = [names[k] for k in ("model", "history") if k not in use]
    return {"method": "blend", **lv, "label": hist["label"], "years": hist["years"], "used": use,
            "model_base": mdl["accum_top"], "model_base_fmt": _fmt_price(mdl["accum_top"]),
            "history_base": h["accum_top"], "history_base_fmt": _fmt_price(h["accum_top"]),
            "basis_text": " + ".join(names[k] for k in use),
            "note": (f"Fair value is the middle of the cash-flow model ({_fmt_price(mdl['accum_top'])}) and "
                     f"{(targets.get('ticker') + chr(39) + 's') if targets.get('ticker') else 'its'} own usual {hist['label']} over {hist['years']} years "
                     f"({_fmt_price(h['accum_top'])}); the bull and load-the-boat lines are averaged the same way."
                     if len(use) == 2 else
                     f"Uses the {names[use[0]]} only: the {dropped[0]}'s buy zones did worse than buying every "
                     f"month for this stock, so it sits out.")}


# --- Timing: is the daily chart turning up? ---------------------------------

def trend_check(bars: dict | None) -> dict:
    """Four daily-chart checks a buy in a value zone should wait for."""
    closes = [c for c in (bars or {}).get("closes") or [] if c]
    lows = [x for x in (bars or {}).get("lows") or [] if x]
    if len(closes) < 40:
        return {"available": False, "score": 0, "checks": []}
    e9, e20 = _ema(closes, 9), _ema(closes, 20)
    rsi = _rsi(closes)
    last, r_now, r_prev = closes[-1], rsi[-1], rsi[-4]
    recent_low = min(lows[-3:]) if len(lows) >= 23 else None
    prior_low = min(lows[-23:-3]) if len(lows) >= 23 else None
    checks = [
        {"label": "Above the 9-day EMA", "ok": last > e9[-1],
         "detail": f"{_fmt_price(last)} vs {_fmt_price(e9[-1])}"},
        {"label": "9 EMA over 20 EMA", "ok": e9[-1] > e20[-1],
         "detail": f"{_fmt_price(e9[-1])} vs {_fmt_price(e20[-1])}"},
        {"label": "RSI recovering", "ok": bool(r_now and r_prev and r_now > 40 and r_now > r_prev),
         "detail": f"RSI {r_now:.0f}" if r_now else "—"},
        {"label": "No new 20-day low", "ok": bool(recent_low and prior_low and recent_low > prior_low),
         "detail": "Higher low holding" if (recent_low and prior_low and recent_low > prior_low) else "Still making lows"},
    ]
    score = sum(1 for c in checks if c["ok"])
    return {"available": True, "score": score, "checks": checks,
            "confirmed": score >= 3}


SPLIT_SPREAD = 0.6     # same threshold the report card uses for "the methods are far apart"


def methods_split(model_base, history_base, price=None) -> dict | None:
    """The two valuation methods too far apart to trust the middle.

    The buy zones sit halfway between the cash-flow model and the stock's own
    history. When those are 60%+ apart, or one says cheap and the other
    expensive, "deep value" is the average of two answers that don't agree:
    DELL in Dec 2026 read "Load the boat" on $938 vs $476."""
    try:
        m, h = float(model_base or 0), float(history_base or 0)
    except (TypeError, ValueError):
        return None
    if m <= 0 or h <= 0:
        return None
    spread = max(m, h) / min(m, h) - 1
    opposite = bool(price) and (m > price * 1.03 and h < price * 0.97 or h > price * 1.03 and m < price * 0.97)
    if spread <= SPLIT_SPREAD and not opposite:
        return None
    return {"model": m, "history": h, "spread": spread, "opposite": opposite,
            "model_fmt": _fmt_price(m), "history_fmt": _fmt_price(h)}


def load_signal(zone: str | None, trend: dict, split: dict | None = None) -> dict:
    """Value (zone) and timing (trend) together. When the two valuation
    methods disagree badly, a cheap zone reads as uncertain, not as a buy."""
    confirmed = bool(trend.get("confirmed"))
    if split and zone in ("load", "accumulate"):
        why = ("one says cheap, the other expensive" if split["opposite"]
               else f"{split['spread']:.0%} apart")
        return {"key": "split", "title": "Looks cheap — but the methods disagree", "tone": "fair",
                "text": (f"The cash-flow model says {split['model_fmt']}, its own history {split['history_fmt']} "
                         f"({why}). The buy zone is the middle of two answers that don't agree, so the discount "
                         "is uncertain. If you buy, keep it starter-size until they line up.")}
    if zone == "load":
        return ({"key": "load", "title": "Deep value — chart turning up", "tone": "load",
                 "text": ("Deep value on this model and the daily chart is turning up. Whether it qualifies "
                          "as load the boat is decided by the seven checks on the Buy targets card.")} if confirmed else
                {"key": "load-wait", "title": "Load zone — wait for the turn", "tone": "accum",
                 "text": "The price is deep value, but the daily chart is still falling. Scale in or wait for the turn."})
    if zone == "accumulate":
        return ({"key": "buy", "title": "Buy signal", "tone": "accum",
                 "text": "Under base value and the daily trend is confirming. A good spot to start or add."} if confirmed else
                {"key": "accum-wait", "title": "In the buy zone — timing not there yet", "tone": "fair",
                 "text": "The price is right; the chart isn't. Set the alert, wait for the daily trend to turn."})
    if zone == "fair":
        return {"key": "hold", "title": "Fair value — hold", "tone": "fair",
                "text": "Not cheap. Own it if you have it; add only on a strong setup."}
    if zone == "pricey":
        return {"key": "wait", "title": "Too pricey — wait", "tone": "pricey",
                "text": "You'd be paying more than the bull case. Let the price come to you."}
    return {"key": "none", "title": "No signal", "tone": "fair", "text": "Targets unavailable."}


def zone_summary(data: dict, ticker: str, bars: dict | None = None) -> dict:
    """Compact zones for the chart, watchlist and daily scan."""
    t = build_targets(data, ticker)
    if not t.get("available") or not t.get("price"):
        return {"available": False, "ticker": ticker}
    lv = ladder_levels(t, multiple_history(data, bars, t["basis_key"]) if bars else None,
                       trading_range(bars), t["price"], data, bars)
    anchor = lv if lv and lv["method"] == "history" else None
    base, bull, load_top = ((lv["accum_top"], lv["bull"], lv["load_top"]) if lv
                            else (t["base"], t["bull"], None))
    z = build_zones(t["price"], base, bull, load_top)
    trend = trend_check(bars) if bars else {"available": False}
    split = (methods_split(lv.get("model_base"), lv.get("history_base"), t["price"])
             if lv and lv.get("method") == "blend" else None)
    sig = load_signal(z["current"], trend, split) if bars else None
    return {"available": True, "ticker": ticker, "price": t["price"],
            "zone": z["current"], "zone_label": ZONE_META[z["current"]]["label"],
            "load_top": round(z["load_top"], 2), "accum_top": round(base, 2),
            "bull": round(bull, 2), "bear": round(t["bear"], 2),
            "method": lv["method"] if lv else "model",
            "basis": (f"own {anchor['label']} history ({anchor['years']} yrs)" if anchor
                      else lv["basis_text"] if lv else t["basis"]),
            "signal": sig, "trend": trend if bars else None, "fcf_surge": t.get("fcf_surge"),
            "tax_adjusted": t.get("tax_adjusted"), "cyclical": bool(t.get("cyclical_note")),
            "earnings_trough": t.get("earnings_trough"),
            # Each method's own fair value, so a reader can see whether they agree.
            "model_base": round(t["base"], 2) if t.get("base") else None,
            "history_base": (lv.get("history_base") if lv and lv.get("method") == "blend"
                             else lv.get("accum_top") if lv and lv.get("method") == "history" else None),
            "methods_used": (lv.get("used") if lv and lv.get("method") == "blend"
                             else ["history"] if anchor else ["model"])}


def restate_zone(summary: dict, price: float) -> dict:
    """A cached zone summary re-read at a new price (levels unchanged)."""
    zone = zone_for(price, summary["accum_top"], summary["bull"], summary.get("load_top"))
    if zone is None:
        return summary
    out = dict(summary, price=price, zone=zone, zone_label=ZONE_META[zone]["label"])
    if summary.get("trend"):
        split = (methods_split(summary.get("model_base"), summary.get("history_base"), price)
                 if summary.get("method") == "blend" else None)
        out["signal"] = load_signal(zone, summary["trend"], split)
    return out


def build_flags(data: dict) -> list[dict]:
    """Scorecard metrics as green/red/gray factor flags, grouped by section."""
    groups = []
    for section in data.get("sections") or []:
        rows = []
        for m in section.get("rows") or []:
            passed = m.get("passed")
            status = "pass" if passed is True else ("fail" if passed is False else "na")
            rows.append({
                "key": m.get("key"), "label": m.get("label"),
                "value": m.get("value") or "—", "status": status,
            })
        if rows:
            groups.append({"name": section.get("name") or "Factors", "rows": rows})
    return groups


def build_thesis(data: dict, ticker: str, basis: str = "auto", bars: dict | None = None,
                 ath_bars: dict | None = None) -> dict:
    """Assemble everything the Thesis view needs. Never raises."""
    ticker = (ticker or "").upper().strip()
    try:
        valuation = data.get("valuation") or {}
        price = valuation.get("price")
        price = float(price) if isinstance(price, (int, float)) and price > 0 else None
        targets = build_targets(data, ticker, basis=basis)
        value = {"available": False}
        if targets.get("available") and price:
            rng = trading_range(bars)
            hist = multiple_history(data, bars, targets["basis_key"])
            lv = ladder_levels(dict(targets, ticker=ticker), hist, rng, price, data, ath_bars or bars)
            anchor = lv if lv and lv["method"] == "history" else None
            blend = lv if lv and lv["method"] == "blend" else None
            z_base, z_bull, z_load = ((lv["accum_top"], lv["bull"], lv["load_top"]) if lv
                                      else (targets["base"], targets["bull"], None))
            zones = build_zones(price, z_base, z_bull, z_load, HISTORY_ZONE_META if anchor else None)
            ig = implied_growth(price, targets["power"], targets.get("shares"), targets["sales_based"],
                                targets.get("share_drift"), targets.get("net_cash_ps") or 0.0)
            trend = trend_check(bars)
            for r in zones["rows"]:
                lo, hi = r["lo"], r["hi"]
                inside = lambda p: p is not None and (lo is None or p > lo) and (hi is None or p <= hi)
                r["marks"] = []
                if rng and inside(rng["high"]):
                    r["marks"].append({"key": "high", "text": f"52-wk high {rng['high_fmt']}"})
                if rng and inside(rng["low"]):
                    r["marks"].append({"key": "low", "text": f"52-wk low {rng['low_fmt']}"})
            value = {
                "available": True,
                "range": rng,
                "cautions": model_cautions(_history_series(data), price, targets.get("shares"),
                                           data.get("currency"), targets.get("cyclical_note")),
                "anchor": anchor,
                "blend": blend,
                "zones": zones,
                "implied_growth": ig,
                "implied_growth_fmt": ("Not meaningful" if ig is not None and (ig > IMPLIED_GROWTH_SANE or targets.get("earnings_trough"))
                                       else f"{ig * 100:+.0f}%" if ig is not None else "—"),
                "implied_growth_raw_fmt": (f"{ig * 100:+.0f}%" if ig is not None else "—"),
                "required_earnings": (required_earnings(price, targets)
                                      if ig is not None and (ig > IMPLIED_GROWTH_SANE or targets.get("earnings_trough")) else None),
                "earnings_trough": targets.get("earnings_trough"),
                "history_growth_fmt": (f"{_revenue_cagr_raw(_history_series(data)) * 100:+.0f}%"
                                       if (_revenue_cagr_raw(_history_series(data)) or 0) > _GROWTH_MAX
                                       else targets["growth_pct"]),
                "growth_capped": (_revenue_cagr_raw(_history_series(data)) or 0) > _GROWTH_MAX,
                "growth_gap": (ig - targets["growth"]) if ig is not None else None,
                "plan": buy_plan(z_base, z_load),
                "history": hist,
                "trend": trend,
                "track": backtest(data, bars, targets.get("shares")),
                "map": price_map(price, bars, ath_bars,
                                 {"accum_top": z_base, "bull": z_bull, "load_top": z_load}),
                "signal": load_signal(zones["current"], trend,
                                      methods_split(blend.get("model_base"), blend.get("history_base"), price)
                                      if blend else None),
                "model": {"power": targets["power"], "shares": targets.get("shares"),
                          "zone": zones["current"], "accum_top": z_base,
                          "load_top": zones["load_top"], "bull": z_bull,
                          "method": lv["method"] if lv else "model",
                          "growth": targets["growth"], "sales_based": targets["sales_based"],
                          "drift": targets.get("share_drift") or 0.0, "cash_ps": targets.get("net_cash_ps") or 0.0,
                          "pe": valuation.get("pe"),
                          "price": price, "mos": MARGIN_OF_SAFETY},
            }
        if value.get("available"):
            value["pro"] = _pro_lens(data, ticker, targets, price)
        ends = [str(r.get("period_end"))[:10] for r in (data.get("history") or [])
                if isinstance(r, dict) and r.get("period_end")]
        last_bar = None
        if bars and bars.get("timestamps"):
            from datetime import datetime as _dt, timezone as _tz
            last_bar = _dt.fromtimestamp(bars["timestamps"][-1], _tz.utc).strftime("%b %-d, %Y")
        sources = {
            "price": valuation.get("price_source") or {"live": False, "source": "Finnhub",
                                                       "note": "From the last data load"},
            "fiscal_year_end": max(ends) if ends else None,
            "uses_ttm": bool(targets.get("uses_ttm")),
            "basis": targets.get("basis") or "",
            "bars_through": last_bar,
            "shares": (_cover_shares(data) or (None, "Finnhub shares outstanding"))[1],
        }
        try:
            import historical_multiples
            hist_mult = historical_multiples.build(data, ath_bars or bars, price)
        except Exception:
            logger.debug("historical multiples failed for %s", ticker, exc_info=True)
            hist_mult = {"available": False, "reason": "Couldn't build the history right now."}
        try:
            import industry_models
            ind_model = industry_models.build(data, ticker, price, ath_bars or bars,
                                              shares=(_cover_shares(data) or (None, ""))[0])
        except Exception:
            logger.debug("industry model failed for %s", ticker, exc_info=True)
            ind_model = {"available": False, "kind": "standard", "metrics": [], "limitations": [], "missing": []}
        return {
            "ticker": ticker,
            "company_name": data.get("company_name") or ticker,
            "historical_multiples": hist_mult,
            "industry_model": ind_model,
            "sources": sources,
            "sector": data.get("sector") or "",
            "industry": data.get("industry") or "",
            "price": price,
            "price_fmt": _fmt_price(price),
            "change_pct": valuation.get("change_pct"),
            "score": data.get("normalized_score"),
            "coverage": data.get("total_possible"),
            "industry_rubric": data.get("industry_rubric"),
            "coverage_note": data.get("coverage_note"),
            "evaluated": data.get("scored_metrics"),
            "metric_count": data.get("total_metrics"),
            "verdict": data.get("verdict") or "",
            "verdict_class": data.get("verdict_class") or "",
            "targets": targets,
            "value": value,
            "flags": build_flags(data),
            "red_flags": data.get("red_flags") or [],
            "error": data.get("error"),
        }
    except Exception as exc:
        logger.exception("thesis build failed for %s", ticker)
        return {"ticker": ticker, "company_name": ticker, "price": None,
                "price_fmt": "—", "score": None, "verdict": "", "verdict_class": "",
                "targets": {"available": False, "note": str(exc)},
                "value": {"available": False},
                "flags": [], "red_flags": [], "error": str(exc)}


def _pro_lens(data: dict, ticker: str, targets: dict, price: float) -> dict:
    """The Pro lens (pro_lens.py) on the same inputs as the zones."""
    try:
        from pro_lens import build_pro_lens
        ttm = _ttm_values(ticker)
        hist = _history_series(data)
        h, t = _revenue_cagr_raw(hist), ttm.get("revenue_growth")
        delivered = (h + t) / 2 if h is not None and t is not None else (h if h is not None else t)
        return build_pro_lens(hist, ttm, price, targets.get("shares"),
                              targets.get("net_cash_ps") or 0.0, delivered)
    except Exception as exc:
        logger.debug("pro lens unavailable for %s: %s", ticker, exc)
        return {"available": False}


# --- Peers: what similar companies trade at ---------------------------------

_NASDAQ_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                   "Accept": "application/json, text/plain, */*",
                   "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
_NASDAQ_SCREEN: dict = {}
_NASDAQ_PE: dict = {}


def _nasdaq_num(v) -> float | None:
    if isinstance(v, dict):
        v = v.get("value")
    try:
        f = float(str(v).replace("$", "").replace(",", "").replace("x", "").strip())
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _nasdaq_get(url: str, get=None):
    if get is None:
        import requests
        get = requests.get
    resp = get(url, headers=_NASDAQ_HEADERS, timeout=10)
    if getattr(resp, "status_code", 200) != 200:
        raise RuntimeError(f"HTTP {resp.status_code}")
    return resp.json()


def nasdaq_screener(get=None) -> list[dict]:
    """Every US listing with sector, industry and market cap; one call a day."""
    import time as _t
    hit = _NASDAQ_SCREEN.get("rows")
    if hit and _t.time() - hit[0] < 86400:
        return hit[1]
    try:
        payload = _nasdaq_get("https://api.nasdaq.com/api/screener/stocks?tableonly=true&download=true", get)
        rows = ((payload or {}).get("data") or {}).get("rows") or []
    except Exception as exc:
        logger.debug("nasdaq screener unavailable: %s", exc)
        return hit[1] if hit else []
    if rows:
        _NASDAQ_SCREEN["rows"] = (_t.time(), rows)
    return rows


def nasdaq_peers(ticker: str, limit: int = 8, rows=None) -> list[str]:
    """The largest US companies in the same Nasdaq industry. Used when
    Finnhub's peer list is unavailable (its rate limit blanked "Vs. peers")."""
    rows = nasdaq_screener() if rows is None else rows
    t = ticker.upper()
    me = next((r for r in rows if str(r.get("symbol", "")).upper() == t), None)
    if not me or not me.get("industry"):
        return []
    same = []
    for r in rows:
        sym = str(r.get("symbol", "")).upper().strip()
        if (not sym or sym == t or r.get("industry") != me.get("industry")
                or not sym.isalpha() or (r.get("country") or "United States") != "United States"):
            continue
        cap = _nasdaq_num(r.get("marketCap"))
        if cap and cap > 0:
            same.append((cap, sym))
    same.sort(reverse=True)
    return [sym for _cap, sym in same[:limit]]


def nasdaq_peer_metrics(symbol: str, get=None) -> dict:
    """Nasdaq's trailing P/E for one company, in Finnhub's field name."""
    import time as _t
    hit = _NASDAQ_PE.get(symbol)
    if hit and _t.time() - hit[0] < 12 * 3600:
        return hit[1]
    out = {}
    try:
        payload = _nasdaq_get(f"https://api.nasdaq.com/api/quote/{symbol}/summary?assetclass=stocks", get)
        summary = ((payload or {}).get("data") or {}).get("summaryData") or {}
        pe = _nasdaq_num(summary.get("PERatio"))
        if pe and pe > 0:
            out["peTTM"] = pe
    except Exception as exc:
        logger.debug("nasdaq summary unavailable for %s: %s", symbol, exc)
    if out:
        if len(_NASDAQ_PE) > 500:
            _NASDAQ_PE.clear()
        _NASDAQ_PE[symbol] = (_t.time(), out)
    return out


def _fill_peer_metrics(symbol: str) -> dict:
    """Nasdaq first (it answers from Render), then Yahoo."""
    return nasdaq_peer_metrics(symbol) or yahoo_peer_metrics(symbol)


def fetch_peers(ticker: str, limit: int = 8) -> list[str]:
    """Finnhub's peer list (same industry), without the ticker itself."""
    import json
    import os
    import time as _t
    store = f"peers:{ticker}"

    def saved() -> list[str]:
        # An industry's peer list barely changes, so the last good answer is
        # kept for 30 days: Finnhub's rate limit used to blank "Vs. peers"
        # and the report card's peer table whenever it hit.
        try:
            from database import get_setting
            raw = get_setting(store)
            if raw:
                d = json.loads(raw)
                if _t.time() - float(d.get("t", 0)) < 30 * 86400:
                    return list(d.get("v") or [])[:limit]
        except Exception:
            pass
        return []

    def fallback() -> list[str]:
        return saved() or nasdaq_peers(ticker, limit)

    key = os.environ.get("FINNHUB_API_KEY", "").strip()
    if not key:
        return fallback()
    try:
        import intel_engine
        if intel_engine._fh_is_rate_limited():
            return fallback()
        url = f"https://finnhub.io/api/v1/stock/peers?symbol={ticker}&grouping=industry&token={key}"
        with intel_engine._fh_urlopen(url, timeout=8) as resp:
            rows = json.loads(resp.read().decode() or "[]") or []
    except Exception as exc:
        logger.debug("peers unavailable for %s: %s", ticker, exc)
        return fallback()
    out = []
    for p in rows if isinstance(rows, list) else []:
        p = str(p or "").upper().strip()
        if p and p != ticker and "." not in p and p not in out:
            out.append(p)
    out = out[:limit]
    if out:
        try:
            from database import set_setting
            set_setting(store, json.dumps({"t": _t.time(), "v": out}))
        except Exception:
            pass
        return out
    return fallback()


def _median(vals: list[float]) -> float | None:
    v = sorted(vals)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


# A P/E this high means profit is close to zero, not that the stock is
# 100x dearer than a peer on 37x: compare on cash flow (or sales) instead.
_PE_MEANINGFUL_MAX = 150.0
_PEER_METRICS = (("pe", "P/E", ("peTTM", "peExclExtraTTM")),
                 ("pfcf", "P/FCF", ("pfcfShareTTM",)),
                 ("ps", "P/S", ("psTTM",)))


def _metric_value(m: dict, fields) -> float | None:
    for f in fields:
        v = m.get(f)
        if isinstance(v, (int, float)) and 0 < v < 300:
            return float(v)
    return None


_YAHOO_PEER: dict = {}
_YAHOO_PEER_TTL = 12 * 3600


def yahoo_peer_metrics(symbol: str, info_fn=None) -> dict:
    """Yahoo's multiples in Finnhub's field names: peTTM, psTTM, pfcfShareTTM,
    revenueGrowthTTMYoy (percent). Empty dict when Yahoo has nothing."""
    import time as _t
    hit = _YAHOO_PEER.get(symbol)
    if hit and _t.time() - hit[0] < _YAHOO_PEER_TTL:
        return hit[1]
    try:
        if info_fn is None:
            import yfinance as yf
            info = yf.Ticker(symbol).info or {}
        else:
            info = info_fn(symbol) or {}
    except Exception as exc:
        logger.debug("yahoo peer metrics unavailable for %s: %s", symbol, exc)
        info = {}

    def num(k):
        v = info.get(k)
        return float(v) if isinstance(v, (int, float)) and v == v else None
    out = {}
    if num("trailingPE"):
        out["peTTM"] = num("trailingPE")
    if num("priceToSalesTrailing12Months"):
        out["psTTM"] = num("priceToSalesTrailing12Months")
    cap, fcf = num("marketCap"), num("freeCashflow")
    if cap and fcf and fcf > 0:
        out["pfcfShareTTM"] = cap / fcf
    if num("revenueGrowth") is not None:
        out["revenueGrowthTTMYoy"] = num("revenueGrowth") * 100
    if out:                     # a rate-limited empty answer must not stick
        if len(_YAHOO_PEER) > 500:
            _YAHOO_PEER.clear()
        _YAHOO_PEER[symbol] = (_t.time(), out)
    return out


def peer_comparison(ticker: str, price: float | None, today_pe: float | None,
                    growth: float | None, peers: list[str] | None = None, metrics_fn=None) -> dict:
    """This company's multiple against its industry peers' median, plus the
    price it would have at the peer multiple. Growth is shown alongside,
    because a faster grower deserves some premium.

    P/E when the company's earnings are a fair yardstick; when they are near
    zero (P/E above 150x, or none) the comparison moves to price / free cash
    flow, then price / sales, so a tiny profit can't read as a 10,000% premium.
    """
    yahoo_fill = metrics_fn is None
    if metrics_fn is None:
        from finnhub_ttm import fetch_finnhub_metrics
        metrics_fn = lambda t: (fetch_finnhub_metrics(t) or {}).get("_raw_metric") or {}
    peers = fetch_peers(ticker) if peers is None else peers
    peer_m = {}

    def _one(p):
        try:
            return p, (metrics_fn(p) or {})
        except Exception:
            return p, None
    # In parallel: eight peers one after another was most of the wait.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(peers)))) as ex:
        for p, m in ex.map(_one, peers):
            if m is not None:
                peer_m[p] = m
    if yahoo_fill:
        # A rate-limited or thin Finnhub answer left peers with no multiple
        # (ADSK: "not enough comparable peers"). Fill those from Yahoo.
        thin = [p for p, m in peer_m.items()
                if not any(_metric_value(m, f) for _k, _l, f in _PEER_METRICS)]
        if thin:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=4) as ex:
                for p, m in zip(thin, ex.map(_fill_peer_metrics, thin)):
                    if m:
                        peer_m[p] = {**peer_m[p], **m}
    own = {}
    if not (today_pe and 0 < today_pe <= _PE_MEANINGFUL_MAX):
        try:
            own = metrics_fn(ticker) or {}
        except Exception:
            own = {}

    def build(key, label, fields, today):
        rows = []
        for p, m in peer_m.items():
            v = _metric_value(m, fields)
            if v is None:
                continue
            g = m.get("revenueGrowthTTMYoy")
            g5 = m.get("revenueGrowth5Y")
            rows.append({"ticker": p, key: v, "value": v, "pe": v, "pe_fmt": f"{v:.1f}x",
                         "value_fmt": f"{v:.1f}x",
                         "growth": (g / 100.0) if isinstance(g, (int, float)) else None,
                         # Multi-year rate: the like-for-like comparison for this
                         # company's own multi-year revenue trend.
                         "growth5": (g5 / 100.0) if isinstance(g5, (int, float)) else None})
        return rows, today

    chosen = None
    for key, label, fields in _PEER_METRICS:
        if key == "pe":
            today = today_pe if (today_pe and 0 < today_pe <= _PE_MEANINGFUL_MAX) else None
        else:
            today = _metric_value(own, fields)
        if not today:
            continue
        rows, today = build(key, label, fields, today)
        if len(rows) >= 3:
            chosen = (key, label, rows, today)
            break
    if chosen is None:
        rows = build("pe", "P/E", _PEER_METRICS[0][2], today_pe)[0]
        if not peers:
            why = "No peer list: Finnhub and Nasdaq didn't answer."
        else:
            why = (f"{len(peers)} industry peers found, {len(rows)} with a usable P/E "
                   "(needs 3).")
        return {"available": False, "peers": rows, "reason": why}
    key, label, rows, today = chosen
    med = _median([r["value"] for r in rows])
    gmed = _median([r["growth"] for r in rows if r["growth"] is not None])
    g5med = _median([r["growth5"] for r in rows if r.get("growth5") is not None])
    prem = today / med - 1
    at_peer = price * med / today if price else None
    ref = g5med if g5med is not None else gmed
    faster = growth is not None and ref is not None and growth > ref + 0.05
    if prem > 0.15:
        read = (f"Trades at a {prem:.0%} premium to its peers on {label}" +
                (", but it is also growing faster than them." if faster else
                 " without growing faster — a reason for caution."))
    elif prem < -0.15:
        read = (f"Trades at a {-prem:.0%} discount to its peers on {label}" +
                (" while growing faster — that's unusual." if faster else "."))
    else:
        read = f"Priced in line with its peers on {label}."
    if key != "pe":
        read = ("Its profit is too small for P/E to mean anything, so this compares "
                f"{label} instead. " + read)
    return {"available": True, "metric": key, "metric_label": label,
            "peers": sorted(rows, key=lambda r: r["value"]),
            "median_pe": med, "median_pe_fmt": f"{med:.1f}x", "today_pe_fmt": f"{today:.1f}x",
            "median_fmt": f"{med:.1f}x", "today_fmt": f"{today:.1f}x",
            "premium": prem, "premium_fmt": f"{prem * 100:+.0f}%",
            "median_growth": gmed, "median_growth5": g5med, "price_at_peer": at_peer, "price_at_peer_fmt": _fmt_price(at_peer),
            "read": read}


# --- Track record: how the zones have done for this stock --------------------

FILING_LAG_DAYS = 75     # a 10-K is public roughly 2-3 months after year end


def backtest(data: dict, bars: dict | None, shares: float | None, horizon_days: int = 365) -> dict:
    """Replay the zone model month by month over the price history, using
    only the annual filings that were public at each date, and measure the
    stock's return over the following 12 months by the zone it was in.

    Deliberately simple and honest: annual figures only (no TTM, no live
    price), today's share count (the price history is split-adjusted),
    and a small sample. It shows tendencies, not guarantees.
    """
    from datetime import datetime, timedelta, timezone
    out = {"available": False}
    hist = [r for r in (data.get("history") or []) if isinstance(r, dict) and r.get("period_end")]
    ts, closes = (bars or {}).get("timestamps") or [], (bars or {}).get("closes") or []
    if len(hist) < 3 or len(ts) < 300 or not shares:
        return out
    rows = [{"end": datetime.strptime(str(r["period_end"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc),
             "revenue": r.get("revenue_num"), "net_income": r.get("net_income_num"), "fcf": r.get("fcf_num")}
            for r in hist]
    rows.sort(key=lambda r: r["end"], reverse=True)            # newest first
    days = [datetime.fromtimestamp(t, timezone.utc) for t in ts]
    samples, last_month = [], None
    for i, (d, c) in enumerate(zip(days, closes)):
        if not c or (d.year, d.month) == last_month:
            continue
        last_month = (d.year, d.month)
        future = d + timedelta(days=horizon_days)
        if future > days[-1]:
            break
        known = [r for r in rows if r["end"] + timedelta(days=FILING_LAG_DAYS) <= d]
        if len(known) < 2:
            continue
        g = _revenue_cagr(known)
        power, basis = _earnings_power(known, g)
        if not power or basis.startswith("sales"):
            continue
        mult = _base_multiple(g)
        base = power * (1 + g) * mult / shares
        bull = power * (1 + g + _SCENARIO_G_ADJ["bull"]) * mult * _SCENARIO_MULT["bull"] / shares
        zone = zone_for(c, base, bull)
        j = next((k for k in range(i, len(days)) if days[k] >= future), None)
        if zone is None or j is None or not closes[j]:
            continue
        samples.append({"date": d.strftime("%Y-%m"), "zone": zone, "ret": closes[j] / c - 1})
    if len(samples) < 6:
        return {"available": False, "samples": len(samples)}
    by = []
    for key in ("load", "accumulate", "fair", "pricey"):
        rs = [s["ret"] for s in samples if s["zone"] == key]
        by.append({"key": key, "label": ZONE_META[key]["label"], "tone": ZONE_META[key]["tone"],
                   "months": len(rs),
                   "avg": (sum(rs) / len(rs)) if rs else None,
                   "avg_fmt": f"{sum(rs) / len(rs) * 100:+.0f}%" if rs else "—",
                   "hit": (sum(1 for r in rs if r > 0) / len(rs)) if rs else None,
                   "hit_fmt": f"{sum(1 for r in rs if r > 0) / len(rs) * 100:.0f}%" if rs else "—"})
    allr = [s["ret"] for s in samples]
    buy = [s["ret"] for s in samples if s["zone"] in ("load", "accumulate")]
    wait = [s["ret"] for s in samples if s["zone"] in ("fair", "pricey")]
    if buy and wait:
        diff = sum(buy) / len(buy) - sum(wait) / len(wait)
        read = (f"Buying in the buy zones beat buying in Fair/Pricey by {diff * 100:.0f} points a year on average."
                if diff > 0.02 else
                f"For this stock, the buy zones did NOT beat Fair/Pricey ({diff * 100:+.0f} points) — trust the zones less here."
                if diff < -0.02 else "Buy-zone and wait-zone months did about the same for this stock.")
    elif buy:
        read = "It was only ever in the buy zones over this stretch, so there is nothing to compare."
    else:
        read = "It never reached a buy zone over this stretch — the model saw it as fully priced the whole time."
    return {"available": True, "zones": by, "months": len(samples),
            "first": samples[0]["date"], "last": samples[-1]["date"],
            "avg_all_fmt": f"{sum(allr) / len(allr) * 100:+.0f}%", "read": read}


# --- Where to buy: real trading prices -----------------------------------------

def price_map(price: float | None, bars: dict | None, ath_bars: dict | None = None,
              zones: dict | None = None) -> dict:
    """Actual prices the stock trades at, with concrete entry levels.

    The value zones answer "what is it worth"; this answers "where is it
    now, where has it been, and at what price do I buy". Levels: the
    all-time high, the 52-week high and low, the 20/50/200-day EMAs and the
    recent swing low. Levels below today are pullback entries; EMAs above
    today are reclaim triggers (wait for a close back above).
    """
    from datetime import datetime, timezone
    closes = [c for c in (bars or {}).get("closes") or [] if c]
    if not price or len(closes) < 60:
        return {"available": False}
    ts = (bars or {}).get("timestamps") or []
    raw_closes = (bars or {}).get("closes") or []
    highs, lows = clean_extremes((bars or {}).get("highs") or raw_closes,
                                 (bars or {}).get("lows") or raw_closes, raw_closes)

    def when(t):
        try:
            return datetime.fromtimestamp(t, timezone.utc).strftime("%b %Y")
        except Exception:
            return ""
    # All-time high: monthly "max" history when available, else the daily set.
    src_h = (ath_bars or {}).get("highs") or []
    src_t = (ath_bars or {}).get("timestamps") or []
    if src_h:
        src_h, _ = clean_extremes(src_h, [], (ath_bars or {}).get("closes") or [], window=1)
    if not src_h:
        src_h, src_t = highs, ts
    pairs = [(h, t) for h, t in zip(src_h, src_t) if h]
    ath, ath_t = max(pairs) if pairs else (max(closes), None)
    ath = max(ath, max(h for h in highs[-252:] if h), price)
    hi52 = max(h for h in highs[-252:] if h)
    lo52 = min(x for x in lows[-252:] if x)
    swing_low = min(x for x in lows[-60:] if x)
    e20, e50 = _ema(closes, 20)[-1], _ema(closes, 50)[-1]
    e200 = _ema(closes, 200)[-1] if len(closes) >= 200 else None
    z = zones or {}

    def zone_at(p):
        if not z.get("accum_top") or not z.get("bull"):
            return None
        return zone_for(p, z["accum_top"], z["bull"], z.get("load_top"))

    levels = []

    def add(key, label, p, note):
        if p and p > 0:
            pct = p / price - 1
            levels.append({"key": key, "label": label, "price": p, "price_fmt": _fmt_price(p),
                           "pct": pct, "pct_fmt": f"{pct * 100:+.1f}%", "note": note,
                           "zone": zone_at(p)})
    add("ath", "All-time high", ath, when(ath_t) if ath_t else "")
    if hi52 < ath * 0.999:
        add("hi52", "52-week high", hi52, "")
    add("e20", "20-day EMA", e20, "short-term trend")
    add("e50", "50-day EMA", e50, "medium-term trend")
    if e200:
        add("e200", "200-day EMA", e200, "long-term trend")
    add("swing", "Recent swing low", swing_low, "lowest low of the last 3 months")
    if lo52 < swing_low * 0.999:
        add("lo52", "52-week low", lo52, "")
    # De-duplicate levels within 0.5% of each other (keep the first label).
    levels.sort(key=lambda l: -l["price"])
    clean = []
    for l in levels:
        if clean and abs(l["price"] / clean[-1]["price"] - 1) < 0.005 and l["key"] not in ("ath",):
            continue
        clean.append(l)
    below = [l for l in clean if l["price"] < price * 0.998 and l["key"] not in ("ath", "hi52")]
    above = [l for l in clean if l["price"] > price * 1.002 and l["key"] in ("e20", "e50", "e200")]
    for i, l in enumerate(below[:3]):
        l["entry"] = i + 1
    for l in above:
        l["trigger"] = True
    off = price / ath - 1
    if off > -0.03:
        head = f"Trading at {_fmt_price(price)}, at or near its all-time high of {_fmt_price(ath)}."
    else:
        head = (f"Trading at {_fmt_price(price)}, {abs(off) * 100:.0f}% below its all-time high of "
                f"{_fmt_price(ath)}{(' (' + when(ath_t) + ')') if ath_t else ''}.")
    best = next((l for l in below if l["zone"] in ("accumulate", "load")), below[0] if below else None)
    trig = min(above, key=lambda l: l["price"]) if above else None
    plan = []
    if best:
        plan.append(f"Pullback entry: {best['price_fmt']} ({best['label']}, {best['pct_fmt']} from here)"
                    + (" — inside a buy zone." if best["zone"] in ("accumulate", "load") else "."))
    if not below:
        plan.append("It's trading below every recent chart level — there's no support under it on this chart. "
                    "Don't try to catch the bottom: wait for the breakout entry, or buy small in steps with the buy plan.")
    if trig:
        plan.append(f"Breakout entry: wait for a daily close back above {trig['price_fmt']} ({trig['label']}).")
    if len(plan) == 0:
        plan.append("No clear level nearby — wait for a pullback to the 20-day EMA.")
    return {"available": True, "price": price, "price_fmt": _fmt_price(price),
            "ath": ath, "ath_fmt": _fmt_price(ath), "ath_when": when(ath_t) if ath_t else "",
            "off_ath": off, "off_ath_fmt": f"{off * 100:+.0f}%",
            "hi52_fmt": _fmt_price(hi52), "lo52_fmt": _fmt_price(lo52),
            "headline": head, "plan": plan, "levels": clean}
