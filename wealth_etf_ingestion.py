"""Trusted ETF issuer export ingestion and overlap calculations.

The allowlist is explicitly configured by the operator. No guessed URLs or
symbol-only identity matching. Network access is limited to HTTPS allowlisted hosts.
"""
from __future__ import annotations
import csv
import zipfile
from xml.etree import ElementTree
import io
import json
import re
from datetime import datetime
import os
from urllib.parse import urlparse
import requests
from wealth_etf_lookthrough import validated_snapshot, lookthrough


PUBLIC_EQUITY_FEEDS = {
    "HACK": {"url": "https://amplifyetfs.com/hack/", "hostname": "amplifyetfs.com",
             "identifier": "HACK", "source": "Amplify ETFs · published top 10", "format": "amplify_top10"},
    "SOXX": {"url": "https://www.ishares.com/us/products/239705/ishares-semiconductor-etf/latest-holdings.csv",
             "hostname": "www.ishares.com", "identifier": "iShares Semiconductor ETF",
             "source": "iShares · published equity holdings", "format": "ishares_equities"},
    "IGV": {"url": "https://www.ishares.com/us/products/239771/ishares-expanded-techsoftware-sector-etf/latest-holdings.csv",
            "hostname": "www.ishares.com", "identifier": "iShares Expanded Tech-Software Sector ETF",
            "source": "iShares · published equity holdings", "format": "ishares_equities"},
    "ITA": {"url": "https://www.ishares.com/us/products/239502/ishares-us-aerospace-defense-etf/latest-holdings.csv",
            "hostname": "www.ishares.com", "identifier": "iShares U.S. Aerospace & Defense ETF",
            "source": "iShares · published equity holdings", "format": "ishares_equities"},
    "CIBR": {"url": "https://www.ftportfolios.com/retail/etf/etfholdings.aspx?Ticker=CIBR",
             "hostname": "www.ftportfolios.com", "identifier": "First Trust Nasdaq Cybersecurity ETF (CIBR)",
             "source": "First Trust · published holdings", "format": "firsttrust_html"},
}


# Verified daily State Street exports. Require both the fund name and ticker.
_STATE_STREET = {
    "XLK": "Technology", "XLF": "Financial", "XLI": "Industrial", "XLP": "Consumer Staples",
    "XLY": "Consumer Discretionary", "XLC": "Communication Services", "XLV": "Health Care",
    "XLE": "Energy", "XLB": "Materials", "XLU": "Utilities", "XLRE": "Real Estate",
    "SPY": "S&P 500 ETF Trust", "DIA": "Dow Jones Industrial Average ETF Trust",
    "XBI": "S&P Biotech ETF", "KRE": "S&P Regional Banking ETF",
}
for _ticker in _STATE_STREET:
    PUBLIC_EQUITY_FEEDS[_ticker] = {
        "url": "https://www.ssga.com/library-content/products/fund-data/etfs/us/"
               f"holdings-daily-us-en-{_ticker.lower()}.xlsx",
        "hostname": "www.ssga.com", "identifier": _ticker,
        "source": "State Street · daily equity holdings", "format": "spdr_equities"}


