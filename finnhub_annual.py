"""Annual financial statements from Finnhub, used to cross-check EDGAR.

EDGAR is the source of record - it is the filing itself. But the historical
series assembled from XBRL facts have repeatedly come out wrong in ways that are
invisible on the page: quarterly facts selected instead of annual ones, concepts
covering different year sets and then paired by index. This module fetches the
same statements from Finnhub's financials-reported endpoint with freq=annual,
which supplies the period dates directly rather than making us infer them from
XBRL durations.

The two are reconciled rather than one replacing the other. Where they agree,
nothing changes. A missing filing remains missing on the live path. The legacy
array helper retains its original gap-filling API. Where they disagree materially, the discrepancy is reported so it
reaches the page instead of being silently resolved in favour of whichever
source happened to be consulted first.
"""
from __future__ import annotations

import logging
from datetime import date
import financial_evidence as evidence
from wealth_sec_periods import ANNUAL, kind

logger = logging.getLogger(__name__)

# Disagreements below this are rounding, restatement noise, or presentation
# differences. Above it, something is wrong and a human should see it.
DISCREPANCY_TOLERANCE = evidence.TOLERANCE

# XBRL concept names as they appear in Finnhub's `report.ic` block, in priority
# order. These mirror the concept lists the EDGAR path already searches.
CONCEPTS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "Revenues", "SalesRevenueNet", "SalesRevenueGoodsNet", "Revenue", "RevenueFromContractsWithCustomers",
    ],
    "gross_profit":     ["GrossProfit", "GrossProfitLoss"],
    "operating_income": ["OperatingIncomeLoss", "OperatingProfit", "ProfitLossFromOperatingActivities"],
    "net_income":       ["NetIncomeLoss", "NetIncome",
                         "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss",
                         "ProfitLossAttributableToOwnersOfParent"],
    "diluted_eps":      ["EarningsPerShareDiluted", "DilutedEarningsLossPerShare"],
}


def _tag(row):
    return str(row.get("concept") or "").split(":")[-1].removeprefix("us-gaap_").removeprefix("ifrs-full_")


def _reports(reports):
    ranked = {}
    for r in reports or []:
        if not isinstance(r, dict) or str(r.get("form")).split("/")[0] not in ANNUAL:
            continue
        end, start = str(r.get("endDate") or "")[:10], str(r.get("startDate") or "")[:10]
        filed = str(r.get("filedDate") or r.get("filed") or "")[:10]
        if not evidence.day(end) or (filed and (not evidence.day(filed) or not end <= filed <= date.today().isoformat())):
            continue
        if start and kind("revenue", {"start": start, "period_end": end}) != "FY":
            continue
        rank = (filed, str(r.get("accessNumber") or ""))
        if end not in ranked or rank > ranked[end][0]:
            ranked[end] = (rank, r)
    return {end: r for end, (_, r) in ranked.items()}


def _observations(raw, reports):
    retrieved = evidence.now()
    for end, r in _reports(reports).items():
        if end not in raw["fiscal_period_ends"]:
            continue
        context = {"ticker": r.get("symbol") or raw.get("ticker"), "cik": r.get("cik"),
                   "retrieved_at": retrieved}
        income = (r.get("report") or {}).get("ic") or []
        items = {_tag(row): row for row in income if isinstance(row, dict)}
        for field, tags in CONCEPTS.items():
            match = next((items[tag] for tag in tags if tag in items), None)
            if not match or evidence.number(match.get("value")) is None:
                continue
            concept = match["concept"]
            basis = ("US-GAAP" if concept.startswith(("us-gaap_", "us-gaap:")) else
                     "IFRS" if concept.startswith(("ifrs-full_", "ifrs-full:")) else r.get("accountingBasis"))
            yield evidence.fact(context, field, {
                "value": match["value"], "tag": _tag(match), "unit": match.get("unit"),
                "form": r.get("form"), "accession": r.get("accessNumber"), "accounting_basis": basis,
                "start": str(r.get("startDate") or "")[:10] or None, "period_end": end,
                "filed": str(r.get("filedDate") or r.get("filed") or "")[:10] or None,
                "adjustment": match.get("adjustment", "reported"),
                "share_basis": match.get("shareBasis"), "split_basis": match.get("splitBasis"),
            }, "Finnhub")


