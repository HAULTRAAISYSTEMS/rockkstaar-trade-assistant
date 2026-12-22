"""
fundamentals_engine.py — Fundamental quality scorecard for Rockkstaar Trade Assistant.

Fetches balance sheet, income statement, and cash flow data via yfinance,
scores each metric on a 40-point scale (4 sections × 10 pts), detects red flags,
and returns structured data ready for the template.

Caches results in SQLite/PostgreSQL for 24 hours to avoid hammering Yahoo Finance.
"""

from __future__ import annotations

import logging
import math
import os
import time
from datetime import date, datetime
import requests as _req_module
from typing import Any

from fundamentals_charts import build_charts
import fact_repair
import financial_evidence as evidence
import industry_rubric as rubric
from mcff_periods import consecutive, years_between
from margin_period_policy import usable_ttm_margin

logger = logging.getLogger(__name__)

# ─── SEC EDGAR data source (primary — completely free, no API key needed) ────
# EDGAR hosts XBRL financial data for all SEC-reporting companies (US stocks
# plus foreign ADRs that file 20-F).  No API key, no rate limits that matter
# for personal use, and no IP-based blocking.
# Rate limit: 10 req/sec — we stay well under that with caching.

_EDGAR_HEADERS = {
    "User-Agent": "HAULTRA-AI/1.0 contact@haultra.ai",
    "Accept-Encoding": "gzip, deflate",
    "Host": "data.sec.gov",
}
_EDGAR_TICKERS_URL   = "https://www.sec.gov/files/company_tickers.json"
_EDGAR_FACTS_URL     = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
_EDGAR_COMPANY_URL   = "https://data.sec.gov/submissions/CIK{cik}.json"

# In-process cache for the giant tickers file (downloaded once per process)
_edgar_tickers_cache: dict = {}

# Hardcoded CIK overrides for tickers that may be missing or wrong in company_tickers.json
# (recent spinoffs, renames, foreign co-listings, etc.)
_CIK_OVERRIDES: dict[str, tuple[str, str]] = {
    # (ticker_upper) -> (cik_padded, company_name)
    "GEV":  ("0001996810", "GE Vernova Inc."),      # GE spinoff Apr 2024, may lag in tickers file
    "GEHC": ("0001835016", "GE HealthCare Technologies Inc."),
    "SOLV": ("0001974964", "Solventum Corp"),        # 3M spinoff Apr 2024
}


# A per-share series spanning a stock split mixes two scales. KLA's reported
# diluted EPS reads 21.92 -> 24.15 -> 2.03 -> 3.04 -> 3.66 across a 10-for-1
# split in June 2026: the first two are pre-split. Comparing newest against
# oldest then reports a collapse in earnings that never happened.
SPLIT_BREAK_RATIO = 4.0
# A split leaves net income untouched. If earnings moved with the per-share
# figure, the break is an operating event and must not be hidden.
SPLIT_NI_STABLE_BAND = (0.5, 2.0)



def _current_shares(metrics) -> float | None:
    """Today's share count (Finnhub reports millions), for split checks."""
    try:
        v = ((metrics or {}).get("_raw_metric") or {}).get("shareOutstanding")
        return float(v) * 1e6 if isinstance(v, (int, float)) and v > 0 else None
    except Exception:
        return None

def _fact_rank(fact: dict) -> tuple:
    """Ordering for two facts covering the same period end.

    Longest period first: a 10-K carries both the twelve-month and the
    three-month figure for the same end date, and picking the quarter would
    divide one quarter's earnings into a full year's revenue.

    Then the filing DATE, not the accession number. Accession prefixes belong
    to whoever transmitted the filing, so a company that changes filing agent
    gets numbers that no longer sort chronologically — and "the newest report"
    is exactly what decides whether a series comes back on one side of a stock
    split or straddles it. The accession stays as a last tiebreak so the choice
    is deterministic when two facts were filed the same day.
    """
    return (_period_days(fact), str(fact.get("filed", "")), str(fact.get("accn", "")))


def detect_split_break(series, net_income=None) -> int | None:
    """Index (newest-first) where a per-share series crosses a split boundary.

    A 4x or larger year-over-year move in per-share terms is the candidate. It
    is only treated as a split when net income for the same pair stayed roughly
    flat: a split multiplies the share count and leaves earnings alone, while an
    earnings collapse moves both together. Getting this wrong in the permissive
    direction would silently drop a genuine collapse out of the series, so the
    default when earnings also moved is to leave the data alone.
    """
    values = [(i, x) for i, x in enumerate(series or [])
              if isinstance(x, (int, float)) and x not in (None, 0)]
    incomes = list(net_income or [])
    for (newer_index, newer), (older_index, older) in zip(values, values[1:]):
        if (newer > 0) != (older > 0):
            continue                       # a swing through zero is real
        ratio = abs(older) / abs(newer)
        if not (ratio >= SPLIT_BREAK_RATIO or ratio <= 1 / SPLIT_BREAK_RATIO):
            continue
        newer_ni = incomes[newer_index] if newer_index < len(incomes) else None
        older_ni = incomes[older_index] if older_index < len(incomes) else None
        if not (newer_ni and older_ni and newer_ni > 0 and older_ni > 0):
            # No earnings to corroborate with. The docstring's promise is to
            # leave the data alone when a split cannot be confirmed, and
            # trimming here did the opposite: an 87% earnings collapse looked
            # identical to a split and was quietly cut from the series, with
            # the page telling the reader it crossed one.
            continue
        ni_ratio = older_ni / newer_ni
        low, high = SPLIT_NI_STABLE_BAND
        if not (low <= ni_ratio <= high):
            continue                   # earnings moved too - not a split
        return older_index
    return None


def split_adjusted_series(series, net_income=None) -> tuple[list, bool]:
    """Trim a per-share series at a split boundary. Returns (series, trimmed).

    Pre-split values are dropped rather than rescaled: inferring the ratio from
    a year whose earnings also changed would be a guess, and a wrong scale
    factor is worse than a shorter series.
    """
    break_index = detect_split_break(series, net_income)
    if break_index is None:
        return list(series or []), False
    return list(series or [])[:break_index], True


def _period_days(fact: dict) -> int:
    """Length of an XBRL fact's period in days. Instantaneous facts return 0."""
    start, end = fact.get("start"), fact.get("end")
    if not start or not end:
        return 0
    try:
        return (datetime.strptime(end, "%Y-%m-%d").date()
                - datetime.strptime(start, "%Y-%m-%d").date()).days
    except (TypeError, ValueError):
        return 0


def _agrees(a, b, tolerance: float = 0.02) -> bool:
    """Two reported amounts for the same year that are within 2% are the same figure for scoring purposes."""
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return True            # not comparable: leave the earlier concept in place
    scale = max(abs(a), abs(b))
    return scale == 0 or abs(a - b) <= tolerance * scale


def _is_annual_period(fact: dict) -> bool:
    """True for balance-sheet instants and for full-year duration facts.

    Income-statement and cash-flow concepts are durations. A 10-K reports the
    fiscal year AND its fourth quarter for the same period end, so without a
    duration filter a quarterly GrossProfit could be paired with annual revenue.
    Revenue and net income happened to survive this; gross profit and operating
    income did not.
    """
    if "start" not in fact:
        return True                      # instant - balance sheet item
    days = _period_days(fact)
    return 300 <= days <= 400            # a fiscal year, 52/53-week years included


def _edgar_cik(ticker: str) -> tuple[str, str] | tuple[None, None]:
    """
    Return (cik_padded, company_name) for ticker, or (None, None) if not found.
    The tickers file is cached in memory after the first download.
    """
    t_upper = ticker.upper()
    # Check hardcoded overrides first (covers recent spinoffs / renames)
    if t_upper in _CIK_OVERRIDES:
        return _CIK_OVERRIDES[t_upper]

    global _edgar_tickers_cache
    if not _edgar_tickers_cache:
        try:
            resp = _req_module.get(
                _EDGAR_TICKERS_URL,
                timeout=15,
                headers={"User-Agent": "HAULTRA-AI/1.0 contact@haultra.ai"},
            )
            if resp.status_code == 200:
                _edgar_tickers_cache = resp.json()
        except Exception as exc:
            logger.warning("EDGAR tickers fetch error: %s", exc)
            return None, None

    for _, entry in _edgar_tickers_cache.items():
        if entry.get("ticker", "").upper() == t_upper:
            cik = str(entry["cik_str"]).zfill(10)
            return cik, entry.get("title")
    return None, None


# Extracting one company's facts means downloading and parsing the whole XBRL
# company-facts document — tens of megabytes for a large filer — and that parse
# is CPU-bound, so it holds the interpreter lock and stalls every other thread
# in the worker, health checks included. Force refresh is meant to bypass the
# finished-scorecard cache, not to re-download the filing on every click, and
# repeatedly checking a fix is exactly when that happens most.
#
# Keyed by the scorecard version as well as the ticker, so a deploy that
# changes how facts are read still gets a clean fetch — the cache can never be
# the reason a fix appears not to have shipped, which cost hours earlier today.
_EDGAR_EXTRACT_TTL = 900          # seconds
_EDGAR_EXTRACT_MAX = 32           # tickers held per worker
_EDGAR_EXTRACT_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


def clear_edgar_extract_cache() -> None:
    """Drop the extraction cache. Tests call this between cases."""
    _EDGAR_EXTRACT_CACHE.clear()


# One full company-facts document per process at a time.
#
# The document is tens of megabytes for a large filer and several times that
# once parsed. Every scorecard rebuild downloads one; when many rebuild at once
# (a SCORECARD_VERSION bump invalidates every cached scorecard, then Holdings,
# Next Dollar, the value-zone scan and the earnings consumers all ask), the
# parses overlap and a 512 MB instance runs out of memory: the app freezes and
# even sign-in hangs. Callers queue here instead. A caller that waits too long
# gets None (EDGAR unavailable) rather than holding a request past the
# gunicorn timeout.
import threading as _threading
EDGAR_FACTS_GATE = _threading.BoundedSemaphore(1)
EDGAR_FACTS_WAIT = 75.0           # seconds
_EDGAR_BUSY = _threading.local()   # set when this thread skipped EDGAR for a busy slot


def edgar_facts_slot(wait: float = EDGAR_FACTS_WAIT):
    """Context manager: hold the one company-facts slot, or yield False."""
    import contextlib
    import gc

    @contextlib.contextmanager
    def slot():
        got = EDGAR_FACTS_GATE.acquire(timeout=wait)
        try:
            yield got
        finally:
            if got:
                EDGAR_FACTS_GATE.release()
                gc.collect()          # hand the parsed document back before the next one
    return slot()


def fetch_fundamentals_edgar(ticker: str) -> dict | None:
    """Cached wrapper. See _fetch_fundamentals_edgar for the extraction."""
    import copy
    import time as _time

    key = (ticker.upper().strip(), SCORECARD_VERSION)
    hit = _EDGAR_EXTRACT_CACHE.get(key)
    if hit and (_time.time() - hit[0]) < _EDGAR_EXTRACT_TTL:
        # A copy, because the TTM layer augments what it is handed and the
        # cached extraction must stay as EDGAR reported it.
        return copy.deepcopy(hit[1])

    with edgar_facts_slot() as ok:
        if not ok:
            logger.warning("EDGAR facts for %s skipped: another download held the slot too long", ticker)
            _EDGAR_BUSY.skipped = True      # get_fundamentals must not cache a scorecard built without EDGAR
            return None
        hit = _EDGAR_EXTRACT_CACHE.get(key)          # filled while this caller waited
        if hit and (_time.time() - hit[0]) < _EDGAR_EXTRACT_TTL:
            return copy.deepcopy(hit[1])
        result = _fetch_fundamentals_edgar(ticker)
    if result is not None:
        if len(_EDGAR_EXTRACT_CACHE) >= _EDGAR_EXTRACT_MAX:
            oldest = min(_EDGAR_EXTRACT_CACHE, key=lambda k: _EDGAR_EXTRACT_CACHE[k][0])
            _EDGAR_EXTRACT_CACHE.pop(oldest, None)
        _EDGAR_EXTRACT_CACHE[key] = (_time.time(), copy.deepcopy(result))
    return result


