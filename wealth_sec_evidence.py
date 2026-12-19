"""Read-only SEC filing and XBRL evidence for verified issuer research."""
from __future__ import annotations
from datetime import datetime, timezone
import os
import requests
from mcff_policy import number, day
from wealth_financial_contract import valid_unit, REPORT_FORMS

# SEC registrant CIK mappings; validate against live EDGAR responses before showing facts.
# Alphabet share classes intentionally share one registrant; do not infer ETF identities.
SEC_CIK = {
    "SPCX": "0001181412",
    "KLAC": "0000319201",
    "NVDA": "0001045810",
    "GOOG": "0001652044",
    "GOOGL": "0001652044",
    "V": "0001403161",
}
SEC_BASE = "https://data.sec.gov"
FORMS = REPORT_FORMS | {"8-K"}
FACT_TAGS = {
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "net_income": ("NetIncomeLoss",),
    "assets": ("Assets",),
    "liabilities": ("Liabilities",),
    "operating_cash_flow": ("NetCashProvidedByUsedInOperatingActivities",),
    "capital_expenditures": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "gross_profit": ("GrossProfit",),
    "operating_income": ("OperatingIncomeLoss",),
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "long_term_debt": ("LongTermDebtNoncurrent",),
    "long_term_debt_current": ("LongTermDebtCurrent",),
    "short_term_borrowings": ("ShortTermBorrowings",),
    "interest_expense": ("InterestExpenseNonOperating", "InterestExpense", "InterestExpenseDebt",
                         "InterestAndDebtExpense", "InterestExpenseLongTermDebt",),
    "income_tax_expense": ("IncomeTaxExpenseBenefit",),
    "pretax_income": ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",),
    "stockholders_equity": ("StockholdersEquity",),
    "diluted_eps": ("EarningsPerShareDiluted",),
    "inventory": ("InventoryNet",),
    "research_expense": ("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost"),
    "insurance_premiums": ("PremiumsEarnedNet", "PremiumsEarnedNetPropertyAndCasualty"),
    "insurance_claims": ("PolicyholderBenefitsAndClaimsIncurredNet", "LossesAndLossAdjustmentExpense"),
    "stock_comp": ("ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"),
    "noninterest_expense": ("NoninterestExpense",),
    "credit_provision": ("ProvisionForLoanLeaseAndOtherLosses", "ProvisionForLoanAndLeaseLosses", "ProvisionForCreditLossesNet"),
    "current_assets": ("AssetsCurrent",), "current_liabilities": ("LiabilitiesCurrent",),
    "goodwill": ("Goodwill",), "intangible_assets": ("IntangibleAssetsNetExcludingGoodwill",),
    "retained_earnings": ("RetainedEarningsAccumulatedDeficit",),
    "cash_and_st_investments": ("CashCashEquivalentsAndShortTermInvestments",),
    "short_term_debt": ("DebtCurrent",),
    "financing_cash_flow": ("NetCashProvidedByUsedInFinancingActivities",),
}


def _headers():
    return {"User-Agent": os.environ.get("SEC_EDGAR_USER_AGENT", "TradestaarElite research contact@haultra.ai"),
            "Accept": "application/json"}


def normalize_filings(payload, limit=20):
    recent = (payload or {}).get("filings", {}).get("recent", {})
    forms = recent.get("form") or []
    results = []
    for i, form in enumerate(forms):
        if form not in FORMS:
            continue
        try:
            accession = recent["accessionNumber"][i]
            filed = recent["filingDate"][i]
            document = recent["primaryDocument"][i]
            if not accession or not filed or not document or "/" in document or ".." in document:
                continue
            results.append({"form": form, "filed": filed, "accession": accession,
                            "url": f"https://www.sec.gov/Archives/edgar/data/{int(payload['cik'])}/{accession.replace('-', '')}/{document}"})
        except (KeyError, IndexError, ValueError, TypeError):
            continue
        if len(results) >= limit:
            break
    return results


