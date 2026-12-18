"""Annual thesis evidence, keyed by SEC accession rather than the age of a scorecard."""
from collections import defaultdict
from datetime import date
import json
import logging
import math
from pathlib import Path
import re
import time
from xml.etree import ElementTree as ET

log = logging.getLogger(__name__)
# Each group is ordered. Never add a subtotal to its own components.
FLOWS = {
    "revenue": ("RevenuesNetOfInterestExpense", "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet", "Revenue",
                "RevenueFromContractsWithCustomers", "RevenueFromContractWithCustomer",
                "SalesRevenueFromContractsWithCustomers"),
    "gross_profit": ("GrossProfit", "GrossProfitLoss"),
    "operating_income": ("OperatingIncomeLoss", "ProfitLossFromOperatingActivities", "OperatingProfit"),
    "net_income": ("NetIncomeLoss", "ProfitLoss", "NetIncome", "ProfitLossAttributableToOwnersOfParent"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "PurchaseOfPropertyPlantAndEquipment", "AcquisitionOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
    "sbc": ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"),
    "diluted_shares": ("WeightedAverageNumberOfDilutedSharesOutstanding", "AdjustedWeightedAverageShares"),
}
BALANCES = {
    "cash": ("CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"),
    "equity": ("StockholdersEquity", "Equity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    "debt": ("Borrowings", "LongTermDebtAndCapitalLeaseObligation", "LongTermDebt"),
}
DEBT_PARTS = ("LongTermDebtNoncurrent", "LongTermDebtCurrent", "DebtCurrent",
              "ShortTermBorrowings", "CommercialPaper", "CurrentPortionOfLongtermBorrowings",
              "NoncurrentPortionOfNoncurrentBondsIssued", "LongtermBorrowings")
INSTANTS = set(DEBT_PARTS).union(*BALANCES.values())
# Peer-only concepts must not silently change the primary statement aggregates.
PEER_EQUITY = ("EquityAttributableToOwnersOfParent",)
INSTANTS = INSTANTS.union(PEER_EQUITY)
# Reconstruct a missing operating subtotal only when two independent
# calculations agree in the same US-GAAP statement, period and unit.
_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
_EBIT_LINES = (_PRETAX, "OtherNonoperatingIncomeExpense", "CostOfRevenue",
               "ResearchAndDevelopmentExpense", "SellingGeneralAndAdministrativeExpense")
_EBIT_OPTIONAL = ("InterestExpenseNonoperating", "InterestExpense", "GainsLossesOnExtinguishmentOfDebt",
                  "GoodwillAndIntangibleAssetImpairment", "GoodwillImpairmentLoss")
_RECONCILED = "Pretax + interest expense − other nonoperating income − debt extinguishment gain (loss)"
TAGS = INSTANTS.union(*FLOWS.values(), _EBIT_LINES, _EBIT_OPTIONAL)
PEER_TAGS = set(FLOWS["revenue"] + FLOWS["operating_income"] + FLOWS["net_income"] +
                FLOWS["cfo"] + BALANCES["cash"] + BALANCES["equity"] + PEER_EQUITY)


def _valid_period(tag, start, end):
    try:
        finish = date.fromisoformat(end)
        if tag in INSTANTS:
            return not start
        return 300 <= (finish - date.fromisoformat(start)).days <= 400
    except (ValueError, TypeError):
        return False


def _statement(by_end, currency, accession, filed, form):
    years = []
    for end, facts in sorted(by_end.items(), reverse=True):
        # Ambiguous duplicate facts are not evidence for a single figure.
        values = {k: next(iter(v)) for k, v in facts.items() if len(v) == 1}
        row = {key: next((values[k] for k in names if k in values), None)
               for key, names in {**FLOWS, **BALANCES}.items()}
        if row["revenue"] is None:
            continue
        # IFRS filers can break bonds out separately from noncurrent loans.
        ifrs = DEBT_PARTS[-3:]
        if all(k in values for k in ifrs) and "Borrowings" not in values:
            row["debt"] = sum(values[k] for k in ifrs)
        elif "LongTermDebtNoncurrent" in values and "DebtCurrent" in values:
            row["debt"] = values["LongTermDebtNoncurrent"] + values["DebtCurrent"]
        elif "LongTermDebt" in values or all(k in values for k in DEBT_PARTS[:2]):
            long_term = values.get("LongTermDebt", sum(values.get(k, 0) for k in DEBT_PARTS[:2]))
            row["debt"] = long_term + values.get("ShortTermBorrowings", values.get("CommercialPaper", 0))
        years.append(dict(row, period_end=end))
    if years:
        return {"accession": accession, "filed": filed, "form": form, "currency": currency,
                "period_end": years[0]["period_end"], "years": years[:3]}


def _reconcile_operating_income(facts):
    """Never sum overlapping footnote costs. Verify EBIT from both sides."""
    if any(facts.get(t) for t in FLOWS["operating_income"]):
        return None
    revenue_tag = next((t for t in FLOWS["revenue"] if facts.get(t)), None)
    if not revenue_tag or not all(facts.get(t) for t in _EBIT_LINES):
        return None
    lines = {tag: facts[tag] for tag in (revenue_tag, *_EBIT_LINES, *_EBIT_OPTIONAL) if facts.get(tag)}
    if any(len(values) != 1 for values in lines.values()):
        return None
    starts = {start for values in lines.values() for start, _ in values}
    if len(starts) != 1:
        return None
    v = {tag: next(iter(values))[1] for tag, values in lines.items()}
    interest = v.get("InterestExpenseNonoperating", v.get("InterestExpense"))
    if interest is None:
        return None
    profit = (v[_PRETAX] + interest - v["OtherNonoperatingIncomeExpense"]
              - v.get("GainsLossesOnExtinguishmentOfDebt", 0))
    subtotal = (v[revenue_tag] - v["CostOfRevenue"] - v["ResearchAndDevelopmentExpense"]
                - v["SellingGeneralAndAdministrativeExpense"])
    # Some filings embed impairment in the three expense categories. A
    # separate charge is only deducted if the resulting subtotal ties.
    separate = subtotal - profit
    if separate and separate not in (v.get("GoodwillAndIntangibleAssetImpairment"),
                                     v.get("GoodwillImpairmentLoss")):
        return None
    return {"start": starts.pop(), "revenue": v[revenue_tag], "operating_income": profit,
            "separate_impairment": separate, "operating_income_basis": _RECONCILED}


def from_companyfacts(namespaces, currency):
    """Use a single report's comparatives, including retrospective split adjustments."""
    groups = {}
    comparable = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    today = date.today().isoformat()
    for ns in ("us-gaap", "ifrs-full"):
        concepts = namespaces.get(ns) or {}
        for tag in TAGS.intersection(concepts):
            unit = "shares" if tag in FLOWS["diluted_shares"] else currency
            for f in (concepts[tag].get("units") or {}).get(unit, []):
                form, acc, filed = f.get("form") or "", f.get("accn"), f.get("filed")
                if not acc or not filed or filed > today or form.removesuffix("/A") not in ("10-K", "20-F", "40-F"):
                    continue
                end, value = f.get("end"), f.get("val")
                if not _valid_period(tag, f.get("start"), end) or end > filed:
                    continue
                if isinstance(value, (int, float)) and math.isfinite(value):
                    group = groups.setdefault((filed, acc, form), {})
                    group.setdefault(end, defaultdict(set))[tag].add(value)
                    if tag in PEER_TAGS or tag in _EBIT_LINES or tag in _EBIT_OPTIONAL:
                        comparable[(filed, acc, form)][(ns, end)][tag].add((f.get("start"), value))
    statements = [_statement(data, currency, acc, filed, form)
                  for (filed, acc, form), data in groups.items()]
    statement = max(filter(None, statements), key=lambda s: (s["period_end"], s["filed"], s["accession"]), default=None)
    if statement:
        by_period = comparable[(statement["filed"], statement["accession"], statement["form"])]
        # Use the newest disclosure of each year for long-run margins.
        # Peer evidence must still come entirely from the chosen 10-K.
        reconciled, seen = {}, set()
        for (filed, acc, _), periods in sorted(comparable.items(), reverse=True):
            for (ns, end), facts in periods.items():
                if ns != "us-gaap" or end in seen or not any(facts.get(t) for t in FLOWS["revenue"]):
                    continue
                seen.add(end)
                match = _reconcile_operating_income(facts)
                if match:
                    reconciled[end] = dict(match, accession=acc, filed=filed)
        if reconciled:
            statement["reconciled_operations"] = reconciled
        for year in statement["years"]:
            end = year["period_end"]
            match = reconciled.get(end)
            if (match and match["accession"] == statement["accession"] and year["operating_income"] is None
                    and match["revenue"] == year["revenue"]):
                year.update(operating_income=match["operating_income"], operating_income_basis=_RECONCILED)
                by_period[("us-gaap", end)][_RECONCILED] = {(match["start"], match["operating_income"])}
        statement["comparable_metrics"] = _comparable_metrics(statement, by_period, comparable)
        statement["comparable_metrics_version"] = 2
    return statement


def _comparable_metrics(statement, by_period, all_reports):
    """Require exact periods and consistent concepts across all three years.
    Only a missing instant balance may come from an earlier accession, and only
    if that report independently agrees with the latest annual numerator.
    """
    out = {}
    latest = (statement["filed"], statement["accession"], statement["form"])
    policies = (
        ("operating_margin", FLOWS["operating_income"] + (_RECONCILED,), FLOWS["revenue"], False, False),
        ("operating_cash_margin", FLOWS["cfo"], FLOWS["revenue"], False, False),
        ("end_equity_roe", ("NetIncomeLoss",), ("StockholdersEquity",), True, False),
        ("end_equity_roe", ("ProfitLoss",), ("Equity",), True, False),
        ("end_equity_roe", ("ProfitLossAttributableToOwnersOfParent",), PEER_EQUITY, True, False),
        ("cash_burn_to_cash", FLOWS["cfo"], BALANCES["cash"], True, True),
    )
    older = sorted((k for k in all_reports if k[0] < latest[0]), reverse=True)

    def single(facts, tag):
        values = facts.get(tag, ())
        return next(iter(values)) if len(values) == 1 else None

    for metric, numerators, denominators, instant, burn in policies:
        if metric in out:
            continue
        for ns in ("us-gaap", "ifrs-full"):
            if metric == "end_equity_roe" and (ns == "us-gaap") != (numerators == ("NetIncomeLoss",)):
                continue
            for ntag in numerators:
                for dtag in denominators:
                    rows = []
                    for year in statement["years"]:
                        end = year["period_end"]
                        facts = by_period.get((ns, end), {})
                        a, b = single(facts, ntag), single(facts, dtag)
                        balance_source = latest
                        if not a or not 330 <= (date.fromisoformat(end) - date.fromisoformat(a[0])).days <= 400:
                            break
                        # Do not replace an ambiguous disclosed balance with an older one.
                        if instant and b is None and not facts.get(dtag):
                            for k in older:
                                old = all_reports[k].get((ns, end), {})
                                if not old.get(dtag):
                                    continue
                                # Only the most recent prior disclosure of this balance is eligible.
                                if single(old, ntag) == a:
                                    b = single(old, dtag)
                                    balance_source = k
                                break
                        if not b or b[1] <= 0 or (not instant and a[0] != b[0]):
                            break
                        if instant and b[0]:
                            break
                        if burn and a[1] >= 0:
                            break
                        pct = 100 * (-a[1] if burn else a[1]) / b[1]
                        if not math.isfinite(pct):
                            break
                        rows.append({"start": a[0], "end": end, "pct": round(pct, 6),
                                     "namespace": ns, "numerator": a[1], "denominator": b[1],
                                     "numerator_tag": ntag, "denominator_tag": dtag,
                                     "balance_accession": balance_source[1], "balance_filed": balance_source[0],
                                     "balance_form": balance_source[2]})
                    if len(rows) == 3:
                        out[metric] = rows
                        break
                if metric in out:
                    break
            if metric in out:
                break
    return out


_X = "{http://www.xbrl.org/2003/instance}"


def read_instance(body, report, currency):
    """Read undimensioned SEC-extracted XBRL in the issuer's reporting units."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body or b"\0" in body:
        return None
    root = ET.fromstring(body)
    if root.tag != _X + "xbrl":
        return None
    contexts, units, cover = {}, {}, {}
    for ctx in root.findall(_X + "context"):
        if ctx.find(".//" + _X + "segment") is not None or ctx.find(_X + "scenario") is not None:
            continue
        issuer = ctx.findtext(_X + "entity/" + _X + "identifier", "")
        if not issuer.isdigit() or int(issuer) != int(report["cik"]):
            continue
        period = ctx.find(_X + "period")
        if period is not None:
            contexts[ctx.get("id")] = (period.findtext(_X + "startDate"),
                                       period.findtext(_X + "endDate") or period.findtext(_X + "instant"))
    for unit in root.findall(_X + "unit"):
        if len(unit) == 1:
            units[unit.get("id")] = unit.findtext(_X + "measure", "").split(":")[-1]
    data = {}
    for f in root:
        context = contexts.get(f.get("contextRef"))
        if not context or not context[1] or context[1] > report["period_end"]:
            continue
        ns, _, tag = f.tag.partition("}")
        if "xbrl.sec.gov/dei/" in ns and tag in ("DocumentPeriodEndDate", "DocumentType"):
            cover[tag] = (f.text or "").strip()
        if tag not in TAGS or not ("fasb.org/us-gaap/" in ns or "xbrl.ifrs.org/" in ns):
            continue
        expected = "shares" if tag in FLOWS["diluted_shares"] else currency
        if units.get(f.get("unitRef")) != expected or not _valid_period(tag, *context):
            continue
        try:
            value = float(f.text)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            data.setdefault(context[1], defaultdict(set))[tag].add(value)
    if cover.get("DocumentPeriodEndDate") != report["period_end"] or cover.get("DocumentType") != report["form"]:
        return None
    result = _statement(data, currency, report["accession"], report["filed"], report["form"])
    if result and result["period_end"] == report["period_end"]:
        return result


_instances = {}


def _direct(report, currency):
    """Use the same memory gate as CompanyFacts. Cache small outputs only."""
    import fundamentals_engine as fe

    url = report.get("url", "")
    if not re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/\d+/\d{18}/[\w.-]+\.html?", url, re.I):
        return None
    if not re.fullmatch("[A-Z]{3}", currency or ""):
        return None
    key = (url, currency)
    now = time.monotonic()
    if key in _instances and now < _instances[key][0]:
        return _instances[key][1]
    result = None
    try:
        with fe.edgar_facts_slot() as ok:
            if not ok:
                return None
            xml = "_".join(url.rsplit(".", 1)) + ".xml"
            with fe._req_module.get(xml, headers={"User-Agent": fe._EDGAR_HEADERS["User-Agent"]},
                                    stream=True, allow_redirects=False, timeout=10) as resp:
                if resp.status_code == 200:
                    body = bytearray()
                    for chunk in resp.iter_content(65536):
                        if len(body) + len(chunk) > 24 * 1024 * 1024:
                            break
                        body.extend(chunk)
                    else:
                        result = read_instance(body, report, currency)
    except Exception as exc:
        log.info("Annual filing %s unavailable: %s", report["accession"], exc)
    if len(_instances) >= 128:
        _instances.pop(next(iter(_instances), None), None)
    _instances[key] = (now + (900 if result else 120), result)
    return result


def _matches(statement, report):
    return bool(statement and statement.get("accession") and
                all(statement.get(k) == report.get(k) for k in ("accession", "period_end", "form", "filed")))


def for_thesis(ticker, fund):
    """Recheck filings on research views, independent of the 24h scorecard TTL."""
    import filing_signals
    import fundamentals_engine as fe

    fund = dict(fund or {})
    reports = filing_signals.fetch_filing_signals(ticker).get("annual_reports") or []
    latest = reports[0] if reports else None
    statement = fund.get("annual_statement")
    prior = max((r.get("period_end") or "" for r in fund.get("business_history") or []), default="")
    # A dated, extracted copy for a known gap in the SEC aggregate. Never
    # mark it current without independently matching the index accession.
    sources = list(reports)
    if not latest:
        import filing_summary
        summary = filing_summary.cached(ticker).get("summary")
        if summary and summary["report"]["period_end"] >= max(prior, (statement or {}).get("period_end", "")):
            return dict(fund, business_history=summary["years"], currency=summary["currency"],
                        annual_report=summary["report"], annual_warning="Annual figures from a supplemental filing. "
                        "A full annual report could not be verified.")
    if ticker == "TSM":
        saved = json.loads(Path(__file__).with_name("tsm_annual_facts.json").read_text())
        if not latest or latest["cik"].lstrip("0") == saved["report"]["cik"].lstrip("0"):
            sources.append(saved["report"])
            if saved["report"]["period_end"] > (statement or {}).get("period_end", ""):
                statement = saved["statement"]
    if latest and not _matches(statement, latest) and latest["period_end"] >= prior:
        # Reuse the bounded EDGAR extraction cache. This also upgrades old
        # saved scorecards without invalidating the entire portfolio at once.
        try:
            raw = fe.fetch_fundamentals_edgar(ticker) or {}
        except Exception as exc:
            log.info("Annual facts for %s unavailable: %s", ticker, exc)
            raw = {}
        candidate = raw.get("annual_statement")
        if candidate and (candidate["period_end"], candidate["filed"]) >= (
                (statement or {}).get("period_end", ""), (statement or {}).get("filed", "")):
            statement = candidate
        currency = raw.get("currency") or fund.get("currency") or (statement or {}).get("currency")
        if not _matches(statement, latest) and (statement or {}).get("period_end", "") <= latest["period_end"]:
            direct = _direct(latest, currency)
            if direct:
                statement = direct
    if statement and statement["period_end"] >= prior:
        fund.update(business_history=statement["years"], currency=statement["currency"])
        fund["annual_report"] = next((r for r in sources if _matches(statement, r)), statement)
    else:
        statement = None
        fund.pop("annual_report", None)
    if not latest or latest["period_end"] < max(prior, (statement or {}).get("period_end", "")):
        fund["annual_warning"] = "Could not verify the latest annual filing. Check the fiscal year before relying on these figures."
    elif not _matches(statement, latest):
        fund["pending_report"] = latest
        if statement and latest["form"].endswith("/A") and statement["period_end"] == latest["period_end"]:
            fund["annual_warning"] = (f'{latest["form"]} filed {latest["filed"]}. '
                                      "Figures come from the earlier report. Review the amendment for changes.")
        else:
            fund["annual_warning"] = (f'{latest["form"]} filed {latest["filed"]} for {latest["period_end"]} '
                                      "is awaiting verified figures. Earlier figures may have changed.")
    return fund