def _fetch_fundamentals_edgar(ticker: str) -> dict | None:
    """
    Fetch fundamental data from SEC EDGAR XBRL API.
    Free, no API key, works for US-listed companies and ADRs (20-F filers).
    Returns the same dict structure as fetch_fundamentals_raw(), or None if
    the ticker isn't found or has no XBRL data.
    """
    result: dict[str, Any] = {
        "ticker": ticker.upper(),
        "missing_fields": [],
        "company_name": None, "sector": None, "industry": None,
        "roe": None, "roic": None, "insider_pct": None,
        "revenue": [], "gross_profit": [], "operating_income": [],
        "net_income": [], "diluted_eps": [],
        "total_assets": [], "total_liabilities": [], "total_equity": [],
        "current_assets": [], "current_liabilities": [],
        "cash": [], "cash_and_st_investments": [], "short_term_debt": [], "total_debt": [], "goodwill": [],
        "intangible_assets": [], "retained_earnings": [],
        "operating_cash_flow": [], "capex": [], "free_cash_flow": [],
        "financing_cash_flow": [],
    }
    missing = result["missing_fields"]

    # ── 1. Resolve CIK ───────────────────────────────────────────────────────
    cik, company_name = _edgar_cik(ticker)
    if not cik:
        logger.warning("EDGAR: %s not found in SEC tickers", ticker)
        return None
    result["company_name"] = company_name

    # ── 2. Fetch XBRL company facts ──────────────────────────────────────────
    try:
        resp = _req_module.get(
            _EDGAR_FACTS_URL.format(cik=cik),
            timeout=12,
            headers=_EDGAR_HEADERS,
        )
        if resp.status_code != 200:
            logger.warning("EDGAR facts %d for %s (CIK %s)", resp.status_code, ticker, cik)
            return None
        facts = resp.json()
    except Exception as exc:
        logger.warning("EDGAR facts fetch error for %s: %s", ticker, exc)
        return None

    if facts.get("cik") is not None and evidence.cik_id(facts["cik"]) != evidence.cik_id(cik):
        logger.warning("EDGAR issuer mismatch for %s", ticker)
        return None
    result.update(cik=cik, retrieved_at=evidence.now(), source="SEC")
    all_facts = facts.get("facts", {})
    us_gaap   = all_facts.get("us-gaap", {})
    ifrs_data = all_facts.get("ifrs-full", {})
    is_ifrs   = bool(ifrs_data) and not us_gaap  # true for 20-F IFRS filers like TSM

    if not us_gaap and not ifrs_data:
        logger.warning("EDGAR: no us-gaap or ifrs-full facts for %s", ticker)
        return None

    # Business-type evidence from the filing itself (business_type.classify):
    # a bank's balance sheet is mostly deposits; an insurer books premiums.
    def _latest_usd(names):
        best = None
        for name in names:
            for ns in (us_gaap, ifrs_data):
                for e in (((ns or {}).get(name) or {}).get("units") or {}).get("USD") or []:
                    if e.get("form", "").startswith(("10-K", "10-Q", "20-F")) and e.get("val") is not None:
                        if best is None or (e.get("end") or "") > best[0]:
                            best = (e.get("end") or "", float(e["val"]))
        return best[1] if best else None
    try:
        result["_hints"] = {
            "deposits": _latest_usd(["Deposits", "DepositsFromCustomers"]),
            "premiums": _latest_usd(["PremiumsEarnedNet", "PremiumsEarnedNetPropertyAndCasualty",
                                     "InsuranceRevenue", "RevenueFromInsuranceContracts"]),
            "total_assets": _latest_usd(["Assets"]),
            "revenue": _latest_usd(["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                                    "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"]),
        }
    except Exception as exc:          # never let a hint break the fetch
        logger.debug("business hints %s: %s", ticker, exc)

    # ── 3a. How current is this filer's data? ────────────────────────────────
    # Filers retire concepts. KLA stopped tagging OperatingIncomeLoss and
    # CostsAndExpenses in 2015 but both still carry a decade of facts, so a
    # lookup found them, returned 2011-2015 values, and every one aligned to
    # None against a 2022-2026 timeline — the operating margin trail read N/A
    # with no error anywhere. Worse, a bare list lookup would have handed a
    # 2015 balance sheet back as if it were current. Probing a few concepts
    # every filer keeps current gives a reference point to measure staleness
    # against.
    def _concept_latest_end(name: str):
        for ns in ([us_gaap] if us_gaap else []) + ([ifrs_data] if ifrs_data else []):
            concept = ns.get(name)
            if not concept:
                continue
            ends = [f["end"] for unit in concept.get("units", {}).values()
                    for f in unit
                    if f.get("form") in ("10-K", "20-F", "40-F", "10-K/A", "20-F/A", "40-F/A") and f.get("end")]
            if ends:
                return max(ends)
        return None

    _reference_end = max(
        (e for e in (_concept_latest_end(n) for n in (
            "Assets", "NetIncomeLoss", "StockholdersEquity", "ProfitLoss",
            "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
            "CashAndCashEquivalentsAtCarryingValue")) if e),
        default=None)

    # ── 2b. Reporting currency ───────────────────────────────────────────────
    # One currency for the whole extract. Mixing them silently is far worse
    # than a missing row: a TWD cost of sales over a USD revenue is a gross
    # margin wrong by a factor of thirty, and it would look plausible.
    #
    # Coverage decides, then recency, then USD - the currency the filer states
    # its accounts in is the one with facts on every line and every year; a
    # convenience translation covers a subset of both.
    _CURRENCY_PROBE = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                       "Revenue", "Assets", "NetIncomeLoss", "ProfitLoss",
                       "StockholdersEquity", "Equity")

    def _pick_currency() -> str:
        tally: dict[str, list] = {}
        for ns in ([us_gaap] if us_gaap else []) + ([ifrs_data] if ifrs_data else []):
            for name in _CURRENCY_PROBE:
                concept = ns.get(name)
                if not concept:
                    continue
                for unit, unit_facts in (concept.get("units") or {}).items():
                    # Currency buckets are three-letter ISO codes. "shares",
                    # "pure" and "USD/shares" are not currencies.
                    if len(unit) != 3 or not unit.isalpha() or not unit.isupper():
                        continue
                    ends = {f["end"] for f in unit_facts
                            if f.get("form") in ("10-K", "20-F", "40-F", "10-K/A", "20-F/A", "40-F/A") and f.get("end")}
                    if not ends:
                        continue
                    entry = tally.setdefault(unit, [set(), ""])
                    entry[0] |= ends
                    entry[1] = max(entry[1], max(ends))
        if not tally:
            return "USD"
        return max(tally, key=lambda u: (len(tally[u][0]), tally[u][1], u == "USD"))

    _currency = _pick_currency()
    _per_share_unit = f"{_currency}/shares"

    def _is_stale(newest_end: str) -> bool:
        """True when a concept cannot reach the window this card reports.

        The test is not "did the filer stop using it" — a line renamed three
        years ago still holds four years of history worth showing. It is
        whether the concept's newest fact falls outside the five years the
        page displays at all, in which case it can only contribute nulls to an
        aligned series or, worse, hand a decade-old balance to a lookup that
        reads index zero as current.
        """
        if not _reference_end or not newest_end:
            return False
        try:
            gap = (datetime.strptime(_reference_end, "%Y-%m-%d").date()
                   - datetime.strptime(newest_end, "%Y-%m-%d").date()).days
        except (TypeError, ValueError):
            return False
        return gap > 2200          # five reported years plus slack

    # ── 3. Helper: extract up to n annual values, most recent first ──────────
    def _annual_dated(concepts, n: int = 5, merge: bool = False,
                      same_filing: bool = False, keep_stale: bool = False, latest_wins: bool = False):
        """Try each concept in order; return (period_end, value) newest-first.

        ``same_filing`` keeps only the facts carried by the single newest
        filing that reports this concept. One report's comparative columns are
        always stated on one basis, which is what a series spanning a stock
        split needs: a filer restates prior years post-split inside the new
        report but the older reports keep their pre-split figures, so pulling
        each year from whichever report first mentioned it splices two bases
        together and turns a 10-for-1 split into 770% dilution.

        ``merge`` keeps going past the first concept that has facts and lets
        later concepts fill period ends the earlier ones did not cover. Filers
        rename lines as the taxonomy moves - revenue went from ``Revenues`` to
        ``RevenueFromContractWithCustomerExcludingAssessedTax`` in 2019 - so
        stopping at the first match returned only whatever coverage that one
        era happened to have. Pass merge=True only for concepts that are
        genuine renames of the same line: basic and diluted EPS, or net income
        and comprehensive income, are different numbers and must not blend.
        """
        collected: dict[str, dict] = {}
        if isinstance(concepts, str):
            concepts = [concepts]
        namespaces = []
        if us_gaap:
            namespaces.append(us_gaap)
        if ifrs_data:
            namespaces.append(ifrs_data)
        for ns in namespaces:
            for name in concepts:
                concept = ns.get(name)
                if not concept:
                    continue
                _units = concept.get("units", {})
                # Share counts are denominated in "shares", not USD. Reading
                # only the dollar buckets made every share-count concept look
                # absent, so the dilution row could never resolve.
                # No cross-currency fallback. A concept the filer only
                # tagged in its convenience translation is left missing
                # rather than dropped into a series stated in another unit.
                usd_vals = (_units.get(_currency)
                            or _units.get(_per_share_unit)
                            or _units.get("shares")
                            or [])
                # A filer can state the whole year under a quarter-length period
                # (L3Harris FY2025 revenue); it counts only when other filed
                # numbers prove it is the year (fact_repair).
                _year_total, _ = fact_repair.year_totals(usd_vals)
                annual = [
                    v for v in usd_vals
                    if v.get("form") in ("10-K", "20-F", "40-F", "10-K/A", "20-F/A", "40-F/A")
                    and "end" in v and evidence.number(v.get("val")) is not None
                    and (not v.get("filed") or v["end"] <= v["filed"] <= date.today().isoformat())
                    and (_is_annual_period(v) or id(v) in _year_total)
                ]
                if not annual:
                    continue
                by_end: dict[str, dict] = {}
                for v in annual:
                    end = v["end"]
                    incumbent = by_end.get(end)
                    if incumbent is None:
                        by_end[end] = v
                        continue
                    # Prefer the longer period first, then the later filing. A 10-K
                    # carries both 12-month and 3-month facts for the same concept
                    # and the same period end; picking by accession alone could
                    # select the quarter, which then divided into annual revenue
                    # produced single-digit margins.
                    if _fact_rank(v) > _fact_rank(incumbent):
                        by_end[end] = v
                if not keep_stale and _is_stale(max(by_end)):
                    continue          # retired concept; try the next name
                                      # (the 20-year history keeps it: a line
                                      # renamed in 2016 still holds 2010-2015)
                if same_filing:
                    newest = max(by_end.values(), key=lambda f: str(f.get("filed", "")))
                    newest_accn = str(newest.get("accn", ""))
                    by_end = {end: f for end, f in by_end.items()
                              if str(f.get("accn", "")) == newest_accn}
                    if not by_end:
                        continue
                if not merge:
                    sorted_vals = sorted(by_end.values(),
                                         key=lambda x: x["end"], reverse=True)
                    return [(v["end"], v["val"]) for v in sorted_vals[:n]]
                # Earlier concepts win outright; later ones only fill gaps. The one exception is a year where two
                # concepts state materially different amounts: the figure from the most recently filed report is the
                # company's current presentation of that year (Mastercard's FY2021 10-K tags gross revenue under one
                # name while every later report states net revenue under another; Pfizer and Southern now report total
                # revenues where older filings tagged customer-contract revenue), so it replaces the older concept's.
                for _end, _fact in by_end.items():
                    _held = collected.get(_end)
                    if _held is None:
                        collected[_end] = _fact
                    elif (latest_wins and str(_fact.get("filed") or "") > str(_held.get("filed") or "")
                          and not _agrees(_held.get("val"), _fact.get("val"))):
                        collected[_end] = _fact
        if not collected:
            return []
        sorted_vals = sorted(collected.values(), key=lambda x: x["end"], reverse=True)
        return [(v["end"], v["val"]) for v in sorted_vals[:n]]

    def _annual(concepts, n: int = 5):
        return [val for _end, val in _annual_dated(concepts, n)]

    def _has_values(series) -> bool:
        """A timeline-shaped series can be all-None and still non-empty.

        The missing-section checks used plain truthiness, so once these
        series became one slot per fiscal year a company with no balance
        sheet data at all produced ``[None, None, None]`` - truthy - and the
        section was never reported as missing.
        """
        return any(v is not None for v in (series or []))

    def _on_timeline(concepts, timeline, **kw):
        """Values positioned on ``timeline``, one slot per fiscal year end.

        Only the income statement was aligned. Every other series — cash flow
        and the whole balance sheet — was a bare list ordered by whatever
        period ends that particular concept happened to cover, and then read
        by index against the aligned ones. A concept that starts a year later
        or skips a year shifts silently: free cash flow lands under the wrong
        fiscal year on the chart and in the table, and the debt-versus-revenue
        and goodwill-impairment downgrade triggers compare two different
        years. Missing slots stay None rather than pulling the next value
        forward.
        """
        if not timeline:
            return [val for _end, val in _annual_dated(concepts, **kw)]
        # First concept that lands on this timeline at all. Broadcom tagged
        # StockholdersEquity until FY2019 and the NCI-inclusive total after;
        # the old line was not old enough to count as stale, so it won the
        # lookup and every year of equity on a 2021-2025 timeline read None
        # (ROIC blank, debt ÷ equity blank).
        if kw.get("merge"):
            pairs = dict(_annual_dated(concepts, **kw))
            return [pairs.get(end) for end in timeline]
        # Prefer, in order, a concept that reaches the newest year: AVGO's
        # LongTermDebt stops at FY2021 and LongTermDebtAndCapitalLeaseObligations
        # carries FY2021-FY2025; taking the first with any hit left four years
        # of debt blank and the "latest" debt a 2021 figure.
        if isinstance(concepts, str):
            concepts = [concepts]
        first_hit = None
        for name in concepts:
            pairs = dict(_annual_dated([name], **kw))
            row = [pairs.get(end) for end in timeline]
            if row and row[0] is not None:
                return row
            if first_hit is None and any(v is not None for v in row):
                first_hit = row
        return first_hit or [None for _ in timeline]

    def _align(dated_series: dict, timeline: list) -> dict:
        """Line every series up on the same fiscal year ends.

        _annual returned bare values and the scoring engine paired them by
        index, assuming every concept covered the same years. Concepts differ:
        a filer can tag Revenues for five years and OperatingIncomeLoss for
        four, or start a concept later. Index pairing then divided one year's
        operating income into another year's revenue, which is how operating
        margin came out as 11.1% against a real 38%. Missing years become None
        rather than silently shifting the rest of the series.
        """
        aligned = {}
        for field, pairs in dated_series.items():
            by_end = {end: val for end, val in pairs}
            aligned[field] = [by_end.get(end) for end in timeline]
        return aligned

    import annual_filings
    result["annual_statement"] = annual_filings.from_companyfacts(all_facts, _currency)
    # Prefer a cross-footed statement to summing footnote expenses that
    # may already be included in cost of sales, R&D and SG&A.
    reconciled = (result["annual_statement"] or {}).get("reconciled_operations", {})

    # ── 4. Income statement ──────────────────────────────────────────────────
    # US-GAAP names first, then IFRS equivalents (for 20-F filers like TSM)
    _REV_CONCEPTS_LONG = ["RevenueFromContractWithCustomerExcludingAssessedTax",
                   "RevenueFromContractWithCustomerIncludingAssessedTax",
                   "Revenues", "SalesRevenueNet", "SalesRevenueGoodsNet",
                   # Banks and card lenders (JPM, AXP): revenue after interest expense
                   "RevenuesNetOfInterestExpense",
                   # IFRS equivalents
                   "Revenue", "RevenueFromContractWithCustomer", "RevenueFromContractsWithCustomers",
                   "SalesRevenueFromContractsWithCustomers"]
    # Revenue tags are renames and re-presentations of one line, so the latest report's figure for a year wins when they
    # disagree. Profit tags (net income, profit incl. minority interest) are different measures and never use this.
    rev_d = _annual_dated(_REV_CONCEPTS_LONG, n=20, merge=True, latest_wins=True)
    gp_d  = _annual_dated(["GrossProfit",
                   "GrossProfitLoss"], merge=True)       # IFRS
    oi_d  = _annual_dated(["OperatingIncomeLoss",
                   "ProfitLossFromOperatingActivities",  # IFRS
                   "OperatingProfit"], merge=True)
    # Components used to rebuild subtotals a filer may never present on the
    # face of its income statement.
    cor_d = _annual_dated(["CostOfRevenue",
                   "CostOfGoodsAndServicesSold",
                   "CostOfGoodsSold", "CostOfSales", "CostOfServices",
                   "CostOfRevenueFromContractWithCustomerExcludingAssessedTax"],
                   merge=True)   # "CostOfSales" above is the IFRS element too
    tce_d = _annual_dated(["CostsAndExpenses",
                   "BenefitsLossesAndExpenses"], merge=True)
    opex_d = _annual_dated(["OperatingExpenses",
                   "OperatingCostsAndExpenses"], merge=True)
    # When no operating-expense subtotal is tagged either, add up the lines
    # below the gross profit line that the filer does still report. KLA tags
    # R&D and SG&A through the current quarter while its operating subtotal
    # went stale a decade ago.
    _opex_parts = [
        ["ResearchAndDevelopmentExpense",
         "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"],
        ["SellingGeneralAndAdministrativeExpense",
         "GeneralAndAdministrativeExpense"],
        ["RestructuringCharges", "RestructuringSettlementAndImpairmentProvisions"],
        ["AmortizationOfIntangibleAssets"],
        ["GoodwillAndIntangibleAssetImpairment", "GoodwillImpairmentLoss"],
        ["OtherOperatingIncomeExpenseNet"],
    ]
    _opex_maps = [dict(_annual_dated(names, merge=True)) for names in _opex_parts]
    ni_d  = _annual_dated(["NetIncomeLoss", "NetIncome",
                   "NetIncomeLossAvailableToCommonStockholdersBasic",
                   # IFRS equivalents
                   "ProfitLoss",
                   "ProfitLossAttributableToOwnersOfParent"], merge=True)
    eps_d = _annual_dated(["EarningsPerShareDiluted", "DilutedEarningsLossPerShare"])

    # Align the income statement on one set of fiscal year ends before the
    # scoring engine pairs them by index.
    _dated = {
        "revenue": rev_d[:5], "gross_profit": gp_d, "operating_income": oi_d,
        "net_income": ni_d, "diluted_eps": eps_d,
    }
    _timeline = sorted(
        {end for pairs in _dated.values() for end, _val in pairs}, reverse=True)[:5]
    _aligned = _align(_dated, _timeline)

    # ── 4b. Rebuild the subtotals the filer never tagged ─────────────────────
    # KLA runs "Total revenues" straight into "Costs and expenses" with no
    # gross profit subtotal on the face of the statement, so EDGAR carries no
    # GrossProfit fact for any year. The margin trail was therefore blank for
    # every historical year while the TTM provider supplied the newest point
    # alone - the page showed 61.6% and then four N/As. Both subtotals are
    # identities over lines the filer does tag, so rebuild them instead of
    # reporting the history as unavailable. Only gaps are filled; a directly
    # tagged value is never overwritten.
    _rev_a = _aligned["revenue"]
    _gp_a  = _aligned["gross_profit"]
    _oi_a  = _aligned["operating_income"]
    _cor_a = _align({"x": cor_d}, _timeline)["x"]
    _tce_a = _align({"x": tce_d}, _timeline)["x"]
    _opx_a = _align({"x": opex_d}, _timeline)["x"]
    derived_lines: list[str] = []

    def _fill_gaps(target, compute, plausible) -> int:
        filled = 0
        for i in range(len(_timeline)):
            if target[i] is not None:
                continue
            candidate = compute(i)
            if candidate is None or not plausible(candidate, i):
                continue
            target[i] = candidate
            filled += 1
        return filled

    def _plausible_gp(value, i):
        rev = _rev_a[i]
        return rev is not None and rev > 0 and 0 < value <= rev

    def _plausible_oi(value, i):
        rev = _rev_a[i]
        if rev is None or rev <= 0 or value > rev:
            return False
        gp = _gp_a[i]
        # Operating income cannot exceed gross profit; 2% of slack absorbs
        # rounding and the odd credit booked below the gross line.
        return gp is None or value <= gp * 1.02

    def _diff(a, b):
        return lambda i: (a[i] - b[i]) if a[i] is not None and b[i] is not None else None

    if _fill_gaps(_gp_a, _diff(_rev_a, _cor_a), _plausible_gp):
        derived_lines.append("gross profit = revenue - cost of revenue")

    def _reconciled_oi(i):
        year = reconciled.get(_timeline[i])
        if year and year["revenue"] == _rev_a[i]:
            return year["operating_income"]

    if _fill_gaps(_oi_a, _reconciled_oi, _plausible_oi):
        derived_lines.append("operating income = pretax income + interest expense − other income − debt extinguishment gains (losses), checked against operating costs")
    if _fill_gaps(_oi_a, _diff(_rev_a, _tce_a), _plausible_oi):
        derived_lines.append("operating income = revenue - total costs and expenses")
    if _fill_gaps(_oi_a, _diff(_gp_a, _opx_a), _plausible_oi):
        derived_lines.append("operating income = gross profit - operating expenses")

    def _summed_opex(i):
        """Gross profit less every operating expense line that is tagged.

        Requires the two that dominate an operating cost base - research and
        development, and selling, general and administrative. Without both,
        the sum understates expenses and would overstate operating income,
        which is the direction that flatters a company.
        """
        end = _timeline[i]
        parts = [m.get(end) for m in _opex_maps]
        if parts[0] is None or parts[1] is None:
            return None
        total = sum(x for x in parts if x is not None)
        gp = _gp_a[i]
        return (gp - total) if gp is not None else None

    if _fill_gaps(_oi_a, _summed_opex, _plausible_oi):
        derived_lines.append(
            "operating income = gross profit - R&D - SG&A - other operating costs")

    result["derived_lines"] = derived_lines
    result.update(
        revenue=_aligned["revenue"], gross_profit=_aligned["gross_profit"],
        operating_income=_aligned["operating_income"],
        net_income=_aligned["net_income"], diluted_eps=_aligned["diluted_eps"],
        fiscal_period_ends=_timeline,
    )
    rev, ni = _aligned["revenue"], _aligned["net_income"]
    if not rev and not ni:
        missing.append("income_statement")

    # ── 5. Balance sheet ─────────────────────────────────────────────────────
    ta  = _on_timeline(["Assets"], _timeline)   # same in IFRS
    tl  = _on_timeline(["Liabilities"], _timeline)   # same in IFRS
    eq  = _on_timeline(["StockholdersEquity",
                   "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                   # IFRS equivalents
                   "Equity", "EquityAttributableToOwnersOfParent"], _timeline)
    ca  = _on_timeline(["AssetsCurrent",
                   "CurrentAssets"], _timeline)            # IFRS
    cl  = _on_timeline(["LiabilitiesCurrent",
                   "CurrentLiabilities"], _timeline)       # IFRS
    _cash_concepts = ["CashAndCashEquivalentsAtCarryingValue",
                   "CashCashEquivalentsAndShortTermInvestments",
                   # IFRS: CashAndCashEquivalents is the element name
                   "CashAndCashEquivalents"]
    csh = _on_timeline(_cash_concepts, _timeline)
    # Every balance-sheet series now sits on the income statement's fiscal
    # year ends, so index i means the same year on both sides.
    _cash_ends = list(_timeline) if _timeline else [
        end for end, _val in _annual_dated(_cash_concepts)]

    # Liquidity and near-term obligations. Neither of these was ever populated
    # on the EDGAR path, so the cash-coverage row compared bare cash against
    # TOTAL debt and reported "current portion unavailable" - it could not pass
    # for any company carrying termed-out long-term debt. Both series are keyed
    # to the cash series' period ends so index 0 compares the same balance
    # sheet date on both sides rather than whichever date each concept happened
    # to cover.
    _csi_map = dict(_annual_dated(["CashCashEquivalentsAndShortTermInvestments"]))
    _sti_map = dict(_annual_dated(["ShortTermInvestments",
                   "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
                   "MarketableSecuritiesCurrent",
                   "AvailableForSaleSecuritiesCurrent",
                   "OtherShortTermInvestments",
                   # IFRS
                   "CurrentInvestments"], merge=True))
    # DebtCurrent is every borrowing due inside a year and comes first because
    # a coverage test wants the whole near-term obligation, not just the
    # current slice of long-term notes.
    _std_map = dict(_annual_dated(["DebtCurrent",
                   "LongTermDebtCurrent",
                   "LongTermDebtAndCapitalLeaseObligationsCurrent",
                   "ShortTermBorrowings",
                   "OtherShortTermBorrowings",
                   "CommercialPaper",
                   "LinesOfCreditCurrent",
                   # IFRS
                   "ShorttermBorrowings",
                   "CurrentPortionOfLongtermBorrowings"]))
    liquid, std = [], []
    for _i, _end in enumerate(_cash_ends):
        _direct = _csi_map.get(_end)
        if _direct is not None:
            liquid.append(_direct)
        else:
            _c, _s = csh[_i], _sti_map.get(_end)
            liquid.append((_c + _s) if _c is not None and _s is not None else _c)
        std.append(_std_map.get(_end))
    if not any(x is not None for x in std):
        std = []
    td  = _on_timeline(["LongTermDebt",
                                      "LongTermDebtAndCapitalLeaseObligation",   # correct XBRL concept (no trailing 's')
                                      "LongTermDebtAndCapitalLeaseObligations",  # alternate spelling as fallback
                                      "LongTermDebtNoncurrent",
                                      # IFRS equivalents
                                      "Borrowings", "BorrowingsAndBankOverdrafts",
                                      "LongtermBorrowings",
                                      # Current/short-term debt as final fallbacks
                                      "DebtCurrent",
                                      "ShorttermBorrowings"], _timeline)
    gw  = _on_timeline(["Goodwill"], _timeline)   # same in IFRS
    ia  = _on_timeline(["IntangibleAssetsNetExcludingGoodwill",
                   "FiniteLivedIntangibleAssetsNet",
                   "IntangibleAssetsOtherThanGoodwill"], _timeline)   # IFRS
    re  = _on_timeline(["RetainedEarningsAccumulatedDeficit",
                   "RetainedEarnings"], _timeline)         # IFRS

    result["currency"] = _currency
    result["currency_symbol"] = currency_symbol(_currency)
    result["balance_period_ends"] = _cash_ends
    result.update(total_assets=ta, total_liabilities=tl, total_equity=eq,
                  current_assets=ca, current_liabilities=cl, cash=csh,
                  cash_and_st_investments=liquid, short_term_debt=std,
                  total_debt=td, goodwill=gw, intangible_assets=ia,
                  retained_earnings=re)
    # Bank lines, for the lender report card: net interest income, operating
    # costs, credit-loss provisions, net charge-offs and deposits. Absent for
    # everyone else, which leaves those checks out rather than failed.
    result.update(
        net_interest_income=_on_timeline(["InterestIncomeExpenseNet", "InterestIncomeExpenseOperatingNet"], _timeline),
        noninterest_expense=_on_timeline(["NoninterestExpense"], _timeline),
        credit_provision=_on_timeline(["ProvisionForLoanLeaseAndOtherLosses", "ProvisionForLoanAndLeaseLosses",
                                       "ProvisionForCreditLossesNet", "FinancingReceivableCreditLossExpenseReversal",
                                       "ProvisionForLoanLossesExpensed"], _timeline),
        net_charge_offs=_on_timeline(["FinancingReceivableAllowanceForCreditLossesWriteOffsNetOfRecoveries",
                                      "AllowanceForLoanAndLeaseLossesWriteOffsNet"], _timeline),
        deposits=_on_timeline(["Deposits"], _timeline),
    )
    for _field, _tags in rubric.EXTRA_TAGS.items():
        result[_field] = _on_timeline(_tags, _timeline)
    if not _has_values(ta) and not _has_values(eq):
        missing.append("balance_sheet")

    # ── 6. Cash flow ─────────────────────────────────────────────────────────
    cfo_concepts = ["NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"]
    ocf = _on_timeline(cfo_concepts, _timeline, merge=True)
    # The IFRS element is PurchaseOf..., not AcquisitionOf.... Getting that one
    # name wrong cost a 20-F filer three rows: with no capex there is no free
    # cash flow, and with no free cash flow the FCF-positive test, the earnings
    # quality test and the capex-to-revenue test all read N/A while operating
    # cash flow sat right there on the same card.
    # Intangibles are not property, plant and equipment, so that concept is
    # gone rather than standing in for capex. Unpaid accruals are not cash flows.
    # merge=True: filers rename this line. Arista tagged it
    # PaymentsToAcquirePropertyPlantAndEquipment for older years and
    # PaymentsToAcquireProductiveAssets ("property, equipment and intangible
    # assets") for recent ones. Stopping at the first concept found returned
    # only the old years, so the newest year had no capex and the three
    # FCF rows read N/A.
    capex_concepts = ["PaymentsToAcquirePropertyPlantAndEquipment",
                   "PaymentsToAcquireProductiveAssets",
                   # IFRS equivalents
                   "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                   "PurchaseOfPropertyPlantAndEquipment",
                   "AcquisitionOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"]
    cap = _on_timeline(capex_concepts, _timeline, merge=True)
    fin = _on_timeline(["NetCashProvidedByUsedInFinancingActivities",
                   "CashFlowsFromUsedInFinancingActivities"], _timeline, merge=True)   # IFRS

    cap_abs = [abs(c) if c is not None else None for c in cap]
    # Both sides now sit on the same timeline, so index i really is one fiscal
    # year on both.
    fcf = []
    for i in range(max(len(ocf), len(cap_abs))):
        o = ocf[i] if i < len(ocf) else None
        c = cap_abs[i] if i < len(cap_abs) else None
        fcf.append((o - c) if o is not None and c is not None else None)

    # Stock-based pay: a real cost that never touches cash, so free cash flow
    # leaves it out. The Pro lens subtracts it to get owner cash flow.
    sbc = _on_timeline(["ShareBasedCompensation",
                        "AllocatedShareBasedCompensationExpense"], _timeline)
    result.update(operating_cash_flow=ocf, capex=cap_abs,
                  free_cash_flow=fcf, financing_cash_flow=fin,
                  stock_comp=[abs(x) if isinstance(x, (int, float)) else None for x in sbc])
    if not _has_values(ocf):
        missing.append("cash_flow")

    # ── 7. Derived ratios ────────────────────────────────────────────────────
    ni0_d = ni[0] if ni else None
    eq0_d = eq[0] if eq else None
    _oi_aligned = _aligned["operating_income"]
    oi0_d = _oi_aligned[0] if _oi_aligned else None

    if ni0_d is not None and eq0_d and eq0_d != 0:
        result["roe"] = (ni0_d / eq0_d) * 100

    # ROIC = NOPAT / Invested Capital  (NOPAT = OperatingIncome × (1 - tax_rate))
    # The headline figure and the year-by-year trail were computed twice from
    # two different lookups with two different guards, so the card could show a
    # headline ROIC that did not match the first point of its own chart. There
    # is one calculation now and the headline is its newest year.
    def _roic_at(index: int) -> float | None:
        _oi = _oi_aligned[index] if index < len(_oi_aligned) else None
        _ni = ni[index] if index < len(ni) else None
        _eq = eq[index] if index < len(eq) else None
        _td = td[index] if index < len(td) else None
        if not _oi or _ni is None or _eq is None:
            return None
        capital = _eq + (_td or 0)
        if capital <= 0:
            return None
        tax_rate = 1.0 - (_ni / _oi)
        # Net income above operating income means a tax benefit (or a one-off
        # gain) — a 0% rate would overstate the return. Use a normal 21%.
        tax_rate = 0.21 if tax_rate <= 0 else min(0.40, tax_rate)
        return (_oi * (1.0 - tax_rate) / capital) * 100

    # ── 8. Share count ───────────────────────────────────────────────────────
    # Diluted weighted-average shares, oldest-last, aligned to the income
    # statement's fiscal year ends. A company can grow revenue and earnings
    # while issuing so much stock that per-share value falls, which no other
    # row on the card would catch.
    # ...Adjustment is the dilutive increment — single-digit millions — not a
    # share count. In the merged lookup it filled period ends the real concepts
    # did not cover, producing a series like [150M, 148M, 2.1M] that either
    # tripped the split detector or reported several thousand percent dilution.
    _share_concepts = ["WeightedAverageNumberOfDilutedSharesOutstanding",
                       "WeightedAverageNumberOfSharesOutstandingDiluted",
                       # IFRS: the diluted element is AdjustedWeightedAverageShares
                       # (TSM's 20-F); basic WeightedAverageShares is the fallback.
                       "AdjustedWeightedAverageShares",
                       "WeightedAverageNumberOfOrdinarySharesOutstanding",
                       "WeightedAverageShares"]
    # One filing's comparative columns first, since they are guaranteed to sit
    # on one split basis. A 10-K carries about three years, so fall back to the
    # merged series when that leaves too little to measure a trend; the split
    # guard in the scoring layer catches a spliced basis either way.
    _shares_map = dict(_annual_dated(_share_concepts, same_filing=True))
    # Keep the longer business history separate from the five-year scorecard.
    # Only a single filing's diluted shares are used for per-share comparisons.
    long_cfo = dict(_annual_dated(cfo_concepts, n=20, merge=True, keep_stale=True))
    long_capex = dict(_annual_dated(capex_concepts, n=20, merge=True, keep_stale=True))
    # Every annual report's share counts chained onto today's split basis, so
    # free cash flow per share reaches back past the newest report's three
    # years. The single-filing map stays first: it is the reference basis.
    import history_extras as _hx

    def _raw(concepts, unit=None):
        out = []
        for ns in [x for x in (us_gaap, ifrs_data) if x]:
            for name in concepts:
                units = (ns.get(name) or {}).get("units") or {}
                out.extend((units.get(unit) if unit else units.get(_currency)) or [])
        return out
    try:
        _long_shares = _hx.split_normalize(_raw(_share_concepts, "shares"))
    except Exception:
        _long_shares = {}
    _long_shares.update({e: v for e, v in _shares_map.items() if v})
    # Longer lines for the Company Report Card: profit, gross profit,
    # receivables and debt, each as far back as the filings go.
    _ni_concepts = ["NetIncomeLoss", "NetIncome", "NetIncomeLossAvailableToCommonStockholdersBasic",
                    "ProfitLoss", "ProfitLossAttributableToOwnersOfParent"]
    _ni_long = dict(_annual_dated(_ni_concepts, n=20, merge=True, keep_stale=True))
    _gp_long = dict(_annual_dated(["GrossProfit", "GrossProfitLoss"], n=20, merge=True, keep_stale=True))
    # One receivables concept, not a blend. Trade receivables and all current
    # receivables are different lines; merging let one year come from each, so
    # the "unpaid bills piling up" flag compared two different numbers.
    _ar_long = dict(_annual_dated(["AccountsReceivableNetCurrent", "ReceivablesNetCurrent",
                                   "TradeAndOtherCurrentReceivables"], n=20, keep_stale=True))
    # Income tax expense (negative = benefit). A large benefit, such as a
    # valuation-allowance release, inflates one year's profit and EPS.
    _tax_long = dict(_annual_dated(["IncomeTaxExpenseBenefit", "IncomeTaxExpenseContinuingOperations"],
                                   n=20, keep_stale=True))
    # One debt concept, not a blend: LongTermDebt (with current portion) and
    # LongTermDebtNoncurrent are different numbers and must not mix.
    _debt_long = dict(_annual_dated(["LongTermDebt", "LongTermDebtAndCapitalLeaseObligation",
                                     "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtNoncurrent",
                                     "Borrowings", "LongtermBorrowings"], n=20))
    # For enterprise-value multiples (EV/EBIT, EV/EBITDA) over a decade.
    _oi_long = dict(_annual_dated(["OperatingIncomeLoss", "ProfitLossFromOperatingActivities", "OperatingProfit"],
                                  n=20, merge=True, keep_stale=True))
    _da_long = dict(_annual_dated(["DepreciationDepletionAndAmortization", "DepreciationAndAmortization",
                                   "DepreciationAmortizationAndAccretionNet"], n=20, merge=True, keep_stale=True))
    # Book equity by year: banks and insurers are judged on return on equity.
    _eq_long = dict(_annual_dated(["StockholdersEquity",
                                   "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"], n=20))
    _cash_long = dict(_annual_dated(["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents",
                                     "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"], n=20))
    _sbc_long = dict(_annual_dated(["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
                                   n=20, merge=True, keep_stale=True))
    annual_sales = dict(rev_d)
    for end, year in reconciled.items():
        if annual_sales.get(end) == year["revenue"]:
            _oi_long.setdefault(end, year["operating_income"])
    result["business_history"] = [
        {"period_end": end, "revenue": revenue, "cfo": long_cfo.get(end),
         "operating_income": _oi_long.get(end), "da": _da_long.get(end), "cash": _cash_long.get(end),
         "sbc": _sbc_long.get(end),
         "capex": long_capex.get(end), "diluted_shares": _long_shares.get(end),
         "net_income": _ni_long.get(end), "gross_profit": _gp_long.get(end), "equity": _eq_long.get(end),
         "receivables": _ar_long.get(end), "debt": _debt_long.get(end),
         "income_tax": _tax_long.get(end)}
        for end, revenue in rev_d
    ]
    # Shares outstanding from the cover page of the newest filing (dei).
    # Companies with several share classes tag one fact per class on the same
    # date; those add up to the company total.
    try:
        _cover = ((all_facts.get("dei") or {}).get("EntityCommonStockSharesOutstanding") or {}).get("units", {}).get("shares") or []
        _cover = [f for f in _cover if f.get("end") and isinstance(f.get("val"), (int, float)) and f["val"] > 0]
        # A cover page that stopped being tagged undimensioned years ago
        # (Visa: per share class since 2010) leaves one ancient fact behind.
        # Showing "469M shares as of 2010" is worse than showing nothing.
        _latest_fy = rev_d[0][0] if rev_d else None
        if _cover and _latest_fy:
            _cover = [f for f in _cover if str(f["end"]) >= str(int(str(_latest_fy)[:4]) - 1) + str(_latest_fy)[4:]]
        if _cover:
            _newest = max(_cover, key=lambda f: (str(f.get("filed", "")), f["end"]))
            _same = [f for f in _cover if f.get("accn") == _newest.get("accn") and f["end"] == _newest["end"]]
            result["shares_outstanding"] = {"value": float(sum(f["val"] for f in _same)), "as_of": _newest["end"],
                                            "form": _newest.get("form"), "classes": len(_same)}
            # The annual report's own cover page: the like-for-like base for
            # "new shares since the annual report" (cover vs cover). Comparing
            # today's cover count with the year's weighted-average diluted
            # shares called unvested award shares and timing gaps "dilution".
            _annual = [f for f in _cover if str(f.get("form") or "").upper().startswith(("10-K", "20-F", "40-F"))
                       and f.get("accn") != _newest.get("accn")]
            if _annual:
                _a = max(_annual, key=lambda f: (str(f.get("filed", "")), f["end"]))
                _a_same = [f for f in _annual if f.get("accn") == _a.get("accn") and f["end"] == _a["end"]]
                result["shares_outstanding"]["annual"] = {"value": float(sum(f["val"] for f in _a_same)),
                                                          "as_of": _a["end"], "form": _a.get("form")}
    except Exception:
        logger.debug("cover shares unavailable for %s", ticker, exc_info=True)
    def _freshest_quarters(concepts, annual=None):
        # One concept at a time, newest wins. Pooling the first three gave JPM
        # dots from 2013-14: it stopped tagging "Revenues" each quarter then.
        best = []
        for name in concepts:
            qs = _hx.quarterly(_raw([name]), annual if annual is not None else dict(rev_d))
            if qs and (not best or qs[0]["end"] > best[0]["end"]):
                best = qs
        return best

    try:
        result["quarterly"] = {
            "revenue": _freshest_quarters(_REV_CONCEPTS_LONG),
            # Same for profit: AVGO's dots ran 2018-19 because only the first
            # profit concept was read and it stopped being tagged quarterly.
            # ProfitLoss too: Broadcom switched its profit line to it in FY2024,
            # so the dots stopped at Feb '24. Freshest concept still wins.
            "net_income": _freshest_quarters(_ni_concepts, _ni_long),
        }
    except Exception:
        logger.debug("quarterly series unavailable for %s", ticker, exc_info=True)
    # The fiscal year in progress has no 10-K yet; show trailing twelve
    # months from the newest 10-Q instead of leaving the year off.
    try:
        _ttm = {}
        _fy_end = rev_d[0][0] if rev_d else None
        for key, concepts, annual in (("revenue", _REV_CONCEPTS_LONG, dict(rev_d)),
                                      ("cfo", cfo_concepts, long_cfo),
                                      ("capex", capex_concepts, long_capex)):
            for name in concepts:
                hit = _hx.ttm(_raw([name]), _fy_end, annual.get(_fy_end))
                if hit:
                    _ttm[key] = hit
                    break
        if _ttm.get("revenue"):
            result["business_ttm"] = {
                "period_end": _ttm["revenue"]["end"], "months": _ttm["revenue"]["months"],
                "revenue": _ttm["revenue"]["val"],
                "cfo": _ttm["cfo"]["val"] if _ttm.get("cfo", {}).get("end") == _ttm["revenue"]["end"] else None,
                "capex": abs(_ttm["capex"]["val"]) if _ttm.get("capex", {}).get("end") == _ttm["revenue"]["end"] else None,
                "diluted_shares": _hx.latest_quarter_shares(_raw(_share_concepts, "shares"), _fy_end),
            }
    except Exception:
        logger.debug("TTM history unavailable for %s", ticker, exc_info=True)
    if ticker.upper() == "KLAC":
        from kla_filing_mix import fetch
        result["sales_mix"] = fetch(facts, dict(rev_d), get=_req_module.get, agent=_EDGAR_HEADERS["User-Agent"])
    if len(_shares_map) < 3:
        _merged_shares = dict(_annual_dated(_share_concepts, merge=True))
        if len(_merged_shares) > len(_shares_map):
            _shares_map = _merged_shares
    if not _shares_map:
        _shares_map = dict(_annual_dated(["CommonStockSharesOutstanding",
                       "CommonStockSharesIssued",
                       "EntityCommonStockSharesOutstanding"], same_filing=True))
    result["diluted_shares"] = [_shares_map.get(end) for end in _timeline]

    # Return on invested capital for every year, not just the latest. One good
    # year is a cycle; a decade of them is the arithmetic signature of a moat.
    roic_series = [_roic_at(i) for i in range(len(_timeline))]
    result["roic_series"] = roic_series
    result["roic"] = roic_series[0] if roic_series else None

    # Return None only if ALL major sections are missing
    if len(missing) >= 3:
        logger.warning("EDGAR returned insufficient data for %s", ticker)
        return None

    result["_observations"] = evidence.sec_observations(result, facts)
    return result


# ─── Financial Modeling Prep (FMP) data source ───────────────────────────────
# FMP is used as the primary data source when FMP_API_KEY is set in the
# environment.  It avoids the Yahoo Finance IP-based rate-limiting that blocks
# yfinance on cloud-hosted servers like Render.
# Free tier: 250 requests/day — plenty for personal use with 24-hr caching.
# Register at https://financialmodelingprep.com to get a free API key, then
# add FMP_API_KEY to your Render environment variables.

_FMP_API_KEY  = os.environ.get("FMP_API_KEY", "")
# FMP updated their API in 2024: free-tier accounts use the /stable/ base URL
# with ?symbol= query params instead of ticker in the path.
_FMP_BASE_V3     = "https://financialmodelingprep.com/api/v3"
_FMP_BASE_STABLE = "https://financialmodelingprep.com/stable"


def _fmp_get(endpoint: str, params: dict | None = None, ticker: str = "") -> list | dict | None:
    """
    GET from FMP API. Tries the new /stable/ endpoint first (free-tier friendly),
    falls back to the legacy /api/v3/ path. Returns parsed JSON or None on error.
    """
    if not _FMP_API_KEY:
        return None

    base_params = {"apikey": _FMP_API_KEY}
    if ticker:
        base_params["symbol"] = ticker
    if params:
        base_params.update(params)

    # Try /stable/ first (free tier)
    for base in (_FMP_BASE_STABLE, _FMP_BASE_V3):
        try:
            if base == _FMP_BASE_V3 and ticker:
                url = f"{base}/{endpoint}/{ticker}"
                p = {"apikey": _FMP_API_KEY}
                if params:
                    p.update(params)
            else:
                url = f"{base}/{endpoint}"
                p = base_params
            resp = _req_module.get(url, params=p, timeout=15)
            if resp.status_code == 200:
                data = resp.json()
                # FMP returns {"Error Message": "..."} on bad key / no access
                if isinstance(data, dict) and "Error Message" in data:
                    logger.warning("FMP refused data (%s)", endpoint)
                    continue
                return data
            if resp.status_code in (401, 429):
                return None
            logger.warning("FMP API %d for %s (base: %s)", resp.status_code, endpoint, base)
        except Exception as exc:
            if getattr(exc, "provider_status", None) in (401, 429):
                return None
            if not getattr(exc, "provider_cooldown", False):
                logger.warning("FMP request error (%s @ %s): %s", endpoint, base, type(exc).__name__)
    return None


def fetch_fundamentals_fmp(ticker: str) -> dict | None:
    """
    Fetch fundamental data from Financial Modeling Prep.
    Returns the same raw-result dict as fetch_fundamentals_raw(), or None if
    FMP_API_KEY is not configured or if all four API calls fail.
    """
    if not _FMP_API_KEY:
        return None

    result: dict[str, Any] = {
        "ticker": ticker.upper(),
        "missing_fields": [],
        "revenue": [], "gross_profit": [], "operating_income": [],
        "net_income": [], "diluted_eps": [],
        "total_assets": [], "total_liabilities": [], "total_equity": [],
        "current_assets": [], "current_liabilities": [],
        "cash": [], "cash_and_st_investments": [], "short_term_debt": [], "total_debt": [], "goodwill": [],
        "intangible_assets": [], "retained_earnings": [],
        "operating_cash_flow": [], "capex": [], "free_cash_flow": [],
        "financing_cash_flow": [],
        "roe": None, "roic": None, "insider_pct": None,
        "company_name": None, "sector": None, "industry": None,
    }
    missing = result["missing_fields"]

    try:
        # ── Company profile ──────────────────────────────────────────────────
        profile = _fmp_get("profile", ticker=ticker)
        if profile and isinstance(profile, list) and profile:
            p = profile[0]
            result["company_name"] = p.get("companyName")
            result["sector"]       = p.get("sector")
            result["industry"]     = p.get("industry")
        else:
            missing.append("company_info")

        # ── Income statement ─────────────────────────────────────────────────
        # The US ticker first, then the home listing: SKHY trades as an ADS but
        # SK hynix files its statements under 000660.KS.
        try:
            from quarter_fmp import HOME_SYMBOLS as _HOME
        except Exception:
            _HOME = {}
        stmt_sym, inc = ticker, None
        for _cand in [ticker] + list(_HOME.get(ticker.upper(), [])):
            _rows = _fmp_get("income-statement", {"limit": 5, "period": "annual"}, ticker=_cand)
            if _rows and isinstance(_rows, list) and any(isinstance(r, dict) for r in _rows):
                stmt_sym, inc = _cand, [r for r in _rows if isinstance(r, dict)]
                break
        if stmt_sym != ticker:
            result["statement_symbol"] = stmt_sym
        income = evidence.statement_index(inc, stmt_sym)
        inc = list(income.values())
        if inc:
            # Period dates, reporting currency and share counts. Without dates
            # the report card threw every year away; without the currency, won
            # were read as dollars.
            result["fiscal_period_ends"] = list(income)
            _cur = next((r.get("reportedCurrency") for r in inc if r.get("reportedCurrency")), None)
            if _cur:
                result["currency"] = str(_cur).upper()
                result["currency_symbol"] = currency_symbol(result["currency"])
            inc = [r if r.get("reportedCurrency") == _cur else {} for r in inc]
            result["diluted_shares"] = [r.get("weightedAverageShsOutDil") or r.get("weightedAverageShsOut")
                                        for r in inc]
            for row in inc:
                result["revenue"].append(row.get("revenue"))
                result["gross_profit"].append(row.get("grossProfit"))
                result["operating_income"].append(row.get("operatingIncome"))
                result["net_income"].append(row.get("netIncome"))
                result["diluted_eps"].append(row.get("epsdiluted", row.get("epsDiluted")))
        else:
            missing.append("income_statement")

        # ── Balance sheet ────────────────────────────────────────────────────
        bs = _fmp_get("balance-sheet-statement", {"limit": 5, "period": "annual"}, ticker=stmt_sym)
        statements = {"income": inc}
        indexed = evidence.statement_index(bs, stmt_sym, result.get("currency"))
        statements["balance"] = [indexed.get(end, {}) for end in income]
        result["balance_period_ends"] = list(income)
        if bs and isinstance(bs, list):
            for row in statements["balance"]:
                result["total_assets"].append(row.get("totalAssets"))
                result["total_liabilities"].append(row.get("totalLiabilities"))
                result["total_equity"].append(row.get("totalStockholdersEquity"))
                result["current_assets"].append(row.get("totalCurrentAssets"))
                result["current_liabilities"].append(row.get("totalCurrentLiabilities"))
                result["cash"].append(row.get("cashAndCashEquivalents"))
                # Cash alone understates liquidity for companies that park money in
                # short-term investments (KLA: $1.6B cash vs $4.9B cash+STI).
                result["cash_and_st_investments"].append(
                    row.get("cashAndShortTermInvestments") or row.get("cashAndCashEquivalents"))
                # Obligations actually due inside 12 months. The rubric asks whether
                # cash covers a year of obligations, not the entire debt stack.
                result["short_term_debt"].append(row.get("shortTermDebt"))
                result["total_debt"].append(row.get("totalDebt"))
                result["goodwill"].append(row.get("goodwill"))
                result["intangible_assets"].append(row.get("intangibleAssets"))
                result["retained_earnings"].append(row.get("retainedEarnings"))
        else:
            missing.append("balance_sheet")

        # ── Cash flow ────────────────────────────────────────────────────────
        cf = _fmp_get("cash-flow-statement", {"limit": 5, "period": "annual"}, ticker=stmt_sym)
        indexed = evidence.statement_index(cf, stmt_sym, result.get("currency"))
        statements["cash"] = [indexed.get(end, {}) for end in income]
        if cf and isinstance(cf, list):
            for row in statements["cash"]:
                ocf = row.get("operatingCashFlow")
                cap = row.get("capitalExpenditure")
                fcf = row.get("freeCashFlow")
                fin = (row.get("netCashUsedProvidedByFinancingActivities")
                       or row.get("financingActivitiesCashFlow"))
                if cap is not None:
                    cap = abs(cap)
                result["operating_cash_flow"].append(ocf)
                result["capex"].append(cap)
                result["free_cash_flow"].append(fcf)
                result["financing_cash_flow"].append(fin)
        else:
            missing.append("cash_flow")

        # ── Key metrics for ROE / ROIC ───────────────────────────────────────
        km = _fmp_get("key-metrics-ttm", ticker=ticker)
        if km and isinstance(km, list) and km:
            k = km[0]
            roe  = k.get("roeTTM")
            roic = k.get("roicTTM")
            if roe  is not None:
                result["roe"]  = float(roe)  * 100
            if roic is not None:
                result["roic"] = float(roic) * 100

        # A profile alone isn't fundamentals. Returning it hid the next source
        # (Yahoo) and left foreign filers with an empty report card.
        if "income_statement" in missing or len(missing) >= 4:
            logger.warning("FMP returned no data for %s — falling back to yfinance", ticker)
            return None

    except Exception as exc:
        logger.warning("FMP fetch error for %s: %s", ticker, exc)
        return None

    result.update(source="FMP", retrieved_at=evidence.now())
    result["_observations"] = evidence.vendor_observations(result, "FMP", statements)
    return result

# ─── Education blurbs ────────────────────────────────────────────────────────
# The scorecard's "?" content lives in concepts.py now, alongside the rest of
# the library, so a row expander and the concept page cannot drift apart. This
# name is kept because the template and several tests read it, and because the
# engine has no business owning the teaching copy.
#
# Entries carry the original def/why/formula plus the fields the concept store
# adds: slug (to link into the library), name, one_liner, read_it and traps.
from concepts import EDUCATION            # noqa: E402  (re-exported on purpose)

# ─── Red flag definitions ─────────────────────────────────────────────────────

RED_FLAG_DEFS = {
    "restated_financials": "The company has told investors its previously issued financial statements cannot be relied on (8-K item 4.02).",
    "bankruptcy_filing": "The company has filed for bankruptcy or entered receivership (8-K item 1.03).",
    "delisting_notice": "The company has received a delisting or listing-standard notice from its exchange (8-K item 3.01).",
    "auditor_changed": "The company changed its accounting firm (8-K item 4.01).",
    "late_filing": "The company told the SEC it could not file a periodic report on time.",
    "income_positive_fcf_negative": "Net income is positive but Free Cash Flow is negative — earnings may not be backed by real cash.",
    "debt_growing_faster_than_revenue": "Total debt is growing faster than revenue year-over-year — leverage is increasing relative to the business.",
    "goodwill_impairment": "Goodwill impairment detected in the most recent year — a prior acquisition has declined in value.",
    "current_ratio_below_1": "Current ratio is below 1.0 — current liabilities exceed liquid assets, a near-term liquidity risk.",
    "goodwill_over_30pct": "Goodwill + intangibles exceed 30% of total assets — a write-down could vaporize earnings.",
}

# Flags that drop the verdict one full band. current_ratio_below_1 is shown as a
# warning but deliberately excluded: liquidity is already scored in Section 1,
# and downgrading on it as well would count the same weakness twice.
DOWNGRADE_TRIGGERS = {
    "income_positive_fcf_negative",
    "debt_growing_faster_than_revenue",
    "goodwill_impairment",
    "goodwill_over_30pct",
    # Filed disclosures, not derived from the statements. A restatement says
    # the numbers every other row is built from cannot be relied on, so no
    # score computed from them earns a top verdict.
    "restated_financials",
    "bankruptcy_filing",
    "delisting_notice",
}

# Worst-first, so a downgrade can step exactly one band.
VERDICT_BANDS = ["Avoid", "Caution", "Good", "Great Company"]

# Not a band. Zero resolved rows scored zero out of zero, which fell through
# the bands to "Avoid" - a confident negative claim about a company the
# scorecard knows nothing about. Saying nothing is the honest answer.
NO_DATA_VERDICT = "Insufficient Data"


# How much of the 40-point scorecard a filer's data has to answer before the
# verdict is allowed to say so. The score renormalises to 40 regardless of how
# many rows resolved, so a company whose filings supported only six points of
# tests could pass all six and read "Great Company" on that evidence - the
# card said "6 pts available" in small type beside a confident headline.
#
# A cap never lowers a verdict the evidence already earns; it refuses to state
# more confidence than the data supports. Below half the scorecard the verdict
# stops at Caution, and below 70% at Good.
COVERAGE_CAPS = ((0.50, "Caution"), (0.70, "Good"))


def cap_for_coverage(verdict: str, total_possible: float,
                     scale: float = 40) -> tuple[str, str | None]:
    """Verdict limited by how much of the scorecard the filings answered.

    Returns the verdict and, when it was capped, a sentence explaining why.
    """
    if verdict not in VERDICT_BANDS or not scale or total_possible >= scale:
        return verdict, None
    coverage = total_possible / scale
    for threshold, ceiling in COVERAGE_CAPS:
        if coverage >= threshold:
            continue
        if VERDICT_BANDS.index(verdict) <= VERDICT_BANDS.index(ceiling):
            return verdict, None
        return ceiling, (
            f"Only {total_possible:g} of {scale:g} points could be scored from "
            f"this company's filings, so the verdict is held at {ceiling}. "
            f"The rows that did resolve came out at "
            f"{VERDICT_BANDS[VERDICT_BANDS.index(verdict)]} level, but too "
            f"little of the scorecard was answerable to say that with "
            f"confidence.")
    return verdict, None


def apply_downgrade(verdict: str, red_flags: list) -> tuple[str, list]:
    """Drop the verdict one band if any auto-downgrade trigger fired.

    The rubric has always said a trigger drops the verdict a full band, but the
    verdict was computed from the score alone and the flags were only ever
    displayed. A company could report a goodwill impairment and FCF below net
    income and still read "Great Company".
    """
    fired = [flag for flag in (red_flags or []) if flag.get("key") in DOWNGRADE_TRIGGERS]
    if not fired or verdict not in VERDICT_BANDS:
        return verdict, fired
    index = VERDICT_BANDS.index(verdict)
    return VERDICT_BANDS[max(0, index - 1)], fired


# ─── Data fetching ────────────────────────────────────────────────────────────

def _first_row(df, *labels):
    """First row of a Yahoo statement matching any label: exact match on every
    label first, then a containment match. Replaces `_brow(a) or _brow(b)`,
    which raised on a pandas Series whenever `a` existed - and the bare except
    around it then silently dropped the whole statement."""
    if df is None or getattr(df, "empty", True):
        return None
    norm = lambda x: str(x).lower().replace(" ", "").replace("_", "")
    keys = {norm(k): k for k in df.index}
    for label in labels:
        k = keys.get(norm(label))
        if k is not None:
            return df.loc[k]
    for label in labels:
        n = norm(label)
        for key_norm, original in keys.items():
            if n in key_norm:
                return df.loc[original]
    return None


def _safe_val(series, year_offset: int = 0) -> float | None:
    """Safely extract a value from a pandas Series (indexed by date columns)."""
    try:
        if series is None or len(series) == 0:
            return None
        vals = series.values
        if year_offset < len(vals):
            v = vals[year_offset]
            if v is None or (isinstance(v, float) and math.isnan(v)):
                return None
            return float(v)
        return None
    except Exception:
        return None


def _pct_change(new_val: float | None, old_val: float | None) -> float | None:
    if new_val is None or old_val is None or old_val == 0:
        return None
    return (new_val - old_val) / abs(old_val)


def _years(r) -> int:
    return len([x for x in ((r or {}).get("revenue") or []) if isinstance(x, (int, float))])


def fetch_fundamentals_raw(ticker: str) -> dict:
    """EDGAR first; FMP/Yahoo when EDGAR has nothing or too little.

    A company that listed this year (a US IPO with one or two 10-Qs, or a
    foreign ADS whose first 20-F isn't due yet) gives EDGAR under two annual
    revenue figures - not enough for any trend - while Yahoo usually carries
    the three or four years from its prospectus. Use whichever has more."""
    edgar_result = fetch_fundamentals_edgar(ticker)
    if edgar_result is not None and _years(edgar_result) >= 2:
        return edgar_result
    logger.warning("EDGAR has %s for %s, trying FMP/yfinance",
                   "too little" if edgar_result is not None else "nothing", ticker)
    fallback = _fetch_fundamentals_fallback(ticker)
    if isinstance(edgar_result, dict) and isinstance(fallback, dict):
        preferred, other = ((edgar_result, fallback) if _years(fallback) <= _years(edgar_result)
                            else (fallback, edgar_result))
        preferred["_observations"] = preferred.get("_observations", []) + other.get("_observations", [])
    if edgar_result is not None and _years(fallback) <= _years(edgar_result):
        return edgar_result
    if isinstance(fallback, dict) and _years(fallback):
        fallback["data_source_note"] = (
            "No SEC annual filings yet (new listing or foreign filer) — yearly figures from "
            + ("Financial Modeling Prep" if fallback.get("source") == "FMP" else "Yahoo Finance")
            + (f" ({fallback['statement_symbol']})" if fallback.get("statement_symbol") else "")
            + (f", in {fallback['currency']}" if fallback.get("currency") and fallback["currency"] != "USD" else "")
            + ".")
    return fallback


def _fetch_fundamentals_fallback(ticker: str) -> dict:
    """
    Fetch raw financial data and return a structured dict.
    Tries Financial Modeling Prep (FMP) first when FMP_API_KEY is set —
    FMP is not subject to Yahoo Finance's cloud-IP rate-limiting.
    Falls back to yfinance if FMP is not configured or returns no data.
    """

    # ── FMP secondary path (requires FMP_API_KEY env var) ────────────────────
    if _FMP_API_KEY:
        fmp_result = fetch_fundamentals_fmp(ticker)
        if fmp_result is not None:
            return fmp_result
        logger.warning("FMP returned nothing for %s, falling back to yfinance", ticker)

    # ── yfinance fallback ────────────────────────────────────────────────────
    # Quick connectivity check: if Yahoo Finance is unreachable (Render cloud IPs
    # are IP-blocked), return an error immediately instead of hanging for 30s.
    _yf_reachable = False
    try:
        import requests as _rq_check
        _probe = _rq_check.head(
            "https://query1.finance.yahoo.com/v8/finance/chart/AAPL",
            timeout=4,
            headers={"User-Agent": "Mozilla/5.0"},
            allow_redirects=True,
        )
        _yf_reachable = _probe.status_code < 500
    except Exception:
        _yf_reachable = False

    if not _yf_reachable:
        logger.warning("yfinance unreachable for %s — Yahoo Finance is blocking this server's IP. "
                       "EDGAR had no XBRL data for this ticker.", ticker)
        return {
            "ticker": ticker.upper(),
            "missing_fields": ["income_statement", "balance_sheet", "cash_flow"],
            "company_name": None, "sector": None, "industry": None,
            "roe": None, "roic": None, "insider_pct": None,
            "revenue": [], "gross_profit": [], "operating_income": [], "net_income": [], "diluted_eps": [],
            "total_assets": [], "total_liabilities": [], "total_equity": [],
            "current_assets": [], "current_liabilities": [], "cash": [],
            "total_debt": [], "goodwill": [], "intangible_assets": [], "retained_earnings": [],
            "operating_cash_flow": [], "capex": [], "free_cash_flow": [], "financing_cash_flow": [],
            "error": (
                f"No SEC EDGAR data found for {ticker}. "
                "This ticker may not file with the SEC (foreign stock not listed as ADR), "
                "may be too new (recent IPO with no annual filing yet), or may use a "
                "different ticker symbol in EDGAR. Try the full exchange ticker if this is an ADR."
            ),
        }

    missing: list[str] = []
    result: dict[str, Any] = {
        "ticker": ticker.upper(),
        "missing_fields": [],
        # Income statement (up to 5 years, most-recent first)
        "revenue":          [],
        "gross_profit":     [],
        "operating_income": [],
        "net_income":       [],
        "diluted_eps":      [],
        # Balance sheet
        "total_assets":         [],
        "total_liabilities":    [],
        "total_equity":         [],
        "current_assets":       [],
        "current_liabilities":  [],
        "cash":                 [],
        "total_debt":           [],
        "goodwill":             [],
        "intangible_assets":    [],
        "retained_earnings":    [],
        # Cash flow
        "operating_cash_flow":  [],
        "capex":                [],
        "free_cash_flow":       [],
        "financing_cash_flow":  [],
        # Info fields
        "roe":              None,
        "roic":             None,
        "insider_pct":      None,
        "company_name":     None,
        "sector":           None,
        "industry":         None,
    }

    try:
        import yfinance as yf  # type: ignore
        import requests as _requests
    except ImportError:
        result["error"] = "yfinance is not installed on this server."
        return result

    try:
        # Use a browser-like session to avoid Yahoo Finance rate-limiting on cloud hosts
        _session = _requests.Session()
        _session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
        })
        t = yf.Ticker(ticker, session=_session)
        _info_cache: dict = {}  # shared info dict — fetched once, reused everywhere
        # Statements: the US ticker first, then the home listing. SKHY trades as
        # an ADS but Yahoo files SK hynix's statements under 000660.KS.
        t_info = t
        try:
            from quarter_fmp import HOME_SYMBOLS as _HOME
        except Exception:
            _HOME = {}
        for _cand in [ticker] + list(_HOME.get(ticker.upper(), [])):
            _tc = t if _cand == ticker else yf.Ticker(_cand, session=_session)
            try:
                _probe_df = _tc.income_stmt
            except Exception:
                _probe_df = None
            if _probe_df is not None and not _probe_df.empty:
                t = _tc
                result["statement_symbol"] = _cand
                break

        # ── Info ──────────────────────────────────────────────────────────────
        try:
            _info_cache.update(t_info.info or {})
            info = _info_cache
            result["company_name"] = info.get("longName") or info.get("shortName")
            result["sector"]       = info.get("sector")
            result["industry"]     = info.get("industry")
            # ROE from info (yfinance pre-computes it)
            roe_raw = info.get("returnOnEquity")
            if roe_raw is not None:
                result["roe"] = float(roe_raw) * 100  # convert to %
            # ROIC — yfinance doesn't expose this directly; compute manually later
            # Insider ownership %
            insider_pct = info.get("heldPercentInsiders")
            if insider_pct is not None:
                result["insider_pct"] = float(insider_pct) * 100
        except Exception as e:
            logger.debug("fundamentals info fetch error %s: %s", ticker, e)
            missing.append("company_info")

        # ── Income statement ──────────────────────────────────────────────────
        try:
            inc = None
            for _attr in ("income_stmt", "financials"):
                try:
                    _df = getattr(t, _attr)
                    if _df is not None and not _df.empty:
                        inc = _df
                        break
                except Exception:
                    continue
            inc = evidence.align_frame(inc)
            if inc is not None and not inc.empty:
                def _norm(text):
                    return str(text).lower().replace(" ", "").replace("_", "")

                def _row(*labels):
                    """First row matching any label, exact match preferred.

                    Two bugs lived here. Callers chained alternatives with
                    `_row(a) or _row(b)`, but `or` on a pandas Series raises
                    ValueError - and the whole block sits under a bare `except`,
                    so any successful match silently killed the entire income
                    statement. And a bare substring test let a short label match
                    a different metric: "ebit" matches "ebitda".
                    """
                    keys = {_norm(k): k for k in inc.index}
                    for label in labels:                       # exact wins
                        key = keys.get(_norm(label))
                        if key is not None:
                            return inc.loc[key]
                    for label in labels:                       # then prefix
                        norm = _norm(label)
                        if len(norm) < 5:
                            continue    # too short to disambiguate safely
                        for key_norm, original in keys.items():
                            if key_norm.startswith(norm):
                                return inc.loc[original]
                    return None

                rev_row  = _row("Total Revenue", "Revenue")
                gp_row   = _row("Gross Profit", "GrossProfit")
                oi_row   = _row("Operating Income", "OperatingIncome", "EBIT")
                ni_row   = _row("Net Income", "NetIncome", "Net Income Common Stockholders")

                n_years = min(5, inc.shape[1])
                # Period dates and reporting currency. Without dates every
                # year was thrown away by the report card; without the
                # currency, won were read as dollars.
                result["fiscal_period_ends"] = [str(c)[:10] for c in list(inc.columns)[:n_years]]
                try:
                    _cur = ((t.info or {}) if t is not t_info else _info_cache).get("financialCurrency")
                except Exception:
                    _cur = None
                if _cur:
                    result["currency"] = str(_cur).upper()
                    result["currency_symbol"] = currency_symbol(result["currency"])
                sh_row = _row("Diluted Average Shares", "Basic Average Shares")
                result["diluted_shares"] = [_safe_val(sh_row, i) for i in range(n_years)]
                for i in range(n_years):
                    result["revenue"].append(_safe_val(rev_row, i))
                    result["gross_profit"].append(_safe_val(gp_row, i))
                    result["operating_income"].append(_safe_val(oi_row, i))
                    result["net_income"].append(_safe_val(ni_row, i))

                # Never substitute forward EPS or a partial rolling quarter sum.
                eps_row = _row("Diluted EPS")
                result["diluted_eps"] = [_safe_val(eps_row, i) for i in range(n_years)]
            else:
                missing.append("income_statement")
        except Exception as e:
            logger.debug("fundamentals income stmt error %s: %s", ticker, e)
            missing.append("income_statement")

        # ── Balance sheet ─────────────────────────────────────────────────────
        try:
            bs = t.balance_sheet  # annual, most recent first
            if bs is None or bs.empty:
                try:
                    bs = t.quarterly_balance_sheet
                except Exception:
                    bs = None
            ends = result.get("fiscal_period_ends", [])
            bs = evidence.align_frame(bs, ends)
            result["balance_period_ends"] = ends
            if bs is not None and not bs.empty:
                def _brow(*labels):
                    return _first_row(bs, *labels)

                n_years = min(5, bs.shape[1])
                ta_row   = _brow("Total Assets", "TotalAssets")
                tl_row   = _brow("Total Liabilities Net Minority Interest", "Total Liabilities", "TotalLiabilities")
                eq_row   = _brow("Stockholders Equity", "Total Equity Gross Minority Interest", "Common Stock Equity", "StockholdersEquity")
                ca_row   = _brow("Current Assets", "CurrentAssets")
                cl_row   = _brow("Current Liabilities", "CurrentLiabilities")
                cash_row = _brow("Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments", "CashAndCashEquivalents")
                debt_row = _brow("Total Debt", "Long Term Debt And Capital Lease Obligation", "TotalDebt")
                gw_row   = _brow("Goodwill")
                ia_row   = _brow("Intangible Assets", "Other Intangible Assets", "OtherIntangibleAssets")
                re_row   = _brow("Retained Earnings", "RetainedEarnings")

                for i in range(n_years):
                    result["total_assets"].append(_safe_val(ta_row, i))
                    result["total_liabilities"].append(_safe_val(tl_row, i))
                    result["total_equity"].append(_safe_val(eq_row, i))
                    result["current_assets"].append(_safe_val(ca_row, i))
                    result["current_liabilities"].append(_safe_val(cl_row, i))
                    result["cash"].append(_safe_val(cash_row, i))
                    result["total_debt"].append(_safe_val(debt_row, i))
                    result["goodwill"].append(_safe_val(gw_row, i))
                    result["intangible_assets"].append(_safe_val(ia_row, i))
                    result["retained_earnings"].append(_safe_val(re_row, i))
            else:
                missing.append("balance_sheet")
        except Exception as e:
            logger.debug("fundamentals balance sheet error %s: %s", ticker, e)
            missing.append("balance_sheet")

        # ── Cash flow ─────────────────────────────────────────────────────────
        try:
            cf = None
            for _attr in ("cash_flow", "cashflow"):
                try:
                    _df = getattr(t, _attr)
                    if _df is not None and not _df.empty:
                        cf = _df
                        break
                except Exception:
                    continue
            cf = evidence.align_frame(cf, result.get("fiscal_period_ends", []))
            if cf is not None and not cf.empty:
                def _crow(*labels):
                    return _first_row(cf, *labels)

                n_years = min(5, cf.shape[1])
                ocf_row  = _crow("Operating Cash Flow", "Cash From Operations", "CashFlowFromContinuingOperatingActivities")
                cap_row  = _crow("Capital Expenditure", "Purchase Of Property Plant And Equipment", "CapitalExpenditure")
                fcf_row  = _crow("Free Cash Flow", "FreeCashFlow")
                fin_row  = _crow("Financing Activities", "Cash Flow From Financing", "CashFlowFromContinuingFinancingActivities")

                for i in range(n_years):
                    ocf = _safe_val(ocf_row, i)
                    cap = _safe_val(cap_row, i)
                    fcf_direct = _safe_val(fcf_row, i)
                    # CapEx in yfinance is typically negative; make it positive
                    if cap is not None:
                        cap = abs(cap)
                    # Compute FCF if not directly available
                    if fcf_direct is not None:
                        fcf = fcf_direct
                    elif ocf is not None and cap is not None:
                        fcf = ocf - cap
                    else:
                        fcf = None

                    result["operating_cash_flow"].append(ocf)
                    result["capex"].append(cap)
                    result["free_cash_flow"].append(fcf)
                    result["financing_cash_flow"].append(_safe_val(fin_row, i))
            else:
                missing.append("cash_flow")
        except Exception as e:
            logger.debug("fundamentals cash flow error %s: %s", ticker, e)
            missing.append("cash_flow")

        # Undated quote fields, forward EPS and EBITDA are not FY statements.
        # ── ROIC (manual calc) ────────────────────────────────────────────────
        try:
            oi0  = result["operating_income"][0] if result["operating_income"] else None
            ni0  = result["net_income"][0] if result["net_income"] else None
            eq0  = result["total_equity"][0] if result["total_equity"] else None
            dt0  = result["total_debt"][0] if result["total_debt"] else None
            if oi0 and ni0 and eq0 is not None and dt0 is not None:
                # Estimate tax rate from net income vs operating income
                tax_rate = max(0, min(0.40, 1 - (ni0 / oi0))) if oi0 != 0 else 0.21
                nopat = oi0 * (1 - tax_rate)
                invested_capital = (eq0 or 0) + (dt0 or 0)
                if invested_capital > 0:
                    result["roic"] = (nopat / invested_capital) * 100
        except Exception:
            pass

    except Exception as e:
        logger.warning("fundamentals_engine fetch error for %s: %s", ticker, e)
        result["error"] = str(e)

    result.update(source="Yahoo", retrieved_at=evidence.now())
    empty = [{} for _ in result.get("fiscal_period_ends", [])]
    result["_observations"] = evidence.vendor_observations(
        result, "Yahoo", {group: empty for group in ("income", "balance", "cash")})
    if result["revenue"]:
        missing[:] = [m for m in missing if m != "income_statement"]
    if result["total_assets"]:
        missing[:] = [m for m in missing if m != "balance_sheet"]
    if result["free_cash_flow"] or result["operating_cash_flow"]:
        missing[:] = [m for m in missing if m != "cash_flow"]

    result["missing_fields"] = list(set(missing))
    return result