def _spdr_equities(content, identifier):
    # Only read the two data parts. Never extract the archive or evaluate formulas.
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as book:
            def part(path):
                if book.getinfo(path).file_size > 4_000_000:
                    raise ValueError("Holdings sheet too large")
                return ElementTree.fromstring(book.read(path))
            strings = ["".join(x.itertext()) for x in part("xl/sharedStrings.xml")]
            rows = []
            for row in part("xl/worksheets/sheet1.xml").find("{*}sheetData"):
                cells = {}
                for c in row:
                    v = c.findtext("{*}v")
                    if v is not None:
                        cells[re.sub(r"\d+$", "", c.get("r", ""))] = strings[int(v)] if c.get("t") == "s" else v
                if cells:
                    rows.append(cells)
    except (zipfile.BadZipFile, ElementTree.ParseError, IndexError, RuntimeError) as exc:
        raise ValueError("Invalid holdings sheet") from exc
    if len(rows) < 5 or rows[1].get("B") != identifier or _STATE_STREET[identifier] not in rows[0]["B"].replace("®", ""):
        raise ValueError("Issuer security identifier mismatch")
    as_of = datetime.strptime(rows[2]["B"], "As of %d-%b-%Y").date().isoformat()
    if rows[3].get("B") != "Ticker" or rows[3].get("E") != "Weight" or rows[3].get("D") != "SEDOL":
        raise ValueError("Unrecognized holdings columns")
    items = []
    for row in rows[4:]:
        symbol = row.get("B", "").replace("/", ".")
        if not re.fullmatch(r"[A-Z][A-Z.-]{0,9}", symbol) or row.get("D", "-") == "-":
            continue  # cash, derivatives and footnotes
        weight = float(row["E"])
        if weight > 0:
            items.append({"ticker": symbol, "weight_pct": weight,
                          "sector": _STATE_STREET[identifier] if identifier.startswith("XL") else None})
    return {"as_of": as_of, "constituents": items}


def configured_feeds(*, include_public=False):
    try:
        feeds = json.loads(os.environ.get("TRADESTAAR_ETF_ISSUER_FEEDS_JSON") or "{}")
    except (TypeError, ValueError):
        feeds = {}
    if not isinstance(feeds, dict):
        feeds = {}
    defaults = PUBLIC_EQUITY_FEEDS if include_public else {}
    return {**defaults, **{str(k).upper(): v for k, v in feeds.items() if isinstance(v, dict)}}


def _ishares_equities(content, identifier):
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    if not rows or rows[0] != [identifier]:
        raise ValueError("Issuer security identifier mismatch")
    as_of = next((r[1] for r in rows if len(r) >= 2 and r[0] == "Fund Holdings as of"), "")
    header = next(i for i, row in enumerate(rows) if row[:4] == ["Ticker", "Name", "Sector", "Asset Class"])
    fields = rows[header]
    constituents = []
    for values in rows[header + 1:]:
        if not values:
            break
        item = dict(zip(fields, values))
        if item.get("Asset Class") == "Equity" and item.get("Exchange") in {"NASDAQ", "New York Stock Exchange Inc.", "NYSE", "NYSE Arca", "Cboe BZX"}:
            weight = float(item["Weight (%)"])
            if weight > 0:
                constituents.append({"ticker": item["Ticker"], "weight_pct": weight, "sector": item["Sector"]})
    return {"as_of": datetime.strptime(as_of, "%b %d, %Y").date().isoformat(), "constituents": constituents}


def _firsttrust_html(content, identifier):
    """First Trust's dated holdings page. The page must name this exact fund and carry an as-of date."""
    text = content.decode("utf-8", "replace")
    title = re.search(r"<title>\s*(.*?)\s*</title>", text, re.S)
    date = re.search(r"Holdings of the Fund as of (\d{2}/\d{2}/\d{4})", text)
    if not title or title[1].strip() != identifier or not date:
        raise ValueError("Issuer security identifier mismatch")
    header = text.find("fundSilverGridHeader")
    rows = re.findall(r"<tr[^>]*>\s*<td>[^<]*</td>\s*<td>([A-Z][A-Z0-9.-]{0,9})</td>"
                      r"(?:\s*<td[^>]*>[^<]*</td>){4}\s*<td[^>]*>([\d.]+)%</td>", text[header:])
    if not rows:
        raise ValueError("Missing dated issuer holdings")
    return {"as_of": datetime.strptime(date[1], "%m/%d/%Y").date().isoformat(),
            "constituents": [{"ticker": t, "weight_pct": float(w)} for t, w in rows]}