IFRS_TAGS = {
    "revenue": ("Revenue", "RevenueFromContractsWithCustomers"),
    "net_income": ("ProfitLoss",),
    "assets": ("Assets",), "liabilities": ("Liabilities",),
    "operating_cash_flow": ("CashFlowsFromUsedInOperatingActivities",),
    "capital_expenditures": ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                             "PurchaseOfPropertyPlantAndEquipment"),
    "gross_profit": ("GrossProfit",), "operating_income": ("ProfitLossFromOperatingActivities",),
    "cash": ("CashAndCashEquivalents",), "stockholders_equity": ("Equity",),
    "diluted_eps": ("DilutedEarningsLossPerShare",),
    "inventory": ("Inventories",), "interest_expense": ("InterestExpenseBorrowings",),
    "stock_comp": ("ShareBasedPaymentExpense",),
    "current_assets": ("CurrentAssets",), "current_liabilities": ("CurrentLiabilities",),
    "goodwill": ("Goodwill",), "intangible_assets": ("IntangibleAssetsOtherThanGoodwill",),
    "retained_earnings": ("RetainedEarnings",), "financing_cash_flow": ("CashFlowsFromUsedInFinancingActivities",),
}


def issuer_cik(symbol):
    """Reuse the existing SEC directory without another network request."""
    from fundamentals_engine import _edgar_tickers_cache
    candidates = {str(row.get("cik_str")) for row in _edgar_tickers_cache.values()
                  if row.get("ticker") == symbol and symbol}
    if not candidates:
        return SEC_CIK.get(symbol)
    if len(candidates) == 1:
        cik = candidates.pop()
        if cik.isdigit() and len(cik) <= 10 and int(cik):
            return cik.zfill(10) if SEC_CIK.get(symbol, cik.zfill(10)) == cik.zfill(10) else None
    return None


def normalize_facts(payload, *, currency=None, today=None, annual_ends=None):
    namespaces = (payload or {}).get("facts") or {}
    result = {}
    cutoff = today or datetime.now(timezone.utc).date()
    for ns, tags_by_metric, basis in (("us-gaap", FACT_TAGS, "US-GAAP"), ("ifrs-full", IFRS_TAGS, "IFRS")):
        facts = namespaces.get(ns) or {}
        for metric, tags in tags_by_metric.items():
            for priority, tag in enumerate(tags):
                for unit, entries in (facts.get(tag, {}).get("units") or {}).items():
                    if not valid_unit(metric, unit) or (currency and unit.split("/")[0] != currency):
                        continue
                    for row in entries:
                        if annual_ends is not None and row.get("end") not in annual_ends:
                            continue
                        filed, end = day(row.get("filed")), day(row.get("end"))
                        if (row.get("form") not in REPORT_FORMS or not filed or not end
                                or not end <= filed <= cutoff or not row.get("accn")
                                or not isinstance(row.get("val"), (float, int)) or number(row["val"]) is None):
                            continue
                        result.setdefault(metric, []).append({
                            "value": row["val"], "period_end": row["end"], "start": row.get("start"),
                            "filed": row["filed"], "form": row["form"], "accounting_basis": basis,
                            "accession": row["accn"], "tag": tag, "tag_priority": priority, "unit": unit})
    for key, rows in list(result.items()):
        units = {r["unit"] for r in rows}
        if len(units) > 1:
            # A convenience translation does not establish reporting currency.
            del result[key]
            continue
        rows.sort(key=lambda x: (x["period_end"], x["filed"], x["accession"]), reverse=True)
        if annual_ends is None:
            result[key] = rows[:60]
    return result


def fetch_sec_evidence(ticker, *, get=None):
    cik = issuer_cik(str(ticker or "").upper())
    if not cik:
        return {"status": "unsupported", "filings": [], "facts": {}, "warnings": ["No verified CIK mapping"]}
    get = get or requests.get
    output = {"ticker": ticker, "cik": cik, "status": "unavailable", "filings": [], "facts": {}, "warnings": []}
    for kind, url in (("filings", f"{SEC_BASE}/submissions/CIK{cik}.json"),
                      ("facts", f"{SEC_BASE}/api/xbrl/companyfacts/CIK{cik}.json")):
        try:
            response = get(url, headers=_headers(), timeout=8)
            response.raise_for_status()
            if len(response.content) > 8_000_000:
                raise ValueError("SEC payload exceeds limit")
            data = response.json()
            if int(data.get("cik", -1)) != int(cik):
                raise ValueError("SEC CIK mismatch")
            output[kind] = normalize_filings(data) if kind == "filings" else normalize_facts(data)
            if kind == "filings":
                output["issuer_profile"] = {"cik": cik, "sic": data.get("sic"),
                                            "sic_description": data.get("sicDescription")}
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            output["warnings"].append(f"{kind}: {type(exc).__name__}")
    output["status"] = "available" if output["filings"] and output["facts"] else "partial" if output["filings"] or output["facts"] else "unavailable"
    return output