# ─── Scoring ──────────────────────────────────────────────────────────────────

def _score_check(condition, points: int) -> tuple[int, int, object]:
    """Score one row. Returns (earned, available, passed).

    ``condition`` is True, False, None for missing — or a fraction between 0
    and 1 for partial credit. Some criteria are not honestly binary: a company
    two years into a three-year revenue streak has not met the test, but it is
    not in the same position as one whose revenue is falling, and scoring both
    zero throws away the distinction. Free cash flow at 0.78x of net income is
    the same shape of answer.

    Partial always earns at least one point and always less than full, so it
    can never be mistaken for either neighbour.
    """
    if condition is None:
        return 0, 0, None
    if condition is True or condition is False:
        return (points if condition else 0), points, bool(condition)
    try:
        fraction = float(condition)
    except (TypeError, ValueError):
        return 0, 0, None
    if fraction >= 1:
        return points, points, True
    if fraction <= 0:
        return 0, points, False
    earned = min(max(1, round(points * fraction)), max(points - 1, 0))
    return earned, points, "partial"


_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def listing_notice(filing_signals: dict | None, company: str | None, today: date | None = None) -> dict | None:
    """A new US listing whose first annual report isn't filed yet.

    Its statements aren't in the SEC's structured data until the first 10-K /
    20-F, so cash-flow and several balance-sheet checks can't be scored and
    read N/A. Say so plainly, with roughly when that report is due, so N/A
    reads as "not yet" instead of "broken".
    """
    lst = (filing_signals or {}).get("listing") or {}
    reg = lst.get("registered")
    if not reg or lst.get("annual_reports_on_file"):
        return None
    today = today or date.today()
    foreign = bool(lst.get("foreign_filer"))
    form = "20-F" if foreign else "10-K"
    expected = None
    fye = str(lst.get("fiscal_year_end") or "")
    try:
        filed = datetime.strptime(str(reg.get("filed"))[:10], "%Y-%m-%d").date()
        if len(fye) == 4 and fye.isdigit():
            mm, dd = int(fye[:2]), int(fye[2:])
            year = filed.year
            end = date(year, mm, min(dd, 28))
            if end < filed:
                end = date(year + 1, mm, min(dd, 28))
            # 20-F: within four months of year end; 10-K: about 60-90 days.
            due_m = mm + (4 if foreign else 3)
            due = date(end.year + (due_m - 1) // 12, (due_m - 1) % 12 + 1, 1)
            expected = f"{_MONTHS[due.month - 1]} {due.year}"
    except (TypeError, ValueError):
        filed = None
    who = company or "This company"
    text = (f"{who} listed in the US recently ({reg.get('form')} filed "
            f"{_MONTHS[filed.month - 1] + ' ' + str(filed.year) if filed else reg.get('filed')}) and hasn't filed "
            f"its first annual report ({form}) with the SEC yet"
            + (f" — expected around {expected}" if expected else "") + ". "
            "Until then its full statements aren't in the SEC's data, so the cash-flow checks and some "
            "balance-sheet checks can't be scored and show N/A. The rows that did score use a data "
            "provider's last-12-month figures. Treat this grade as incomplete; it fills in once that report is filed.")
    return {"title": "New US listing — first annual report not filed yet", "text": text,
            "form": form, "expected": expected}


def data_checks(nm: float | None, om: float | None, eps_growth: float | None, currency: str = "USD") -> list:
    """Numbers that can't all be right at once — flagged, not silently scored.

    A net margin above the operating margin needs a large one-off gain below
    the operating line; far more often one of the two is from a different
    period, currency or share basis than the other.
    """
    out = []
    if nm is not None and om is not None and nm > om + 5:
        out.append({"key": "net_margin",
                    "text": f"Net margin ({nm:.1f}%) is above operating margin ({om:.1f}%). That needs a big one-off "
                            "gain below the operating line; more often one of the two figures comes from a different "
                            "period or source. Check the latest report before relying on either."})
    elif nm is not None and nm > 80:
        out.append({"key": "net_margin",
                    "text": f"Net margin of {nm:.1f}% is far above what operating businesses earn — verify it in the report."})
    if eps_growth is not None and abs(eps_growth) > 300:
        out.append({"key": "eps_growth",
                    "text": f"EPS growth of {eps_growth:+.1f}% is extreme. Booms can do this, but "
                            + ("for a company reporting in " + currency + " through a US listing, share-basis or "
                               "currency mix-ups are common — " if currency and currency != "USD" else "")
                            + "confirm it against the reported EPS."})
    return out


def score_fundamentals(raw: dict) -> dict:
    """
    Score a raw fundamentals dict and return a structured scorecard.

    When raw["_ttm_metrics"] is populated (by finnhub_ttm.build_fundamentals_data),
    TTM/quarterly values are preferred over annual snapshots:
      - Gross / operating / net margin trend: TTM value replaces position-0 in series
      - Current ratio, D/E ratio: quarterly values from Finnhub override balance-sheet calc
      - FCF: TTM FCF (from Finnhub metric or computed from quarterly) overrides annual FCF
      - ROE / ROIC: TTM values already injected into raw["roe"] / raw["roic"] by build_fundamentals_data

    Returns dict with sections, total_score, max_possible, verdict, red_flags,
    partial_score, scored_metrics, total_metrics, and per-metric metadata.
    """

    def v(lst, i=0):
        """Get value at index i from list, None if missing."""
        try:
            val = lst[i] if lst and i < len(lst) else None
            return val
        except (IndexError, TypeError):
            return None

    # ── Extract TTM overlay ───────────────────────────────────────────────────
    ttm = raw.get("_ttm_metrics", {}) or {}

    def _ttm_period_label(key: str) -> str:
        """Return the period label for a metric key given the TTM source."""
        if ttm.get(key) is not None:
            period = ttm.get("period_end") or "TTM"
            return f"TTM (ends {period})" if period else "TTM"
        return "Annual"

    def _ttm_source(key: str) -> str:
        """Return the source endpoint string for a given TTM metric key."""
        src_map = {
            "gross_margin_ttm":     "finnhub_metric",
            "operating_margin_ttm": "finnhub_metric",
            "net_margin_ttm":       "finnhub_metric",
            "roe_ttm":              "finnhub_metric",
            "roi_ttm":              "finnhub_metric",
            "current_ratio_q":      "finnhub_metric",
            "de_ratio_q":           "finnhub_metric",
            "fcf_ttm_usd":          ttm.get("sources", {}).get("fcf", "annual"),
        }
        return src_map.get(key, "annual")

    # ── Pre-compute helper values ─────────────────────────────────────────────
    cr0 = (v(raw.get("current_assets", [])) / v(raw.get("current_liabilities", []))
           if v(raw.get("current_assets", [])) and v(raw.get("current_liabilities", [])) and v(raw.get("current_liabilities", [])) != 0
           else None)
    cr0_source = "annual"
    cr0_period = "Annual"
    # Keep the figure the balance sheet gives, because the working line shows
    # that division. Replacing the headline without it produced a row reading
    # "3,088.35B / 1,308.66B = 2.36" beside a value of 2.46, with nothing on
    # the row to say the second number came from somewhere else.
    cr0_annual = cr0

    # Prefer Finnhub quarterly current ratio
    if ttm.get("current_ratio_q") is not None:
        cr0 = ttm["current_ratio_q"]
        cr0_source = "finnhub_metric"
        cr0_period = "Quarterly (latest)"

    total_equity = v(raw.get("total_equity", []))
    total_debt   = v(raw.get("total_debt", []))
    de_ratio = (total_debt / total_equity
                if total_debt is not None and total_equity and total_equity != 0
                else None)
    de_source = "annual"
    de_period = "Annual"
    de_annual = de_ratio

    # Prefer Finnhub quarterly D/E ratio
    if ttm.get("de_ratio_q") is not None:
        provider_de = ttm["de_ratio_q"]
        # Guard against a provider unit change. If the quarterly figure disagrees
        # with the balance-sheet computation by more than 10x, something is being
        # reported in different units - keep the number we derived ourselves.
        accepted = de_ratio is None or de_ratio <= 0 or 0.1 <= (provider_de / de_ratio) <= 10
        logger.info(
            "fundamentals D/E  ticker=%s  computed=%s (debt=%s equity=%s)  provider=%s  accepted=%s",
            raw.get("ticker"), de_ratio, total_debt, total_equity, provider_de, accepted,
        )
        # Only claim the provider when the provider's figure was actually used.
        # These sat outside the branch, so a value rejected as a unit mismatch —
        # the exact case this guard exists for — still displayed as reported by
        # Finnhub for the latest quarter, when it was computed here from the
        # annual balance sheet.
        if accepted:
            de_ratio = provider_de
            de_source = "finnhub_metric"
            de_period = "Quarterly (latest)"

    # Liquidity: cash plus short-term investments against obligations due inside a
    # year. The previous check compared bare cash against TOTAL debt, which failed
    # any company carrying termed-out long-term debt regardless of when it matures.
    # Both sides of this comparison are read at the newest period end that
    # actually carries both. Taking index 0 on each meant that a year where the
    # filer had not yet tagged its current maturities produced None on one side
    # only, and the row fell back to comparing cash against the entire debt
    # stack — which is how a company with zero current maturities kept failing
    # a test it passes trivially.
    _cash_list = raw.get("cash", []) or []
    _liquid_list = raw.get("cash_and_st_investments", []) or []
    _std_list = raw.get("short_term_debt", []) or []
    cash0 = v(_cash_list)
    liquid0 = v(_liquid_list)
    if liquid0 is None:
        liquid0 = cash0
    near_term_debt = None
    _cover_period = None
    _balance_ends = raw.get("balance_period_ends") or raw.get("fiscal_period_ends") or []
    # The scan was unbounded, so a filer that stopped tagging its current
    # maturities kept scoring full marks off whichever old year still had
    # them - TSMC passed this row on a 2021 balance sheet in 2026, four years
    # of debt issuance later. One year of lag is a filing that has not landed
    # yet; beyond that the figure is not evidence about today, and the row
    # falls through to the stricter cash-against-all-debt comparison below.
    _MAX_COVER_LAG = 2
    for _i in range(min(_MAX_COVER_LAG,
                        max(len(_std_list), len(_liquid_list), len(_cash_list)))):
        if _i and _balance_ends and years_between({"period_end": v(_balance_ends)},
                                                 {"period_end": v(_balance_ends, _i)}) != 1:
            break
        _debt_i = v(_std_list, _i)
        _liq_i = v(_liquid_list, _i)
        if _liq_i is None:
            _liq_i = v(_cash_list, _i)
        if _debt_i is not None and _liq_i is not None:
            near_term_debt, liquid0 = _debt_i, _liq_i
            cash0 = v(_cash_list, _i)
            if _i < len(_balance_ends):
                _cover_period = _balance_ends[_i]
            break
    liquid_label = ("cash and short-term investments"
                    if liquid0 is not None and cash0 is not None and liquid0 != cash0
                    else "cash and equivalents")
    cash_cover_basis = "debt due within a year"
    if near_term_debt is None:
        # No current-portion disclosure available; fall back to the old, stricter
        # comparison rather than silently passing everything.
        near_term_debt = total_debt
        _cover_period = v(_balance_ends)
        cash_cover_basis = "total debt (current portion unavailable)"
    cash_covers_debt = (liquid0 >= near_term_debt
                        if liquid0 is not None and near_term_debt is not None else None)

    # Retained earnings growing?
    re_vals = [v(raw.get("retained_earnings", []), i) for i in range(min(4, len(raw.get("retained_earnings", []))))]
    re_growing = None
    if len([x for x in re_vals if x is not None]) >= 2:
        valid_re = [(i, x) for i, x in enumerate(re_vals) if x is not None]
        re_growing = all(valid_re[i][1] > valid_re[i+1][1] for i in range(len(valid_re)-1))

    # Goodwill ratio
    gw0 = v(raw.get("goodwill", []))
    ia0 = v(raw.get("intangible_assets", []))
    ta0 = v(raw.get("total_assets", []))
    gw_ratio = ((gw0 + ia0) / ta0 if ta0 and ta0 > 0 and gw0 is not None and ia0 is not None else None)
    gw_ok = (gw_ratio < 0.30 if gw_ratio is not None else None)

    # Revenue growth 3+ consecutive years
    rev_vals = [v(raw.get("revenue", []), i) for i in range(min(4, len(raw.get("revenue", []))))]
    ends = raw.get("fiscal_period_ends") or []
    annual = {"history": [{"year_offset": i, "period_end": v(ends, i), "revenue": value}
                           for i, value in enumerate(rev_vals)]}
    valid_rev = list(enumerate(consecutive(annual, "revenue")))
    # The label and the rubric both say "3+ consecutive years", but this checked
    # only two year-over-year increases. KLA passed on a two-year run while FY24
    # revenue had fallen 6.5%, which breaks the streak the label claims.
    rev_growth = None
    rev_streak = 0
    for i in range(len(valid_rev) - 1):
        if valid_rev[i][1] > valid_rev[i + 1][1]:
            rev_streak += 1
        else:
            break
    if len(valid_rev) >= 4:
        # Two years into a three-year streak is not a pass, and it is not the
        # same answer as revenue going backwards either.
        rev_growth = True if rev_streak >= 3 else (0.5 if rev_streak == 2 else False)
    elif len(valid_rev) >= 2:
        # Not enough history to prove three consecutive years. An unbroken run
        # across what there is earns partial credit; a decline still fails.
        # This used to award full marks for clearing a bar the data cannot
        # reach — two years of history and one increase read as a three-year
        # streak.
        rev_growth = 0.5 if rev_streak >= (len(valid_rev) - 1) else False
    elif len(valid_rev) == 1:
        # One number is not a trend in either direction.
        rev_growth = None

    # Gross margin trend
    def _margin(num_vals, den_vals):
        # Five years, matching the history table. This capped at four, so the
        # oldest row in the table always read N/A even when both inputs were
        # present for it.
        margins = []
        for i in range(min(5, max(len(num_vals), len(den_vals)))):
            num, den = v(num_vals, i), v(den_vals, i)
            if num is not None and den and den != 0:
                margins.append(num / den)
            else:
                margins.append(None)
        return margins

    gm_series = _margin(raw.get("gross_profit", []), raw.get("revenue", []))
    om_series = _margin(raw.get("operating_income", []), raw.get("revenue", []))
    nm_series = _margin(raw.get("net_income", []), raw.get("revenue", []))
    annual_gm_series = list(gm_series)
    annual_om_series = list(om_series)
    annual_nm_series = list(nm_series)

    # ── TTM margin injection: replace position-0 with TTM scalars ─────────────
    # A TTM scalar may supplement FY only when its own end is known and newer.
    # Undated or stale vendor observations remain supplemental, not graded.
    gm_source = "annual"
    om_source = "annual"
    nm_source = "annual"

    if usable_ttm_margin(ttm.get("gross_margin_ttm"), ttm.get("metric_period_end"), v(ends)):
        gm_series = [ttm["gross_margin_ttm"]] + list(gm_series[1:])
        gm_source = "finnhub_metric"

    if usable_ttm_margin(ttm.get("operating_margin_ttm"), ttm.get("metric_period_end"), v(ends)):
        om_series = [ttm["operating_margin_ttm"]] + list(om_series[1:])
        om_source = "finnhub_metric"

    if usable_ttm_margin(ttm.get("net_margin_ttm"), ttm.get("metric_period_end"), v(ends)):
        nm_series = [ttm["net_margin_ttm"]] + list(nm_series[1:])
        nm_source = "finnhub_metric"

    def _trending_up(series):
        valid = [(i, x) for i, x in enumerate(series) if x is not None]
        if len(valid) < 2:
            return None
        return valid[0][1] >= valid[-1][1]  # most-recent >= oldest (stable/rising)

    def _margin_ok(series, abs_threshold=None):
        """Trend check with absolute fallback when only 1 data point is available."""
        valid = [(i, x) for i, x in enumerate(series) if x is not None]
        if len(valid) >= 2:
            return valid[0][1] >= valid[-1][1]  # most-recent >= oldest
        if len(valid) == 1 and abs_threshold is not None:
            return valid[0][1] >= abs_threshold  # single-year absolute check
        return None

    gm_ok = _margin_ok(gm_series, abs_threshold=0.30)
    om_ok = _margin_ok(om_series, abs_threshold=0.10)
    # Missing data must leave the row unscored, not fail it. Both branches here
    # returned a bool, so the `else None` was unreachable and a company with no
    # net income figure at all was marked failed — it entered the denominator
    # and pushed the verdict down while the row displayed "N/A".
    _nm_latest = nm_series[0] if nm_series else None
    if _nm_latest is None:
        _ni_latest = v(raw.get("net_income", []), 0)
        _nm_latest = None if _ni_latest is None else (1.0 if _ni_latest > 0 else -1.0)
    if _nm_latest is None:
        nm_ok = None
    elif _nm_latest <= 0:
        nm_ok = False
    else:
        nm_ok = _margin_ok(nm_series, abs_threshold=0.05)

    # EPS growing — use TTM EPS growth if available
    eps_vals, eps_split_trimmed = split_adjusted_series(
        raw.get("diluted_eps", []), raw.get("net_income", []))
    eps_growing = None
    eps_source = "annual"
    ttm_eps_growth = ttm.get("eps_growth_ttm_yoy")  # percentage, e.g. 15.4
    if ttm_eps_growth is not None:
        eps_growing = ttm_eps_growth > 0
        eps_source = "finnhub_metric"
    elif len([x for x in eps_vals if x is not None]) >= 2:
        valid_eps = [(i, x) for i, x in enumerate(eps_vals) if x is not None]
        eps_growing = (valid_eps[0][1] > valid_eps[-1][1]) if valid_eps else None

    # FCF — prefer TTM FCF over annual snapshot.
    # The TTM figure is in dollars. Revenue and net income come from the
    # filing, which for a 20-F filer is its own currency, and the rows below
    # divide one by the other: a dollar FCF over a New Taiwan dollar revenue
    # is an FCF margin off by a factor of thirty, and it reads as plausible.
    # A filer that does not report in dollars keeps its annual figure.
    _reports_in_usd = raw.get("currency", None if raw.get("source") else "USD") == "USD"
    annual_fcf = fcf0 = v(raw.get("free_cash_flow", []))
    fcf_source = "annual"
    if _reports_in_usd and ttm.get("fcf_ttm_usd") is not None:
        fcf0 = ttm["fcf_ttm_usd"]
        fcf_source = ttm.get("sources", {}).get("fcf") or "finnhub_metric"

    ni0  = v(raw.get("net_income", []))
    ocf0 = v(raw.get("operating_cash_flow", []))

    fcf_positive = (fcf0 > 0 if fcf0 is not None else None)
    # Earnings quality is a spectrum, not a gate. Cash at or above reported
    # profit is the pass. Cash at three-quarters of it is a company absorbing
    # working capital, which is worth flagging and worth distinguishing from
    # one whose earnings are barely backed by cash at all.
    def _earnings_quality(fcf, ni):
        if fcf is None or ni is None or ni <= 0:
            return None
        ratio = fcf / ni
        if ratio >= 1.0:
            return True
        # A fixed single point of the three, not a sliding scale. Scaling with
        # the ratio would hand 0.78x two of three marks, which reads as a near
        # pass; it is the one line on a strong card that actually fails, and
        # the score should say so while still separating it from a company
        # whose earnings are barely backed by cash at all.
        return (1 / 3) if ratio >= 0.75 else False

    fcf_ge_ni = _earnings_quality(annual_fcf, ni0)

    ocf_vals = [v(raw.get("operating_cash_flow", []), i) for i in range(min(4, len(raw.get("operating_cash_flow", []))))]
    ocf_growing = _trending_up(ocf_vals) if len([x for x in ocf_vals if x is not None]) >= 2 else None

    # CapEx ratio
    capex0  = v(raw.get("capex", []))
    rev0    = v(raw.get("revenue", []))
    capex_ratio = (capex0 / rev0 if capex0 is not None and rev0 and rev0 != 0 else None)
    capex_ok    = (capex_ratio <= 0.10 if capex_ratio is not None else None)

    # Debt financing check — positive and large financing CF is a warning
    fin_cf0 = v(raw.get("financing_cash_flow", []))
    not_debt_reliant = None
    if fin_cf0 is not None and ocf0 is not None and ocf0 != 0:
        not_debt_reliant = not (fin_cf0 > 0 and fin_cf0 > abs(ocf0) * 0.5)

    # Quality metrics (ROE / ROIC already injected into raw by build_fundamentals_data)
    roe  = raw.get("roe")
    roic = raw.get("roic")
    import business_type as _bt
    btype = _bt.classify(raw.get("ticker", ""), raw.get("sector"), raw.get("industry"), raw.get("_hints"))
    industry = rubric.profile(dict(raw, business_type=btype))
    kind = industry["kind"]
    if kind == "capital_markets":
        btype = "bank"
    elif kind in ("bank", "insurer"):
        btype = kind
    bt_skip = _bt.SKIP[btype] | rubric.SKIPS.get(kind, set())
    bt_flags_off = _bt.FLAGS_OFF[btype] | rubric.FLAG_OFF.get(kind, set())
    # Banks and insurers run on borrowed money by design: 12% ROE is a strong
    # one for them, where 15% is the bar for an asset-light business.
    roe_bar = 12 if btype in ("bank", "insurer") else 15
    roe_ok  = (roe  > roe_bar if roe  is not None else None)
    roic_ok = (roic > 10 if roic is not None else None)
    roe_source = ("finnhub_metric" if ttm.get("roe_ttm") is not None else
                  "provider_ttm" if raw.get("source") in ("FMP", "Yahoo") else "annual")
    roic_source = ("finnhub_metric" if ttm.get("roi_ttm") is not None else
                   "provider_ttm" if raw.get("source") == "FMP" else "annual")

    # ── Moat evidence: durable returns on capital ────────────────────────────
    # This row used to be unscorable by design, which quietly removed its
    # points from the denominator. A moat cannot be read off a single number,
    # but the trace one leaves can: competition drags returns on capital down,
    # so a company that holds ROIC above its cost of capital for years while
    # its gross margin holds is being protected by something.
    roic_years = [x for x in (raw.get("roic_series") or []) if x is not None]
    gm_valid = [x for x in gm_series if x is not None]
    gm_erosion = (gm_valid[-1] - gm_valid[0]) if len(gm_valid) >= 2 else None
    moat_ok = None
    if len(roic_years) >= 3:
        moat_ok = (all(x > 10.0 for x in roic_years)
                   and (gm_erosion is None or gm_erosion <= 0.03))

    # ── Share count: is your slice growing or shrinking? ─────────────────────
    # Replaces a row that awarded two points for an insider-ownership field
    # merely being present, from a provider this host cannot reach.
    # A split multiplies the share count and leaves earnings alone, which is
    # the same signature the EPS series already guards against, in the opposite
    # direction. KLA's count read 152M -> 1,320M and the row reported 770%
    # dilution. If a break survives the same-filing rule, drop everything on
    # the far side of it rather than compare two bases.
    share_series, shares_split_trimmed = split_adjusted_series(
        raw.get("diluted_shares") or [], raw.get("net_income") or [])
    share_vals = [(i, x) for i, x in enumerate(share_series)
                  if x is not None and x > 0]
    share_change = None
    if len(share_vals) >= 2:
        newest, oldest = share_vals[0][1], share_vals[-1][1]
        share_change = (newest / oldest) - 1.0
    # Flat counts pass: not every good company buys back stock, but a company
    # issuing shares faster than 2% a year is charging you for its own growth.
    dilution_ok = (share_change <= 0.02) if share_change is not None else None

    # ── Score each section ────────────────────────────────────────────────────

    sections = []
    total_earned   = 0
    total_possible = 0
    total_metrics_count  = 0
    scored_metrics_count = 0

    raw_values = {
        "current_ratio": cr0, "debt_to_equity": de_ratio,
        "cash_covers_debt": {"liquid": liquid0, "debt": near_term_debt, "basis": cash_cover_basis},
        "retained_earnings_growth": re_vals, "goodwill_ratio": gw_ratio, "revenue_growth": rev_vals,
        "gross_margin": v(gm_series), "operating_margin": v(om_series), "net_margin": v(nm_series),
        "eps_growth": ttm_eps_growth if eps_source != "annual" else eps_vals, "fcf_positive": fcf0,
        "fcf_vs_net_income": {"fcf": annual_fcf, "net_income": ni0},
        "ocf_trend": ocf_vals, "capex_ratio": capex_ratio, "debt_financing": fin_cf0,
        "roe": roe, "roic": roic, "moat": roic_years, "share_dilution": share_change,
        "book_value_growth": raw.get("total_equity"), "roa": ni0 / ta0 * 100 if ni0 is not None and ta0 else None,
    }
    units = dict.fromkeys(("current_ratio", "debt_to_equity", "goodwill_ratio", "gross_margin",
                           "operating_margin", "net_margin", "capex_ratio", "share_dilution"), "ratio")
    units.update(dict.fromkeys(("roe", "roic", "roa", "moat"), "percentage_points"))
    units["eps_growth"] = ("percentage_points" if eps_source != "annual"
                           else (raw["currency"] + "/shares" if raw.get("currency") else None))

    def add_section(name: str, metrics: list[dict]) -> None:
        nonlocal total_earned, total_possible, total_metrics_count, scored_metrics_count
        sec_earned = 0
        sec_possible = 0
        sec_partial = 0
        rows = []
        for m in metrics:
            key, meta = m["key"], m["metadata"]
            meta.setdefault("raw_value", raw_values.get(key))
            meta.setdefault("unit", units.get(key, raw.get("currency")))
            if key == "cash_covers_debt":
                meta["period_end"] = _cover_period
            if m["key"] in bt_skip or kind == "unsupported":
                # Not a measure of this kind of business (business_type.py):
                # shown, explained, never scored or counted.
                rows.append({"key": m["key"], "label": m["label"], "value": "Not used",
                             "points": m["points"], "earned": 0, "avail": 0, "passed": None,
                             "not_used": f"Not used for {industry['label']}: industry-specific rubric.",
                             "edu": EDUCATION.get(m["key"], {}), "working": "",
                             "metadata": m.get("metadata", {})})
                continue
            earned, avail, passed = _score_check(m["condition"], m["points"])
            sec_earned   += earned
            sec_possible += avail
            total_metrics_count += 1
            if passed is not None:
                scored_metrics_count += 1
            if passed == "partial":
                sec_partial += 1
            rows.append({
                "key":     m["key"],
                "label":   m["label"],
                "value":   m.get("display_value", ""),
                "points":  m["points"],
                "earned":  earned,
                "avail":   avail,
                "passed":  passed,       # True/False/None(missing)
                "edu":     EDUCATION.get(m["key"], {}),
                "working": WORKING.get(m["key"], m.get("working", "")),
                "metadata": m.get("metadata", {}),  # TTM provenance data
            })
        total_earned   += sec_earned
        total_possible += sec_possible
        sections.append({
            "name":     name,
            "earned":   sec_earned,
            "possible": sec_possible,
            "partials": sec_partial,
            "rows":     rows,
        })

    # Every figure below comes from the filing, so it is stated in the
    # currency the filer reports in - not necessarily dollars.
    _cur = raw.get("currency_symbol") or "$"

    def _fmt(val, suffix="", scale=1, decimals=2):
        # The sign goes before the currency mark. "$-2.5B" is not how anyone
        # writes money, and it appeared wherever a cash flow was negative.
        if val is None:
            return "N/A"
        v_s = val * scale
        sign = "-" if v_s < 0 else ""
        mag = abs(v_s)
        if mag >= 1e9:
            return f"{sign}{_cur}{mag/1e9:.1f}B{suffix}"
        if mag >= 1e6:
            return f"{sign}{_cur}{mag/1e6:.1f}M{suffix}"
        return f"{sign}{_cur}{mag:,.{decimals}f}{suffix}"

    def _pct_fmt(val):
        if val is None:
            return "N/A"
        return f"{val*100:.1f}%"

    # Helper: build standard metadata dict for a metric
    def _meta(key: str, source: str = "annual", period: str = "Annual",
              gated: bool = False) -> dict:
        div = raw.get("_ttm_validation", {}).get(key, {})
        return {
            "period_label":          period,
            "period_end":            v(ends) if source == "annual" else (
                ttm.get("period_end") if source == "finnhub_financials" else ttm.get("metric_period_end")),
            "period_kind":           "FY" if source == "annual" else (
                "quarter" if period.startswith("Quarterly") else "TTM"),
            "source_endpoint":       source,
            "computed_or_reported": "reported" if source in ("finnhub_metric", "provider_ttm") else "computed",
            "gated":                 gated,
            "divergence_warning":    div.get("divergence_warning", False) if div else False,
            "divergence_pct":        div.get("divergence_pct") if div else None,
        }

    _ttm_period = (
        f"TTM (ends {ttm.get('metric_period_end')})" if ttm.get("metric_period_end")
        else "TTM"
    )

    # ── Section 1: Balance Sheet ──────────────────────────────────────────────

    def _usd(val, unit="M"):
        """Format a raw USD figure the way a filing states it."""
        if val is None:
            return "n/a"
        try:
            val = float(val)
        except (TypeError, ValueError):
            return "n/a"
        sign = "-" if val < 0 else ""
        mag = abs(val)
        if mag >= 1_000_000_000:
            return f"{sign}{_cur}{mag/1_000_000_000:,.2f}B"
        if mag >= 1_000_000:
            return f"{sign}{_cur}{mag/1_000_000:,.0f}M"
        return f"{sign}{_cur}{mag:,.0f}"

    def _pct_series(series, limit=5):
        """Oldest-to-newest percentage trail, e.g. '61.0% -> 59.8% -> 61.3%'."""
        vals = [x for x in (series or [])[:limit] if x is not None]
        if len(vals) < 2:
            return ""
        return " -> ".join(f"{x*100:.1f}%" for x in reversed(vals))

    def _usd_series(series, limit=5):
        vals = [x for x in (series or [])[:limit] if x is not None]
        if len(vals) < 2:
            return ""
        return " -> ".join(_usd(x) for x in reversed(vals))

    def _ratio_or_blank(num, den, fmt="{:.2f}"):
        if num is None or not den:
            return ""
        return fmt.format(num / den)

    ca0 = v(raw.get("current_assets", []))
    cl0 = v(raw.get("current_liabilities", []))
    ta0 = v(raw.get("total_assets", []))
    gw0 = v(raw.get("goodwill", []))
    ia0 = v(raw.get("intangible_assets", []))
    rev0, rev1 = v(raw.get("revenue", []), 0), v(raw.get("revenue", []), 1)
    ocf0 = v(raw.get("operating_cash_flow", []))
    capex0 = v(raw.get("capex", []))

    def _quarterly_note(source, annual_value, shown_value) -> str:
        """Says where a headline came from when it is not the line above it.

        The current-ratio and debt-to-equity headlines are replaced with the
        provider's latest-quarter figure, which is fresher and right to show.
        The working line still shows the annual division, so without this the
        row displayed two different numbers and explained neither.
        """
        if source != "finnhub_metric":
            return ""
        if annual_value is None or shown_value is None:
            return ""
        if abs(shown_value - annual_value) < 0.005:
            return ""
        return (f" at the last fiscal year end; the {shown_value:.2f} shown "
                f"is the provider's latest quarter")

    WORKING = {
        "current_ratio": (
            f"{_usd(ca0)} current assets / {_usd(cl0)} current liabilities = "
            f"{_ratio_or_blank(ca0, cl0)}"
            + _quarterly_note(cr0_source, cr0_annual, cr0)
            if ca0 is not None and cl0 else ""),
        "debt_to_equity": (
            f"{_usd(total_debt)} total debt / {_usd(total_equity)} equity = "
            f"{_ratio_or_blank(total_debt, total_equity)}"
            + _quarterly_note(de_source, de_annual, de_ratio)
            if total_debt is not None and total_equity else ""),
        "cash_covers_debt": (
            f"{_usd(liquid0)} {liquid_label} against {_usd(near_term_debt)} "
            f"of {cash_cover_basis}"
            # Both sides are read at the newest period end carrying both, which
            # is not always the newest year on the card. Say which one.
            + (f", at {_cover_period}" if _cover_period else "")
            if liquid0 is not None else ""),
        "retained_earnings_growth": _usd_series(raw.get("retained_earnings", [])),
        "goodwill_ratio": (
            f"({_usd(gw0)} goodwill + {_usd(ia0)} intangibles) / {_usd(ta0)} total assets = "
            f"{gw_ratio*100:.1f}%" if gw_ratio is not None else ""),
        "revenue_growth": (
            (_usd_series(raw.get("revenue", [])) +
             (f"  ({rev_streak} consecutive year{'' if rev_streak == 1 else 's'} of growth)"
              if rev_streak else "  (most recent year declined)"))
            if len(valid_rev) >= 2 else ""),
        "gross_margin": _pct_series(gm_series),
        "operating_margin": _pct_series(om_series),
        "net_margin": _pct_series(nm_series),
        "eps_growth": (
            (" -> ".join(f"{_cur}{x:,.2f}" for x in reversed([e for e in eps_vals[:5] if e is not None]))
             + (" (earlier years dropped - the reported series crosses a stock split)"
                if eps_split_trimmed else ""))
            if len([e for e in eps_vals[:5] if e is not None]) >= 2 else ""),
        "fcf_positive": (
            f"{_usd(fcf0)} free cash flow on {_usd(rev0)} revenue = {fcf0/rev0*100:.1f}% FCF margin"
            if fcf_source == "annual" and fcf0 is not None and rev0 else
            f"{_usd(fcf0)} trailing free cash flow" if fcf0 is not None else ""),
        "fcf_vs_net_income": (
            f"{_usd(annual_fcf)} FCF / {_usd(ni0)} net income = {annual_fcf/ni0:.2f}x"
            if annual_fcf is not None and ni0 and ni0 > 0
            else (f"{_usd(annual_fcf)} FCF on {_usd(ni0)} net income "
                  f"(coverage ratio not meaningful on a loss)"
                  if annual_fcf is not None and ni0 else "")),
        "ocf_trend": _usd_series(raw.get("operating_cash_flow", [])),
        "capex_ratio": (
            f"{_usd(abs(capex0))} capex / {_usd(rev0)} revenue = {abs(capex0)/rev0*100:.1f}%"
            if capex0 is not None and rev0 else ""),
        # This row tests financing cash flow against operating cash flow. It
        # showed the total-debt series instead - three different numbers on
        # one row: a debt trail as the working, a financing figure as the
        # value, and a pass/fail computed from neither of them together.
        "debt_financing": (
            f"{_usd(fin_cf0)} financing cash flow against "
            f"{_usd(ocf0)} from operations"
            + (f" = {fin_cf0 / abs(ocf0) * 100:+.0f}% of operating cash flow"
               if ocf0 else "")
            if fin_cf0 is not None else ""),
        # ROE/ROIC come from the TTM provider when available, and a TTM figure
        # uses average equity and trailing income - so it will not equal the
        # year-end division shown beside it. Pairing the two was worse than
        # showing nothing: the arithmetic on screen did not produce the result.
        "roe": (
            f"Year-end net income / equity = {roe:.1f}%"
            if raw.get("source") == "SEC" and roe_source == "annual" and roe is not None else
            f"TTM return on equity {raw.get('roe'):.1f}% (provider). Year-end basis: "
            f"{_usd(ni0)} net income / {_usd(total_equity)} equity = {ni0/total_equity*100:.1f}%"
            if raw.get("roe") is not None and ni0 is not None and total_equity
            else (f"TTM return on equity = {raw.get('roe'):.1f}% (provider)"
                  if raw.get("roe") is not None else
                  (f"{_usd(ni0)} net income / {_usd(total_equity)} equity = {ni0/total_equity*100:.1f}%"
                   if ni0 is not None and total_equity else ""))),
        "roic": (f"Year-end return on invested capital = {roic:.1f}%"
                 if raw.get("source") in ("SEC", "Yahoo") and roic_source == "annual" and roic is not None else
                 f"TTM return on invested capital = {raw.get('roic'):.1f}% (provider)"
                 if raw.get("roic") is not None else ""),
        "moat": (
            ("ROIC by year: " + " -> ".join(f"{x:.1f}%" for x in reversed(roic_years))
             + (".  Gross margin held flat across the trail"
                if gm_erosion is not None and abs(gm_erosion) < 0.001 else
                (f".  Gross margin {'fell' if gm_erosion > 0 else 'rose'} "
                 f"{abs(gm_erosion)*100:.1f} points across the trail"
                 if gm_erosion is not None else "")))
            if roic_years else ""),
        "share_dilution": (
            f"{share_vals[-1][1]/1e6:,.1f}M shares -> {share_vals[0][1]/1e6:,.1f}M = "
            f"{share_change*100:+.1f}% over {len(share_vals)} reported years"
            + (" (earlier years dropped - the reported series crosses a stock split)"
               if shares_split_trimmed else "")
            if share_change is not None else
            ("Share counts either side of a stock split are not comparable and "
             "only one year survives the break"
             if shares_split_trimmed else "")),
    }

    add_section("Balance Sheet", [
        {
            "key": "current_ratio",
            "label": "Current Ratio > 1.5",
            "condition": (cr0 >= 1.5 if cr0 is not None else None),
            "points": 2,
            "display_value": f"{cr0:.2f}" if cr0 is not None else "N/A",
            "metadata": _meta("current_ratio_q", cr0_source, cr0_period),
        },
        {
            "key": "debt_to_equity",
            "label": "Debt-to-Equity < 1.0",
            "condition": (de_ratio < 1.0 if de_ratio is not None else None),
            "points": 2,
            "display_value": f"{de_ratio:.2f}" if de_ratio is not None else "N/A",
            "metadata": _meta("de_ratio_q", de_source, de_period),
        },
        {
            "key": "cash_covers_debt",
            "label": "Cash covers 1+ yr of debt obligations",
            "condition": cash_covers_debt,
            "points": 2,
            "display_value": (f"{_fmt(liquid0)} vs {_fmt(near_term_debt)} "
                              + ("due" if _cover_period and cash_cover_basis == "debt due within a year" else cash_cover_basis)
                              + (f" · prior balance {_cover_period}" if _cover_period and _cover_period != v(_balance_ends) else "")
                              if liquid0 is not None and near_term_debt is not None else "N/A"),
            "metadata": _meta("cash_covers_debt"),
        },
        {
            "key": "retained_earnings_growth",
            "label": "Retained earnings growing (3–5 yr)",
            "condition": re_growing,
            "points": 2,
            "display_value": _fmt(v(raw.get("retained_earnings", []))),
            "metadata": _meta("retained_earnings_growth"),
        },
        {
            "key": "goodwill_ratio",
            "label": "Goodwill + Intangibles < 30% of assets",
            "condition": gw_ok,
            "points": 2,
            "display_value": f"{gw_ratio*100:.1f}%" if gw_ratio is not None else "N/A",
            "metadata": _meta("goodwill_ratio"),
        },
    ])

    # ── Section 2: Income Statement ───────────────────────────────────────────
    add_section("Income Statement", [
        {
            "key": "revenue_growth",
            "label": "Revenue growing 3+ consecutive years",
            "condition": rev_growth,
            "points": 2,
            "display_value": _fmt(v(raw.get("revenue", []))),
            "metadata": _meta("revenue_growth"),
        },
        {
            "key": "gross_margin",
            "label": "Gross margin stable or rising",
            "condition": gm_ok,
            "points": 2,
            "display_value": _pct_fmt(gm_series[0]) if gm_series and gm_series[0] is not None else "N/A",
            "metadata": _meta("gross_margin_ttm", gm_source,
                               _ttm_period if gm_source == "finnhub_metric" else "Annual"),
        },
        {
            "key": "operating_margin",
            "label": "Operating margin stable or rising",
            "condition": om_ok,
            "points": 2,
            "display_value": _pct_fmt(om_series[0]) if om_series and om_series[0] is not None else "N/A",
            "metadata": _meta("operating_margin_ttm", om_source,
                               _ttm_period if om_source == "finnhub_metric" else "Annual"),
        },
        {
            "key": "net_margin",
            "label": "Net margin positive and trending up",
            "condition": nm_ok,
            "points": 2,
            "display_value": _pct_fmt(nm_series[0]) if nm_series and nm_series[0] is not None else "N/A",
            "metadata": _meta("net_margin_ttm", nm_source,
                               _ttm_period if nm_source == "finnhub_metric" else "Annual"),
        },
        {
            "key": "eps_growth",
            "label": "EPS growing",
            "condition": eps_growing,
            "points": 2,
            "display_value": (
                f"{ttm.get('eps_growth_ttm_yoy'):+.1f}% YoY (TTM)" if eps_source == "finnhub_metric" and ttm.get("eps_growth_ttm_yoy") is not None
                else (f"{_cur}{eps_vals[0]:.2f}" if eps_vals and eps_vals[0] is not None else "N/A")
            ),
            "metadata": _meta("eps_growth_ttm_yoy", eps_source,
                               _ttm_period if eps_source == "finnhub_metric" else "Annual"),
        },
    ])

    # ── Section 3: Cash Flow ──────────────────────────────────────────────────
    add_section("Cash Flow", [
        {
            "key": "fcf_positive",
            "label": "Free Cash Flow positive",
            "condition": fcf_positive,
            "points": 2,
            "display_value": _fmt(fcf0),
            "metadata": _meta("fcf", fcf_source,
                               _ttm_period if fcf_source != "annual" else "Annual",
                               gated=raw.get("_ttm_partial", {}).get("gated_fields") is not None
                                     and "fcf_ttm_usd" in (raw.get("_ttm_partial", {}).get("gated_fields") or [])),
        },
        {
            "key": "fcf_vs_net_income",
            "label": "FCF ≥ Net Income (earnings quality)",
            "condition": fcf_ge_ni,
            "points": 3,
            "display_value": (f"{_fmt(annual_fcf)} FCF vs {_fmt(ni0)} NI"
                              if annual_fcf is not None and ni0 is not None else "N/A"),
            "metadata": _meta("fcf_vs_net_income"),
        },
        {
            "key": "ocf_trend",
            "label": "Operating Cash Flow trending up (3–5 yr)",
            "condition": ocf_growing,
            "points": 2,
            "display_value": _fmt(ocf0),
            "metadata": _meta("ocf_trend"),
        },
        {
            "key": "capex_ratio",
            "label": "CapEx ≤ 10% of revenue",
            "condition": capex_ok,
            "points": 2,
            "display_value": f"{capex_ratio*100:.1f}%" if capex_ratio is not None else "N/A",
            "metadata": _meta("capex_ratio"),
        },
        {
            "key": "debt_financing",
            "label": "Not reliant on debt issuance for financing",
            "condition": not_debt_reliant,
            "points": 1,
            "display_value": _fmt(fin_cf0) if fin_cf0 is not None else "N/A",
            "metadata": _meta("debt_financing"),
        },
    ])

    # ── Section 4: Quality Metrics ────────────────────────────────────────────
    add_section("Quality Metrics", [
        {
            "key": "roe",
            "label": f"ROE > {roe_bar}%",
            "condition": roe_ok,
            "points": 3,
            "display_value": f"{roe:.1f}%" if roe is not None else "N/A",
            "metadata": _meta("roe_ttm", roe_source,
                               _ttm_period if roe_source != "annual" else "Annual"),
        },
        {
            "key": "roic",
            "label": "ROIC > 10%",
            "condition": roic_ok,
            "points": 3,
            "display_value": f"{roic:.1f}%" if roic is not None else "N/A",
            "metadata": _meta("roi_ttm", roic_source,
                               _ttm_period if roic_source != "annual" else "Annual"),
        },
        {
            "key": "moat",
            "label": "Moat evidence: returns hold up",
            "condition": moat_ok,
            "points": 2,
            "display_value": (f"ROIC {min(roic_years):.0f}–{max(roic_years):.0f}% "
                              f"over {len(roic_years)} yrs"
                              if len(roic_years) >= 3 else "N/A"),
            "metadata": _meta("moat"),
        },
        {
            "key": "share_dilution",
            "label": "Share count not diluting",
            "condition": dilution_ok,
            "points": 2,
            "display_value": (f"{share_change*100:+.1f}%"
                              if share_change is not None else "N/A"),
            "metadata": _meta("share_dilution"),
        },
    ])

    # Banks and insurers: the checks that replace the skipped ones.
    if btype in ("bank", "insurer"):
        eq = [x for x in (raw.get("total_equity") or [])[:5] if x is not None]
        bv_up = None
        if len(eq) >= 3:
            ups = sum(1 for a, b in zip(eq[1:], eq[:-1]) if b > a)   # newest first
            bv_up = True if ups == len(eq) - 1 else (0.5 if ups >= len(eq) - 2 else False)
        fin_rows = [{
            "key": "book_value_growth",
            "label": "Book value growing 3+ years",
            "condition": bv_up,
            "points": 3,
            "display_value": (f"{_fmt(eq[-1])} → {_fmt(eq[0])} equity" if len(eq) >= 2 else "N/A"),
            "metadata": _meta("book_value_growth"),
        }]
        if btype == "bank":
            roa = (ni0 / ta0 * 100) if (ni0 is not None and ta0) else None
            fin_rows.insert(0, {
                "key": "roa",
                "label": "ROA > 1%",
                "condition": (roa >= 1.0 if roa is not None else None),
                "points": 3,
                "display_value": f"{roa:.2f}%" if roa is not None else "N/A",
                "metadata": _meta("roa"),
            })
        add_section("Bank checks" if btype == "bank" else "Insurer checks", fin_rows)

    if industry["required"]:
        add_section("Industry checks · " + industry["label"],
                    [rubric.evaluate(key, raw) for key in industry["required"]])

    # ── Red flags ─────────────────────────────────────────────────────────────
    red_flags = []
    if ni0 is not None and ni0 > 0 and annual_fcf is not None and annual_fcf < 0:
        red_flags.append({
            "key": "income_positive_fcf_negative",
            "label": RED_FLAG_DEFS["income_positive_fcf_negative"],
        })
    # Debt growing faster than revenue
    if len(raw.get("total_debt", [])) >= 2 and len(raw.get("revenue", [])) >= 2:
        debt_chg = _pct_change(v(raw.get("total_debt", []), 0), v(raw.get("total_debt", []), 1))
        rev_chg  = _pct_change(v(raw.get("revenue", []), 0),    v(raw.get("revenue", []), 1))
        if debt_chg is not None and rev_chg is not None and debt_chg > rev_chg and debt_chg > 0.05:
            red_flags.append({
                "key": "debt_growing_faster_than_revenue",
                "label": RED_FLAG_DEFS["debt_growing_faster_than_revenue"],
            })
    # Current ratio below 1
    if cr0 is not None and cr0 < 1.0:
        red_flags.append({
            "key": "current_ratio_below_1",
            "label": RED_FLAG_DEFS["current_ratio_below_1"],
        })
    # Goodwill + intangibles above 30% of assets. Scored in Section 1 and also a
    # downgrade trigger: the rubric treats the write-down risk as structural.
    if gw_ratio is not None and gw_ratio > 0.30:
        red_flags.append({
            "key": "goodwill_over_30pct",
            "label": RED_FLAG_DEFS["goodwill_over_30pct"],
        })
    # Goodwill impairment. This flag was defined and referenced by the narrative
    # builder but never appended anywhere, so it could not fire. A material
    # year-over-year fall in goodwill is the available proxy; divestitures and FX
    # can also cause it, so the threshold is deliberately conservative.
    gw_now, gw_prior = v(raw.get("goodwill", []), 0), v(raw.get("goodwill", []), 1)
    if gw_now is not None and gw_prior is not None and gw_prior > 0 and gw_now < gw_prior * 0.90:
        red_flags.append({
            "key": "goodwill_impairment",
            "label": RED_FLAG_DEFS["goodwill_impairment"],
        })

    # Filed disclosures become red flags alongside the derived ones. These are
    # not inferred from the statements — an 8-K item code is the company saying
    # the thing outright — and a restatement in particular says the numbers
    # every other row is built from cannot be relied on.
    _signal_flags = {
        "4.02": "restated_financials",
        "1.03": "bankruptcy_filing",
        "3.01": "delisting_notice",
        "4.01": "auditor_changed",
    }
    filing_signals = raw.get("_filing_signals") or {}
    _seen_flags = {f["key"] for f in red_flags}
    resolved_events = []
    for signal in (filing_signals.get("signals") or []):
        key = _signal_flags.get(signal.get("item"))
        if key is None and signal.get("form", "").startswith("NT "):
            key = "late_filing"
        if key and signal.get("resolved"):
            # Put right since: history, not a live red flag.
            resolved_events.append(f"{RED_FLAG_DEFS[key]} Filed {signal.get('date', '')}; resolved — "
                                   f"{signal['resolved']['why']}.")
            continue
        if not key or key in _seen_flags:
            continue
        _seen_flags.add(key)
        red_flags.append({
            "key": key,
            "label": f"{RED_FLAG_DEFS[key]} Filed {signal.get('date', '')}.",
        })

    # Flags that are normal for this kind of business (business_type.py).
    if bt_flags_off:
        red_flags = [f for f in red_flags if f.get("key") not in bt_flags_off]

    # ── Verdict ───────────────────────────────────────────────────────────────
    score_pct = (total_earned / total_possible * 40) if total_possible > 0 else 0

    if   score_pct >= 34: verdict = "Great Company"
    elif score_pct >= 26: verdict = "Good"
    elif score_pct >= 18: verdict = "Caution"
    else:                 verdict = "Avoid"

    base_verdict = verdict
    verdict, fired_triggers = apply_downgrade(verdict, red_flags)
    downgraded = verdict != base_verdict
    # The downgrade panel reports what the triggers did, so it has to be told
    # the verdict as the triggers left it - the coverage cap that follows is a
    # separate statement about the data, not a trigger firing.
    _after_triggers = verdict
    # Coverage last, so a thin scorecard caps whatever the downgrade left.
    applicable_points = sum(r["points"] for sec in sections for r in sec["rows"] if not r.get("not_used"))
    verdict, coverage_note = cap_for_coverage(verdict, total_possible, scale=applicable_points)
    if total_possible <= 0:
        verdict = NO_DATA_VERDICT
        coverage_note = ("None of the applicable scorecard points could be evaluated "
                         "from the data available for this company, so no "
                         "verdict is stated. This is a gap in the filings or "
                         "the data feed, not a judgement about the business.")

    reconciliation = evidence.report(raw, sections)
    industry = rubric.summary(industry, sections, reconciliation)
    if not industry["eligible"] and total_possible:
        verdict, _ = cap_for_coverage(verdict, 0, scale=1)
        coverage_note = coverage_note or "Industry evidence incomplete or conflicting. Review required."

    # Show that the triggers ran, not only that one caught something. A card
    # that stays silent when everything is clean leaves the reader unable to
    # tell a company that passed every integrity check from one where the
    # check never happened — and those are very different reasons to see no
    # warning.
    _fired = {f["key"] for f in red_flags}
    downgrade_check = {
        "any_fired": bool(fired_triggers),
        "verdict_before": base_verdict,
        "verdict_after": _after_triggers,
        "checks": [
            {"key": key,
             "label": RED_FLAG_DEFS.get(key, key),
             "fired": key in _fired}
            for key in sorted(DOWNGRADE_TRIGGERS)
        ],
    }

    verdict_class = {
        "Great Company": "verdict-great",
        "Good":          "verdict-good",
        "Caution":       "verdict-caution",
        "Avoid":         "verdict-avoid",
        NO_DATA_VERDICT: "verdict-na",
    }.get(verdict, "verdict-caution")

    # ── Verdict reason — 1-2 sentences explaining the score ──────────────────
    def _build_verdict_reason() -> str:
        # Rank sections by how much they underperformed (worst first)
        sec_scores = [(s["name"], s["earned"], s["possible"]) for s in sections if s["possible"] > 0]
        sec_pct    = sorted(sec_scores, key=lambda x: x[1]/x[2])
        worst_sec  = sec_pct[0][0]  if sec_pct else None
        best_sec   = sec_pct[-1][0] if sec_pct else None

        roe_str  = f"{raw.get('roe'):.0f}%" if raw.get("roe") is not None else None
        roic_str = f"{raw.get('roic'):.0f}%" if raw.get("roic") is not None else None
        flags    = [f["key"] for f in red_flags]

        # Build nicely-named section references
        _sec_names = {
            "Balance Sheet":    "the balance sheet",
            "Income Statement": "the income statement",
            "Cash Flow":        "cash flow",
            "Quality Metrics":  "profitability metrics",
        }
        worst_label = _sec_names.get(worst_sec, worst_sec) if worst_sec else "key metrics"
        best_label  = _sec_names.get(best_sec,  best_sec)  if best_sec  else "some areas"

        # Specific signal phrases
        roe_phrase  = f"ROE of {roe_str}" if roe_str else None
        roic_phrase = f"ROIC of {roic_str}" if roic_str else None

        flag_phrases = {
            "income_positive_fcf_negative":     "earnings aren't backed by real cash",
            "debt_growing_faster_than_revenue":  "debt is growing faster than revenue",
            "current_ratio_below_1":             "current liabilities exceed liquid assets",
            "goodwill_impairment":               "a prior acquisition has lost value",
        }
        flag_text = next((flag_phrases[k] for k in flags if k in flag_phrases), None)

        if verdict == NO_DATA_VERDICT:
            return ("Nothing on the scorecard could be evaluated. Check the "
                    "ticker, or try again once the company's next annual "
                    "report is filed.")

        if verdict == "Great Company":
            parts = []
            if roe_str and raw.get("roe", 0) > 15:
                parts.append(f"{roe_str} ROE")
            if roic_str and raw.get("roic", 0) > 10:
                parts.append(f"{roic_str} ROIC")
            strength = " and ".join(parts) if parts else f"strong {best_label}"
            s1 = f"Scores across all four pillars are elite — {strength} signals a durable, high-quality business."
            s2 = "This is the type of company worth holding through the long run." if not flag_text else f"Watch: {flag_text}."
            return f"{s1} {s2}"

        elif verdict == "Good":
            s1 = f"Solid fundamentals overall — {best_label} is a clear strength."
            if flag_text:
                s2 = f"Red flag to monitor: {flag_text}, which keeps this out of the elite tier."
            else:
                s2 = f"The main drag is {worst_label}, which has room to improve before this reaches elite status."
            return f"{s1} {s2}"

        elif verdict == "Caution":
            if flag_text:
                s1 = f"Material concern: {flag_text}."
            else:
                s1 = f"Weakness in {worst_label} is the primary drag on this score."
            if roe_str and raw.get("roe", 0) > 0:
                s2 = f"Some positives exist (e.g. {roe_str} ROE), but deeper due diligence is needed before committing capital."
            elif best_label and best_label != worst_label:
                s2 = f"There are pockets of strength in {best_label}, but overall the risk/reward needs more study before entry."
            else:
                s2 = "Requires deeper due diligence — don't size up until the picture is clearer."
            return f"{s1} {s2}"

        else:  # Avoid
            if flag_text:
                s1 = f"Multiple red flags including {flag_text} make this a high-risk hold."
            else:
                s1 = f"Significant weakness in {worst_label} puts this well below minimum quality standards."
            if len(flags) >= 2:
                flag2 = next((flag_phrases[k] for k in flags[1:] if k in flag_phrases), None)
                s2 = f"Also: {flag2}." if flag2 else "The scorecard shows structural problems across multiple pillars."
            else:
                s2 = "Until the fundamentals improve materially, capital is better deployed elsewhere."
            return f"{s1} {s2}"

    verdict_reason = _build_verdict_reason()

    # ── Historical table data (for sparkline display) ─────────────────────────
    _ttm_margin_sources = [name for name, source in
                           (("gross", gm_source), ("operating", om_source),
                            ("net", nm_source))
                           if source != "annual"]
    _ttm_period_label = _ttm_period

    def _history_table(raw_data: dict) -> list[dict]:
        """Build a year-by-year summary table (up to 5 years)."""
        n = max(
            len(raw_data.get("revenue", [])),
            len(raw_data.get("net_income", [])),
            len(raw_data.get("free_cash_flow", [])),
        )
        rows = []
        for i in range(min(n, 5)):
            # .get, not subscript: the row count above already tolerates a
            # missing series, and a provider that returns an income statement
            # with no cash flow statement raised KeyError here and took the
            # whole page down with a 500.
            rev  = v(raw_data.get("revenue"), i)
            ni   = v(raw_data.get("net_income"), i)
            fcf  = v(raw_data.get("free_cash_flow"), i)
            ocf  = v(raw_data.get("operating_cash_flow"), i)
            gm   = annual_gm_series[i] if i < len(annual_gm_series) else None
            om   = annual_om_series[i] if i < len(annual_om_series) else None
            nm   = annual_nm_series[i] if i < len(annual_nm_series) else None
            # Scoring can use a separate TTM overlay; historical rows must
            # retain the fiscal-year margins saved before that overlay.
            _margins_are_ttm = False  # annual rows must use annual numerators and denominators
            _rc  = (raw_data.get("roic_series") or [None] * (i + 1))
            rc   = (_rc[i] / 100.0) if i < len(_rc) and _rc[i] is not None else None
            rows.append({
                "year_offset": i, "ratio_unit": "ratio", "period_type": "FY",
                "label": f"Year -{i}" if i > 0 else "Latest",
                "revenue":  _fmt(rev),
                "revenue_num": rev,   # raw values so the UI can chart and compute
                "net_income_num": ni,
                "fcf_num": fcf,
                "sbc_num": v(raw_data.get("stock_comp"), i),
                "period_end": (raw_data.get("fiscal_period_ends") or [None] * (i + 1))[i]
                              if i < len(raw_data.get("fiscal_period_ends") or []) else None,
                # A coverage ratio needs positive earnings underneath it. On a loss year
                # (Intel FY2025: -$4.9B FCF on -$267M net income) the division comes out
                # positive and reads as strong coverage — the opposite of the truth.
                "fcf_over_ni": (fcf / ni) if (fcf is not None and ni and ni > 0) else None,
                "net_income": _fmt(ni),
                "fcf": _fmt(fcf),
                "ocf": _fmt(ocf),
                "cfo_num": ocf,
                "capex_num": v(raw_data.get("capex"), i),
                "eps_num": v(raw_data.get("diluted_eps"), i),
                "gross_margin": _pct_fmt(gm),
                "operating_margin": _pct_fmt(om),
                "net_margin": _pct_fmt(nm),
                # Raw ratios for the charts. The formatted strings above stay
                # for the table; geometry needs numbers.
                "gross_margin_num": gm,
                "operating_margin_num": om,
                "net_margin_num": nm,
                "margins_are_ttm": _margins_are_ttm,
                "margin_period": (_ttm_period_label if _margins_are_ttm
                                  else None),
                "roic_num": rc,
                "equity_num": v(raw_data.get("total_equity"), i),
                "net_interest_income_num": v(raw_data.get("net_interest_income"), i),
                "noninterest_expense_num": v(raw_data.get("noninterest_expense"), i),
                "credit_provision_num": v(raw_data.get("credit_provision"), i),
                "net_charge_offs_num": v(raw_data.get("net_charge_offs"), i),
                "deposits_num": v(raw_data.get("deposits"), i),
                "assets_num": v(raw_data.get("total_assets"), i),
                "diluted_shares_num": v(raw_data.get("diluted_shares"), i),
            })
        return rows

    history = _history_table(raw)
    charts = build_charts(history, currency=_cur)

    # ── Partial score bookkeeping ─────────────────────────────────────────────
    ttm_partial = raw.get("_ttm_partial", {}) or {}
    partial_score = ttm_partial.get("partial_score", False)

    # Backfill scored_metrics / total_metrics into the partial dict
    ttm_partial["scored_metrics"] = scored_metrics_count
    ttm_partial["total_metrics"]  = total_metrics_count

    # Divergence warnings from validation layer
    ttm_validation = raw.get("_ttm_validation", {}) or {}
    divergence_warnings = {
        k: v for k, v in ttm_validation.items()
        if isinstance(v, dict) and v.get("divergence_warning")
    }

    # Figures that contradict each other get a ⚠ on their row and a note.
    try:
        _checks = data_checks(nm_series[0] if nm_series else None, om_series[0] if om_series else None,
                              ttm.get("eps_growth_ttm_yoy") if eps_source == "finnhub_metric" else None,
                              raw.get("currency") or "USD")
    except Exception:
        _checks = []
    _flagged = {c["key"]: c["text"] for c in _checks}
    for _sec in sections:
        for _row in _sec.get("checks", _sec.get("rows", [])) or []:
            if isinstance(_row, dict) and _row.get("key") in _flagged:
                _row["suspect"] = _flagged[_row["key"]]

    return {
        "ticker":           raw.get("ticker", ""),
        "company_name":     raw.get("company_name"),
        "sector":           raw.get("sector"),
        "industry":         raw.get("industry"),
        "business_type":    btype,
        "metric_units": {k: "percentage_points" for k in ("roe", "roic", "insider_pct")},
        "fiscal_period_ends": ends,
        "reconciliation": reconciliation,
        "industry_rubric": industry,
        "issuer_profile": raw.get("issuer_profile"),
        "data_source_note": raw.get("data_source_note"),
        "statement_symbol": raw.get("statement_symbol"),
        "business_note":    (f"Graded as {_bt.LABELS[btype]}: {_bt.WHY[btype]}, so checks that "
                             "don't describe it are not used." if btype != "standard" else (industry["policy"] if kind != "standard" else None)),
        "sections":         sections,
        "total_earned":     total_earned,
        "total_possible":   total_possible,
        "coverage_note":    coverage_note,
        "currency":         raw.get("currency") or "USD",
        "currency_symbol":  _cur,
        "normalized_score": round(score_pct, 1),
        "score_scale":      40,
        "score_percent":    round(total_earned / total_possible * 100, 1) if total_possible else None,
        "verdict":          verdict,
        "base_verdict":     base_verdict,
        "downgraded":       downgraded,
        "downgrade_triggers": fired_triggers,
        "verdict_class":    verdict_class,
        "verdict_reason":   verdict_reason,
        "red_flags":        red_flags,
        "resolved_events":  resolved_events,
        "missing_fields":   raw.get("missing_fields", []),
        "error":            raw.get("error"),
        "history":          history,
        "business_history": raw.get("business_history") or [],
        "annual_statement": raw.get("annual_statement"),
        "business_ttm": raw.get("business_ttm"),
        "quarterly": raw.get("quarterly"),
        "shares_outstanding": raw.get("shares_outstanding"),
        "sales_mix": raw.get("sales_mix") or {},
        "statements":       _build_statements(raw),
        "charts":           charts,
        "filing_signals":   filing_signals,
        "downgrade_check":  downgrade_check,
        "valuation":        raw.get("_valuation") or {"available": False, "rows": []},
        "valuation_history": raw.get("_valuation_history") or {"available": False, "rows": []},
        # Balance sheet and share count for the Thesis model (newest first).
        "capital": {
            "cash": next((x for x in (raw.get("cash_and_st_investments") or raw.get("cash") or [])
                          if isinstance(x, (int, float))), None),
            "debt": _total_borrowings(raw),
            "equity": next((x for x in (raw.get("total_equity") or []) if isinstance(x, (int, float))), None),
            # For price-to-tangible-book (banks, insurers). None = not reported, not zero.
            "goodwill": next((x for x in (raw.get("goodwill") or []) if isinstance(x, (int, float))), None),
            "intangibles": next((x for x in (raw.get("intangible_assets") or []) if isinstance(x, (int, float))), None),
            "diluted_shares": [x if isinstance(x, (int, float)) and x > 0 else None
                               for x in (raw.get("diluted_shares") or [])],
        },
        # A split makes every per-share figure on the page incomparable with
        # anything a reader has seen from an older source. Say so at the top
        # rather than in a parenthetical halfway down.
        "split_notice":     (
            "The reported per-share series crosses a stock split. Earlier "
            "years are dropped where the two sides are not comparable, and "
            "every per-share figure here is on the current basis — a price or "
            "EPS from before the split will not reconcile with this page."
            if (eps_split_trimmed or shares_split_trimmed) else ""),
        "derived_lines":    raw.get("derived_lines", []),
        "roe":              raw.get("roe"),
        "roic":             raw.get("roic"),
        "insider_pct":      raw.get("insider_pct"),
        # ── TTM pipeline fields ───────────────────────────────────────────────
        "partial_score":       partial_score,
        "scored_metrics":      scored_metrics_count,
        "total_metrics":       total_metrics_count,
        "gated_fields":        ttm_partial.get("gated_fields", []),
        "ttm_period_end":      (raw.get("_ttm_metrics") or {}).get("period_end"),
        "ttm_margins": {
            "gross_margin": _pct_fmt(ttm.get("gross_margin_ttm")),
            "operating_margin": _pct_fmt(ttm.get("operating_margin_ttm")),
            "net_margin": _pct_fmt(ttm.get("net_margin_ttm")),
            "available": any(ttm.get(k + "_margin_ttm") is not None for k in ("gross", "operating", "net")),
            "period_end": ttm.get("metric_period_end"),
            "used_in_scorecard": _ttm_margin_sources,
            "source": "Finnhub metrics",
        },
        "ttm_quarters_used":   (raw.get("_ttm_metrics") or {}).get("quarters_used", 0),
        "divergence_warnings": divergence_warnings,
        "listing_notice":      listing_notice(raw.get("_filing_signals"), raw.get("company_name")),
        "data_checks":         _checks,
    }


# ─── Public entry point ───────────────────────────────────────────────────────

# Bump when scoring logic, units, series construction or the shape of the
# result changes. A cached scorecard computed under a different version is
# discarded rather than served.
#
# The 24-hour cache stores the FINISHED scorecard, not the raw inputs. Every
# fix tonight - the debt-to-equity unit, the liquidity definition, the revenue
# streak, the ROE line, split handling - shipped and deployed correctly and then
# appeared not to work, because the page kept serving a scorecard computed by the
# previous code. Hours went into re-diagnosing bugs that were already fixed.
def _total_borrowings(raw: dict):
    """Newest long-term debt plus the part due within a year. The long-term
    lines exclude the current slice (AVGO FY2025: $62.0B + $3.2B due within
    the year), so reading one alone understated debt."""
    td = raw.get("total_debt") or []
    lt = next((x for x in td if isinstance(x, (int, float))), None)
    std = raw.get("short_term_debt") or []
    cur = std[0] if std and isinstance(std[0], (int, float)) else None
    if lt is None:
        return cur
    # The newest-year long-term figure only, and never the same number twice
    # (the long-term lookup falls back to DebtCurrent when nothing else exists).
    if td and td[0] is not None and cur and cur > 0 and cur != lt:
        return lt + cur
    return lt


SCORECARD_VERSION = "2026-12-18.1"   # reconciled operating subtotals and dated liquidity

# The unit buckets in EDGAR are keyed by currency. Everything read only "USD",
# so a filer that reports in its own currency lost every figure with no USD
# equivalent: TSMC tags its 20-F in TWD and supplies a convenience translation
# for some lines and some years only - revenue in USD stopped a full year
# before the TWD series did - and the card came out a year stale with most
# rows N/A under a dollar sign.
CURRENCY_SYMBOLS = {
    "USD": "$",   "EUR": "\u20ac", "GBP": "\u00a3", "JPY": "\u00a5",
    "CNY": "\u00a5", "TWD": "NT$", "KRW": "\u20a9", "HKD": "HK$",
    "CAD": "C$",  "AUD": "A$",  "NZD": "NZ$", "SGD": "S$",
    "INR": "\u20b9", "BRL": "R$",  "MXN": "MX$", "ILS": "\u20aa",
    "ZAR": "R",   "CHF": "CHF ", "SEK": "kr ", "NOK": "kr ",
    "DKK": "kr ", "PLN": "z\u0142 ",
}


def currency_symbol(code: str | None) -> str:
    """A symbol for a reporting currency, falling back to the code itself.

    An unknown code prints as "XYZ 1.2B" rather than a wrong symbol - a
    number under the wrong currency mark is a worse error than an ugly one.
    """
    if not code:
        return "$"
    return CURRENCY_SYMBOLS.get(code.upper(), code.upper() + " ")


# ── Full financial statements for the research page ──────────────────────────
# The scorecard surfaces only a summary table; the raw XBRL arrays already
# hold every line item, so expose them as proper Balance Sheet / Income
# Statement / Cash Flow Statement tables. Each block carries its own period
# labels because the balance sheet and the flow statements can sit on
# different fiscal timelines.

_STATEMENT_DEFS = (
    ("income_statement", "Income Statement", "fiscal_period_ends", [
        ("Revenue", "revenue"),
        ("Gross profit", "gross_profit"),
        ("Operating income", "operating_income"),
        ("Net income", "net_income"),
        ("Diluted EPS", "diluted_eps"),
    ]),
    ("balance_sheet", "Balance Sheet", "balance_period_ends", [
        ("Total assets", "total_assets"),
        ("Total liabilities", "total_liabilities"),
        ("Total equity", "total_equity"),
        ("Current assets", "current_assets"),
        ("Current liabilities", "current_liabilities"),
        ("Cash & equivalents", "cash"),
        ("Total debt", "total_debt"),
        ("Goodwill", "goodwill"),
        ("Intangible assets", "intangible_assets"),
        ("Retained earnings", "retained_earnings"),
    ]),
    ("cash_flow", "Cash Flow Statement", "fiscal_period_ends", [
        ("Operating cash flow", "operating_cash_flow"),
        ("Capital expenditures", "capex"),
        ("Free cash flow", "free_cash_flow"),
        ("Financing cash flow", "financing_cash_flow"),
    ]),
)


def _fmt_statement_value(val, symbol: str, per_share: bool = False) -> str:
    """Format one statement cell: $52.9B, -$4.9B, $1.23, or — when missing."""
    if val is None:
        return "—"
    if per_share:
        sign = "-" if val < 0 else ""
        return f"{sign}{symbol}{abs(val):,.2f}"
    sign = "-" if val < 0 else ""
    mag = abs(val)
    if mag >= 1e9:
        return f"{sign}{symbol}{mag / 1e9:.1f}B"
    if mag >= 1e6:
        return f"{sign}{symbol}{mag / 1e6:.1f}M"
    if mag >= 1e3:
        return f"{sign}{symbol}{mag / 1e3:.1f}K"
    return f"{sign}{symbol}{mag:,.2f}"


def _build_statements(raw: dict) -> list:
    """Build Balance Sheet / Income Statement / Cash Flow tables from raw arrays."""
    symbol = currency_symbol(raw.get("currency") or "USD")
    statements = []
    for key, title, periods_key, rows in _STATEMENT_DEFS:
        periods = raw.get(periods_key) or []
        n = min(5, len(periods))
        if n == 0:
            continue
        table_rows = []
        for label, rkey in rows:
            vals = raw.get(rkey) or []
            window = [vals[i] if i < len(vals) else None for i in range(n)]
            if not any(v is not None for v in window):
                continue
            per_share = (rkey == "diluted_eps")
            table_rows.append({
                "label": label,
                "values": [_fmt_statement_value(v, symbol, per_share) for v in window],
            })
        if not table_rows:
            continue
        statements.append({
            "key": key,
            "title": title,
            "periods": [str(periods[i])[:10] if periods[i] else "" for i in range(n)],
            "rows": table_rows,
        })
    return statements


STALE_OK_HOURS = 24 * 7      # a day-old scorecard beats a 30 s wait; a week-old one does not
_INFLIGHT: dict[str, "_threading.Lock"] = {}
_INFLIGHT_GUARD = _threading.Lock()
_REFRESHING: set[str] = set()
_REFRESH_SLOTS = _threading.BoundedSemaphore(2)


def _ticker_lock(ticker: str):
    with _INFLIGHT_GUARD:
        return _INFLIGHT.setdefault(ticker, _threading.Lock())


def _background_refresh(ticker: str) -> bool:
    """Reload one company's fundamentals off the request path. False if one is already running
    or two others are busy, so a burst of page views never piles up SEC downloads."""
    with _INFLIGHT_GUARD:
        if ticker in _REFRESHING or not _REFRESH_SLOTS.acquire(blocking=False):
            return False
        _REFRESHING.add(ticker)

    def work():
        try:
            with _ticker_lock(ticker):
                _get_fundamentals_cold(ticker, False)
        except Exception:
            logger.warning("background fundamentals refresh failed for %s", ticker, exc_info=True)
        finally:
            with _INFLIGHT_GUARD:
                _REFRESHING.discard(ticker)
            _REFRESH_SLOTS.release()
    _threading.Thread(target=work, daemon=True, name=f"fund-refresh-{ticker}").start()
    return True


def get_fundamentals(ticker: str, force_refresh: bool = False) -> dict:
    """Cache front door.

    Fresh (under 24 h): returned as is. Older but under a week and built by the current scorecard:
    returned at once, marked {"_cache": {"stale": True, ...}}, and refreshed in the background so the
    next view is current. Nothing cached, a refresh asked for, or a scorecard from an older build:
    one load per company at a time (a second tab waits for the first instead of repeating the SEC
    download), then the same answer from the cache."""
    ticker = ticker.upper().strip()
    if not force_refresh:
        try:
            from database import get_fundamentals_cache, get_fundamentals_cache_aged
            fresh = get_fundamentals_cache(ticker)
            if fresh and fresh.get("scorecard_version") == SCORECARD_VERSION:
                return fresh
            aged = None if fresh else get_fundamentals_cache_aged(ticker)
            if aged and aged[0].get("scorecard_version") == SCORECARD_VERSION and aged[1] <= STALE_OK_HOURS:
                refreshing = _background_refresh(ticker) or ticker in _REFRESHING
                return {**aged[0], "_cache": {"stale": True, "age_hours": round(aged[1], 1), "refreshing": refreshing}}
        except Exception as e:
            logger.debug("fundamentals cache read error: %s", e)
    with _ticker_lock(ticker):
        if not force_refresh:
            try:
                from database import get_fundamentals_cache
                again = get_fundamentals_cache(ticker)
                if again and again.get("scorecard_version") == SCORECARD_VERSION:
                    return again          # the load that held the lock just filled it
            except Exception:
                pass
        return _get_fundamentals_cold(ticker, force_refresh)


class _StepTimer:
    """Wall time of each cold-load step, so a slow company page can be traced
    to the step that made it slow (SEC download, filing index, Finnhub, prices)."""
    SLOW_STEP = 3.0
    SLOW_TOTAL = 8.0

    def __init__(self, ticker):
        self.ticker, self.steps, self._t0 = ticker, {}, time.monotonic()

    def step(self, name):
        timer = self

        class _Ctx:
            def __enter__(self_):
                self_.t = time.monotonic()

            def __exit__(self_, *exc):
                timer.steps[name] = round(timer.steps.get(name, 0.0) + time.monotonic() - self_.t, 2)
                return False
        return _Ctx()

    def summary(self):
        total = round(time.monotonic() - self._t0, 2)
        return {"total_s": total, "steps_s": dict(self.steps)}

    def log(self):
        s = self.summary()
        slow = s["total_s"] >= self.SLOW_TOTAL or any(v >= self.SLOW_STEP for v in self.steps.values())
        (logger.info if slow else logger.debug)(
            "fundamentals load %s total=%.1fs steps=%s", self.ticker, s["total_s"],
            ", ".join(f"{k}={v:.1f}s" for k, v in sorted(self.steps.items(), key=lambda kv: -kv[1])))
        return s


def _get_fundamentals_cold(ticker: str, force_refresh: bool = False) -> dict:
    """
    Full load. Returns fully scored fundamentals dict for ticker.

    Pipeline:
      1. fetch_fundamentals_raw()      — historical annual arrays from EDGAR/FMP/yfinance
      2. finnhub_ttm.build_fundamentals_data() — augments raw with TTM scalars from Finnhub
      3. score_fundamentals(raw)       — scores using TTM-injected values
    """
    ticker = ticker.upper().strip()
    _EDGAR_BUSY.skipped = False
    timer = _StepTimer(ticker)

    # ── Cache check ──────────────────────────────────────────────────────────
    if not force_refresh:
        try:
            from database import get_fundamentals_cache
            cached = get_fundamentals_cache(ticker)
            if cached and cached.get("scorecard_version") == SCORECARD_VERSION:
                logger.debug("fundamentals cache hit for %s", ticker)
                return cached
            if cached:
                logger.info(
                    "fundamentals cache discarded for %s: built by %s, current is %s",
                    ticker, cached.get("scorecard_version") or "an older build",
                    SCORECARD_VERSION)
        except Exception as e:
            logger.debug("fundamentals cache read error: %s", e)

    # ── Step 1: fetch historical annual data ──────────────────────────────────
    with timer.step("sec_statements"):
        raw = fetch_fundamentals_raw(ticker)

    # ── Step 1b: what the company had to disclose ────────────────────────────
    # Never fatal: a page whose statements loaded fine should still render if
    # the filing index is unreachable.
    try:
        from filing_signals import fetch_filing_signals
        if isinstance(raw, dict):
            with timer.step("filing_index"):
                raw["_filing_signals"] = fetch_filing_signals(ticker, force_refresh=force_refresh)
            issuer = raw["_filing_signals"].get("issuer_profile") or {}
            if issuer.get("cik") and evidence.cik_id(issuer["cik"]) == evidence.cik_id(raw.get("cik")):
                raw["issuer_profile"] = issuer
    except Exception as exc:
        logger.debug("filing signals unavailable for %s: %s", ticker, exc)

    # ── Step 1c: what it costs ───────────────────────────────────────────────
    # The scorecard says whether a business is worth owning and nothing about
    # price. A reader who stops there buys a great company at any number.
    try:
        from finnhub_ttm import fetch_finnhub_metrics, fetch_finnhub_quote
        from valuation import build_valuation
        with timer.step("finnhub_metrics"):
            _metrics = fetch_finnhub_metrics(ticker, force_refresh=force_refresh) or {}
        if isinstance(raw, dict):
            raw["_valuation"] = build_valuation(
                _metrics.get("_raw_metric") or {}, fetch_finnhub_quote(ticker),
                home_symbol=raw.get("currency_symbol"))
    except Exception as exc:
        logger.debug("valuation unavailable for %s: %s", ticker, exc)

    # ── Step 1d: what it cost in its own past ────────────────────────────────
    # Today's multiple against the multiple at its own recent year ends. Only
    # the years the newest filing states on one split basis, because the price
    # series is split-adjusted and filed per-share figures are not.
    try:
        from market_data import fetch_chart_bars
        from valuation_history import build_history
        # The price series is in dollars and the per-share figures come from
        # the filing. For a filer reporting in another currency the division
        # is meaningless, so the panel is left off rather than shown wrong.
        if (isinstance(raw, dict)
                and (raw.get("currency") or "USD") == "USD"
                and (raw.get("_valuation") or {}).get("available")):
            with timer.step("price_bars"):
                _bars, _ = fetch_chart_bars(ticker, "1d", "5y")
            _val = raw["_valuation"]
            _shares = [x for x in (raw.get("diluted_shares") or []) if x]
            raw["_valuation_history"] = build_history(
                period_ends=raw.get("fiscal_period_ends") or [],
                eps=raw.get("diluted_eps") or [],
                fcf=raw.get("free_cash_flow") or [],
                shares=raw.get("diluted_shares") or [],
                bars=_bars,
                today_price=_val.get("price"),
                today_pe=_val.get("pe"),
                today_pfcf=_val.get("pfcf"),
                comparable_years=max(len(_shares), 3),
                current_shares=_current_shares(locals().get("_metrics")),
            )
    except Exception as exc:
        logger.debug("valuation history unavailable for %s: %s", ticker, exc)

    # ── Step 2: augment with Finnhub TTM data ─────────────────────────────────
    try:
        from finnhub_ttm import build_fundamentals_data
        with timer.step("finnhub_ttm"):
            raw = build_fundamentals_data(ticker, raw=raw, force_refresh=force_refresh)
        logger.debug(
            "fundamentals  TTM augmentation complete  ticker=%s  "
            "gm_ttm=%s  fcf_ttm=%s",
            ticker,
            (raw.get("_ttm_metrics") or {}).get("gross_margin_ttm"),
            (raw.get("_ttm_metrics") or {}).get("fcf_ttm_usd"),
        )
    except Exception as exc:
        logger.warning(
            "fundamentals  TTM augmentation failed for %s  error=%s  "
            "(falling back to annual data)", ticker, exc,
        )
        # Ensure _ttm_metrics is present so score_fundamentals() doesn't error
        raw.setdefault("_ttm_metrics", {})
        raw.setdefault("_ttm_validation", {})
        raw.setdefault("_ttm_partial", {
            "partial_score": False, "scored_metrics": None,
            "total_metrics": None, "gated_fields": [],
        })

    # ── Step 2b: cross-check the annual series against Finnhub ───────────────
    # Keep provider observations separate until the evidence report can
    # compare like periods, issuers, units and accounting bases.
    try:
        from finnhub_annual import cross_check
        from finnhub_ttm import fetch_finnhub_annual
        with timer.step("annual_cross_check"):
            raw = cross_check(raw, fetch_finnhub_annual(ticker))
    except Exception as exc:
        logger.debug("fundamentals annual cross-check unavailable for %s: %s", ticker, exc)

    # ── Step 3: score ─────────────────────────────────────────────────────────
    with timer.step("scoring"):
        result = score_fundamentals(raw)
    metric = (locals().get("_metrics") or {}).get("_raw_metric") or {}
    result["capital"]["current_shares"] = _current_shares(locals().get("_metrics"))
    result["capital"]["beta"] = metric.get("beta")
    result["scorecard_version"] = SCORECARD_VERSION
    result["source_notes"] = raw.get("_source_notes", [])
    result["fiscal_period_ends"] = raw.get("fiscal_period_ends", [])
    result["load_timing"] = timer.log()

    # ── Save to cache ─────────────────────────────────────────────────────────
    # Not when EDGAR was skipped only because the download slot was busy: that
    # scorecard is a stopgap, and caching it would serve it for a day.
    if getattr(_EDGAR_BUSY, "skipped", False):
        _EDGAR_BUSY.skipped = False
        result["source_notes"] = list(result.get("source_notes") or []) + [
            "SEC filings were busy loading for other companies; refresh in a minute for the full scorecard."]
        return result
    try:
        from database import save_fundamentals_cache
        save_fundamentals_cache(ticker, result)
        # Reuse the existing SEC submissions lookup; never fetch or grade AI here.
        from research_monitor import disclosures, publish_recent
        if disclosures(result, days=14):
            from database import get_db
            conn = get_db()
            try:
                publish_recent(conn, ticker, result)
            finally:
                conn.close()
    except Exception as e:
        logger.debug("fundamentals cache write error: %s", e)

    return result