def _amplify_top10(content, identifier):
    text = content.decode("utf-8")
    symbol = re.escape(identifier)
    date = re.search(r'<div\b[^>]*data-fund="' + symbol + r'"\s+data-type="holdings"[^>]*>\s*'
                     r'<span[^>]*>Data as of\s*</span>\s*<span class="data-as-of-date">([^<]+)</span>', text)
    table = re.search(r'<div\b[^>]*data-widget="top-holdings-table"\s+data-fund="' + symbol +
                      r'"[^>]*>.*?<tbody>(.*?)</tbody>', text, re.S)
    if not date or not table:
        raise ValueError("Missing dated issuer holdings")
    rows = re.findall(r'<td class="col-ticker">([A-Z][A-Z0-9.-]{0,9})</td>\s*'
                      r'<td class="col-weight"[^>]*>([\d.]+)%</td>', table[1])
    return {"as_of": datetime.strptime(date[1], "%m/%d/%Y").date().isoformat(),
            "constituents": [{"ticker": t, "weight_pct": float(w)} for t, w in rows]}


def fetch_issuer_snapshots(tickers, *, fetch=None, include_public=False):
    """Read-only provider fetch, no persistence. Supply URL and allowed hostname.

    Required config per fund: url, hostname, source, identifier.
    Provider must return JSON with as_of and constituents. Identity is
    checked against configured identifier in the provider response.
    """
    fetch = fetch or requests.get
    result, errors = {}, {}
    for ticker in tickers:
        cfg = configured_feeds(include_public=include_public).get(ticker)
        if not cfg:
            continue
        url = str(cfg.get("url") or "")
        host = str(cfg.get("hostname") or "").lower()
        identifier = str(cfg.get("identifier") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme != "https" or not host or parsed.hostname != host or not identifier:
            errors[ticker] = "Feed configuration invalid"
            continue
        try:
            response = fetch(url, timeout=8, allow_redirects=False)
            response.raise_for_status()
            if len(response.content) > 2000000:
                raise ValueError("Issuer response too large")
            parser = {"spdr_equities": _spdr_equities, "ishares_equities": _ishares_equities, "amplify_top10": _amplify_top10, "firsttrust_html": _firsttrust_html}.get(cfg.get("format"))
            if parser and include_public and cfg == PUBLIC_EQUITY_FEEDS.get(ticker):
                data = parser(response.content, identifier)
            else:
                data = response.json()
                if not isinstance(data, dict) or str(data.get("identifier") or "") != identifier:
                    raise ValueError("Issuer security identifier mismatch")
            raw = {**data, "source": str(cfg.get("source") or "")}
            snap = validated_snapshot(ticker, raw)
            if not snap:
                raise ValueError("Issuer holdings incomplete, stale or invalid")
            snap["identifier"] = identifier
            result[ticker] = snap
        except (requests.RequestException, ValueError, TypeError, KeyError, StopIteration) as exc:
            errors[ticker] = type(exc).__name__
    return result, errors


def company_overlap(state, snapshots):
    """ETF constituent exposure plus direct positions, with missing data explicit."""
    holdings = state.get("holdings") or {}
    total = float(state.get("total_value") or 0)
    combined = {}
    for ticker, value in holdings.items():
        if ticker not in snapshots:
            combined[ticker] = combined.get(ticker, 0) + value
        else:
            for item in snapshots[ticker]["constituents"]:
                key = item["ticker"]
                combined[key] = combined.get(key, 0) + value * item["weight_pct"] / 100
    result = []
    for ticker, value in combined.items():
        direct = float(holdings.get(ticker) or 0)
        indirect = value - direct
        if direct > 0 and indirect > 0:
            result.append({"ticker": ticker, "direct_value": round(direct, 2),
                           "indirect_value": round(indirect, 2),
                           "combined_weight_pct": round(value * 100 / total, 2) if total else None})
    return sorted(result, key=lambda x: -x["indirect_value"])