def _concept_value(rows, names) -> float | None:
    """First matching concept value from a Finnhub statement block."""
    by_concept: dict[str, float] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        concept, value = _tag(row), evidence.number(row.get("value"))
        if concept and isinstance(value, (int, float)) and concept not in by_concept:
            by_concept[str(concept)] = float(value)
    for name in names:
        if name in by_concept:
            return by_concept[name]
    return None


def parse_annual_reports(reports) -> dict[str, dict]:
    """Map Finnhub annual reports to {period_end: {field: value}}.

    Only 10-K style annual reports are kept. Keyed on endDate so the result
    lines up with the fiscal year ends the EDGAR path now produces.
    """
    out: dict[str, dict] = {}
    for end, report in _reports(reports).items():
        income = (report.get("report") or {}).get("ic") or []
        values = {field: _concept_value(income, names) for field, names in CONCEPTS.items()}
        if any(v is not None for v in values.values()):
            out[end] = values
    return out


def reconcile(field: str, timeline: list, edgar: list, finnhub: dict) -> tuple[list, list]:
    """Merge one EDGAR series with Finnhub's, aligned on ``timeline``.

    Returns (values, notes). EDGAR wins where both agree or where only EDGAR
    has a value. Finnhub fills gaps. Material disagreements keep the EDGAR
    figure - the filing is the record - and are reported so the page can show
    that the two sources do not match.
    """
    values, notes = list(edgar or []), []
    while len(values) < len(timeline):
        values.append(None)
    for index, end in enumerate(timeline):
        theirs = (finnhub.get(end) or {}).get(field)
        ours = values[index] if index < len(values) else None
        if theirs is None:
            continue
        if ours is None:
            values[index] = theirs
            notes.append({"field": field, "period": end, "kind": "filled",
                          "edgar": None, "finnhub": theirs})
            continue
        if ours == theirs:
            continue
        drift = abs(ours - theirs) / max(abs(ours), abs(theirs))
        if drift > DISCREPANCY_TOLERANCE:
            notes.append({"field": field, "period": end, "kind": "disagreement",
                          "edgar": ours, "finnhub": theirs, "drift": drift})
    return values, notes


def cross_check(raw: dict, reports) -> dict:
    """Reconcile every income-statement series on a raw fundamentals dict.

    Mutates and returns ``raw``, adding ``_source_notes``. Never raises: a
    cross-check failing must not take down a scorecard that was otherwise fine.
    """
    try:
        finnhub = parse_annual_reports(reports)
        if not finnhub:
            return raw
        timeline = list(raw.get("fiscal_period_ends") or [])
        if not timeline:
            return raw
        if raw.get("source") in ("SEC", "FMP", "Yahoo"):
            # The live path never splices vendor data into filing arrays. Compare
            # dates, issuer, currency and accounting treatment before using it.
            observations = list(_observations(raw, reports))
            raw["_observations"] = raw.get("_observations", []) + observations
            return raw
        notes: list[dict] = []
        for field in CONCEPTS:
            merged, field_notes = reconcile(field, timeline, raw.get(field), finnhub)
            raw[field] = merged
            notes.extend(field_notes)
        raw["_source_notes"] = notes
        if notes:
            logger.info("fundamentals cross-check  ticker=%s  filled=%d  disagreements=%d",
                        raw.get("ticker"),
                        sum(1 for n in notes if n["kind"] == "filled"),
                        sum(1 for n in notes if n["kind"] == "disagreement"))
    except Exception as exc:
        logger.warning("fundamentals cross-check failed for %s: %s", raw.get("ticker"), exc)
    return raw
