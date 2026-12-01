"""Shared sector and industry classification for the Industry Map and globe."""
from __future__ import annotations

import logging
import os
import re
import threading
from time import monotonic

logger = logging.getLogger(__name__)

SECTOR_NAMES = {
    "XLK": "Technology",
    "XLF": "Financials",
    "XLI": "Industrials",
    "XLP": "Consumer Staples",
    "XLY": "Consumer Discretionary",
    "XLC": "Communication Services",
    "XLV": "Healthcare",
    "XLE": "Energy",
    "XLB": "Materials",
    "XLU": "Utilities",
    "XLRE": "Real Estate",
    "INDEX": "Funds & Indexes",
    "FUT": "Futures & Macro",
}
SECTOR_ALIASES = {name.casefold(): code for code, name in SECTOR_NAMES.items()}
SECTOR_ALIASES.update({
    "information technology": "XLK",
    "communication": "XLC",
    "consumer cyclical": "XLY",
    "consumer defensive": "XLP",
    "financial": "XLF",
    "financial services": "XLF",
    "health care": "XLV",
    "basic materials": "XLB",
})
MISSING = {"", "-", "—", "n/a", "none", "unknown", "unclassified",
           "unclassified sector", "unclassified industry"}

EXTRA: dict[str, str] = {
    # AI infrastructure, cloud, software
    "APLD": "XLK", "NBIS": "XLK", "IREN": "XLK", "CRWV": "XLK", "SMCI": "XLK", "DELL": "XLK",
    "ANET": "XLK", "CIEN": "XLK", "HPE": "XLK", "IBM": "XLK", "SHOP": "XLK", "APP": "XLK",
    "U": "XLK", "DUOL": "XLK", "MDB": "XLK", "TEAM": "XLK", "WDAY": "XLK", "INTU": "XLK",
    "UBER": "XLI", "MSTR": "XLK", "IONQ": "XLK", "RGTI": "XLK", "QBTS": "XLK", "QUBT": "XLK",
    "ONDS": "XLK", "S": "XLK", "FTNT": "XLK", "CYBR": "XLK", "TOST": "XLK", "HUBS": "XLK",
    "MARA": "XLF", "RIOT": "XLF", "CLSK": "XLF",
    "GLXY": "XLF",
    # Semiconductors & photonics
    "TSM": "SMH", "ARM": "SMH", "CRDO": "SMH", "ALAB": "SMH", "COHR": "SMH", "LITE": "SMH",
    "AAOI": "SMH", "POET": "SMH", "NVTS": "SMH", "WOLF": "SMH", "ON": "SMH", "MPWR": "SMH",
    "NXPI": "SMH", "ADI": "SMH", "MCHP": "SMH", "SNPS": "SMH", "CDNS": "SMH", "AMKR": "SMH",
    "SITM": "SMH", "SOXL": "SMH", "SMH": "SMH", "SOXX": "SMH", "TER": "SMH", "ENTG": "SMH",
    "WDC": "SMH", "STX": "SMH", "SNDK": "SMH", "AEHR": "SMH", "RMBS": "SMH", "MTSI": "SMH",
    # Financials & fintech
    "SOFI": "XLF", "NU": "XLF", "AFRM": "XLF", "UPST": "XLF", "C": "XLF", "SCHW": "XLF",
    "BLK": "XLF", "AXP": "XLF", "BRK.B": "XLF", "IBKR": "XLF", "CME": "XLF", "ICE": "XLF",
    "KKR": "XLF", "BX": "XLF", "APO": "XLF", "CRCL": "XLF",
    # Industrials, aerospace & defense, space
    "RKLB": "XLI", "ASTS": "XLC", "LUNR": "XLI", "ACHR": "XLI", "JOBY": "XLI", "RDW": "XLI",
    "VRT": "XLI", "ETN": "XLI", "GE": "XLI", "GEV": "XLI", "CAT": "XLI", "DE": "XLI",
    "BA": "XLI", "LMT": "XLI", "NOC": "XLI", "RTX": "XLI", "GD": "XLI", "HON": "XLI",
    "PWR": "XLI", "AXON": "XLI", "KTOS": "XLI", "AVAV": "XLI", "UPS": "XLI", "FDX": "XLI",
    # Energy, nuclear & power
    "CCJ": "XLE", "UEC": "XLE", "LEU": "XLE", "OXY": "XLE", "EOG": "XLE", "FSLR": "XLK",
    "ENPH": "XLK", "BE": "XLI", "OKLO": "XLU", "SMR": "XLU", "NNE": "XLU", "CEG": "XLU",
    "VST": "XLU", "TLN": "XLU", "NEE": "XLU", "NRG": "XLU", "DUK": "XLU", "SO": "XLU",
    # Healthcare
    "HIMS": "XLV", "TEM": "XLV", "RXRX": "XLV", "ISRG": "XLV", "ILMN": "XLV", "VRTX": "XLV",
    "REGN": "XLV", "AMGN": "XLV", "GILD": "XLV", "NVO": "XLV", "TMO": "XLV", "DHR": "XLV",
    "ABT": "XLV", "MDT": "XLV", "CRSP": "XLV", "OSCR": "XLV",
    # Consumer
    "BABA": "XLY", "PDD": "XLY", "MELI": "XLY", "CMG": "XLY", "LULU": "XLY", "ABNB": "XLY",
    "BKNG": "XLY", "DASH": "XLY", "RIVN": "XLY", "LCID": "XLY", "NIO": "XLY", "GME": "XLY",
    "CVNA": "XLY", "CELH": "XLP", "PG": "XLP", "KO": "XLP", "PEP": "XLP",
    # Communication & media
    "ROKU": "XLC", "SPOT": "XLC", "TTD": "XLC", "RBLX": "XLC", "SNAP": "XLC", "TMUS": "XLC",
    "VZ": "XLC", "CMCSA": "XLC", "WBD": "XLC", "EA": "XLC", "TTWO": "XLC",
    # Materials
    "MP": "XLB", "FCX": "XLB", "NEM": "XLB", "ALB": "XLB", "LIN": "XLB", "USAR": "XLB",
    # Real estate / data-centre REITs
    "EQIX": "XLRE", "DLR": "XLRE", "AMT": "XLRE", "PLD": "XLRE", "O": "XLRE",
}

# Local reference for commonly tracked companies and known provider conflicts.
# An industry belongs to exactly one sector in the app's taxonomy.
REFERENCE_GROUPS = (
    ("XLK", "Semiconductors", "NVDA AMD ADI AEIS ALAB AMAT AMKR ARM ASML AVGO CBRS COHR CRDO ENTG INTC KLAC LRCX LSCC MCHP MPWR MRVL MU NXPI ON QCOM SKHY TER TSEM TSM TXN"),
    ("XLK", "Electronic Design Automation", "CDNS SNPS"),
    ("XLK", "Hardware", "AAPL DELL HPE HPQ SMCI WDC STX SNDK FN"),
    ("XLK", "Networking Equipment", "ANET CIEN CSCO NOK"),
    ("XLK", "Cybersecurity", "CRWD FTNT PANW ZS CYBR S OKTA"),
    ("XLK", "Software", "ADSK APP CRM DDOG FICO INTU MSFT NOW ORCL PLTR SHOP SNOW TEAM WDAY"),
    ("XLK", "Cloud Infrastructure", "AKAM APLD CRWV IREN NBIS"),
    ("XLF", "Banks", "BAC C COF GS JPM MS NU PNC SCHW WFC"),
    ("XLF", "Asset Management", "APO BLK BX KKR"),
    ("XLF", "Insurance", "AIG ALL BRK.B BRK-B PGR TRV"),
    ("XLF", "Payments & Financial Services", "AXP HOOD MA PYPL SOFI TOST V"),
    ("XLF", "Financial Data & Exchanges", "CBOE CME COIN ICE SPGI"),
    ("XLI", "Aerospace & Defense", "ACHR AVAV BA GD GE HONA JOBY KTOS LMT LUNR NOC RDW RKLB RTX SPCX"),
    ("XLI", "Machinery", "CAT DE EMR"),
    ("XLI", "Engineering & Construction", "EME FIX FLR J PWR STRL"),
    ("XLI", "Electrical Equipment", "BE ETN GEV VRT"),
    ("XLI", "Industrial Conglomerates", "HON MMM"),
    ("XLI", "Transportation", "FDX JBHT UNP UPS UBER"),
    ("XLI", "Human Resources & Employment Services", "PAYX ADP"),
    ("XLP", "Staples Retail", "COST KR WMT"),
    ("XLP", "Beverages & Food", "CELH KO KDP MDLZ MNST PEP SJM"),
    ("XLP", "Household & Personal Products", "CL CLX KMB PG"),
    ("XLY", "Automobiles", "F GM LCID NIO RIVN TM TSLA"),
    ("XLY", "Discretionary Retail", "AMZN BABA HD LOW M MELI NKE PDD TGT"),
    ("XLY", "Travel & Leisure", "ABNB BKNG CCL MAR RCL"),
    ("XLC", "Interactive Media", "GOOG GOOGL META PINS RDDT SNAP"),
    ("XLC", "Entertainment", "DIS EA NFLX RBLX ROKU SPOT TTWO WBD"),
    ("XLC", "Telecommunications", "ASTS CMCSA T TMUS VZ"),
    ("XLV", "Biotechnology", "ABBV AMGN BNTX GILD MRNA REGN RVMD VRTX"),
    ("XLV", "Pharmaceuticals", "BMY JNJ LLY MRK NVO PFE"),
    ("XLV", "Medical Equipment", "ABT DHR ISRG MDT TMO"),
    ("XLV", "Diagnostics", "NTRA"),
    ("XLV", "Managed Healthcare", "CI CVS HUM UNH"),
    ("XLU", "Electric Utilities", "AEP CEG D DUK ES EXC NEE NRG SO TLN VST"),
    ("XLRE", "REITs", "AMT DLR EQIX O PLD SPG WELL"),
    ("XLB", "Materials & Packaging", "AMCR APD DOW LIN"),
    ("XLB", "Specialty Chemicals", "SHW"),
    ("XLB", "Mining & Metals", "ALB FCX MP NEM NUE USAR"),
    ("XLE", "Oil & Gas", "COP CVX EOG OXY SLB XOM"),
    ("XLE", "Oil & Gas Refining", "VLO MPC PSX"),
    ("XLK", "Solar Equipment", "ENPH FSLR"),
)
REFERENCE = {
    ticker: (sector, industry)
    for sector, industry, symbols in REFERENCE_GROUPS for ticker in symbols.split()
}
SECTOR_FUNDS = {code: (code, "Sector ETFs") for code in SECTOR_NAMES if code.startswith("XL")}
SECTOR_FUNDS.update({ticker: ("XLK", "Semiconductor ETFs") for ticker in ("DRAM", "SMH", "SOXX", "SOXL")})
OTHER_FUNDS = {
    ticker: industry
    for industry, symbols in (
        ("Broad Market ETFs", "DIA IWM IVV ITOT QQQ QQQM RSP SCHB SCHD SCHG SCHX SPY TQQQ VOO VTI VT VUG VXUS"),
        ("Fixed Income ETFs", "AGG BND HYG IEF LQD SGOV SHY TLT USFR"),
        ("Commodity Funds", "GLD IAU SLV USO UNG"),
        ("Currency Funds", "UUP"),
        ("Thematic ETFs", "ARKK XBI"),
        ("Digital Asset ETFs", "BITB ETHA FBTC GBTC IBIT"),
        ("Market Indexes", "VIX SPX NDX DJI RUT"),
    ) for ticker in symbols.split()
}
MACRO_SYMBOLS = {"NQ", "YM", "RTY", "DXY"}
INDUSTRY_SECTORS = {
    "semiconductors": "XLK", "semiconductor equipment & materials": "XLK",
    "technology": "XLK", "software - infrastructure": "XLK", "software - application": "XLK",
    "banking": "XLF", "banks": "XLF", "financial services": "XLF", "insurance": "XLF",
    "aerospace & defense": "XLI", "industrial conglomerates": "XLI", "machinery": "XLI",
    "automobiles": "XLY", "biotechnology": "XLV", "pharmaceuticals": "XLV",
    "health care": "XLV", "healthcare": "XLV", "telecommunication": "XLC",
    "telecommunication services": "XLC", "utilities": "XLU", "real estate": "XLRE",
}


def label(value) -> str:
    text = str(value or "").strip()
    return text if text.casefold() not in MISSING else ""


def etf_for(sector: str | None, industry: str | None = None) -> str:
    """Sector code for a provider profile. Infer from unambiguous industries."""
    return SECTOR_ALIASES.get(label(sector).casefold()) or INDUSTRY_SECTORS.get(label(industry).casefold(), "")


def builtin_map() -> dict[str, str]:
    from market_engine import _REFERENCE_TICKER_SECTOR

    proxies = {**_REFERENCE_TICKER_SECTOR, **EXTRA}
    return {
        **{ticker: "XLK" if code == "SMH" else code for ticker, code in proxies.items()},
        **{ticker: code for ticker, (code, _) in REFERENCE.items()},
        **{ticker: code for ticker, (code, _) in SECTOR_FUNDS.items()},
        **dict.fromkeys(OTHER_FUNDS, "INDEX"),
        **dict.fromkeys(MACRO_SYMBOLS, "FUT"),
    }


def classify_tickers(tickers, profiles, fundamentals, resolved=None) -> dict:
    """Resolve each ticker once using the same criteria in both views."""
    builtins = builtin_map()
    resolved = resolved or {}
    classifications = {}
    for ticker in dict.fromkeys(tickers):
        profile = profiles.get(ticker, {})
        provider_sector, provider_industry = fundamentals.get(ticker, (None, None))
        cached_sector, cached_industry = resolved.get(ticker, (None, None))
        profile_sector = etf_for(profile.get("company_sector"))
        fundamental_sector = etf_for(provider_sector)
        saved_sector = etf_for(cached_sector)
        industry = label(profile.get("company_industry"))
        fund_industry = label(provider_industry)
        if ticker in SECTOR_FUNDS:
            code, detail = SECTOR_FUNDS[ticker]
        elif ticker in OTHER_FUNDS or ticker.startswith("^"):
            code, detail = "INDEX", OTHER_FUNDS.get(ticker, "Market Indexes")
        elif ticker in MACRO_SYMBOLS or ticker.endswith("=F") or ticker.endswith("=X") or ticker in {"BTC-USD", "ETH-USD"}:
            code, detail = "FUT", "Futures & Macro"
        elif ticker in REFERENCE:
            code, detail = REFERENCE[ticker]
        else:
            code = (profile_sector or fundamental_sector or saved_sector or etf_for(None, industry)
                    or etf_for(None, fund_industry) or builtins.get(ticker, ""))
            detail = next((name for name, source in (
                (industry, profile_sector), (fund_industry, fundamental_sector),
                (label(cached_industry), saved_sector),
            ) if name and (not source or source == code) and etf_for(None, name) in ("", code)), "")
        company = label(profile.get("company_name"))
        classifications[ticker] = dict(code=code, ticker=ticker, sector=SECTOR_NAMES.get(code, ""),
                                       industry=detail, company=company if company.casefold() != ticker.casefold() else "")
    return classifications


def _ensure(conn):
    from database import ensure_schema

    def create(db):
        db.execute("""CREATE TABLE IF NOT EXISTS symbol_classifications (
            ticker TEXT PRIMARY KEY, sector TEXT NOT NULL, industry TEXT)""")

    ensure_schema(conn, "symbol_classifications", ["symbol_classifications"], create)


def _resolved_classifications(tickers):
    from database import get_db

    found = {}
    conn = get_db()
    try:
        _ensure(conn)
        for start in range(0, len(tickers), 400):
            batch = tickers[start:start + 400]
            marks = ",".join("?" for _ in batch)
            for row in conn.execute(
                f"SELECT ticker, sector, industry FROM symbol_classifications WHERE ticker IN ({marks})", batch,
            ).fetchall():
                found[row["ticker"]] = (row["sector"], row["industry"])
    finally:
        conn.close()
    return found


def classifications_for(tickers) -> dict:
    from database import get_cached_company_classifications
    from wealth_store import sectors_for

    tickers = list(dict.fromkeys(str(t).strip().upper() for t in tickers if str(t or "").strip()))
    if not tickers:
        return {}
    profiles = get_cached_company_classifications(tickers)
    fundamentals = {}
    for start in range(0, len(tickers), 400):
        fundamentals.update(sectors_for(tickers[start:start + 400]))
    try:
        resolved = _resolved_classifications(tickers)
    except Exception as exc:
        logger.debug("Sector classification cache unavailable: %s", exc)
        resolved = {}
    return classify_tickers(tickers, profiles, fundamentals, resolved)


def sector_map(tickers) -> dict[str, str]:
    return {ticker: row["code"] for ticker, row in classifications_for(tickers).items() if row["code"]}


_RETRY_AFTER = {}
_LOCK = threading.Lock()
_WORKING = False
_RETRY_SECONDS = 15 * 60


def _resolve_batch(tickers):
    from database import get_db
    from intel_engine import _yahoo_company_info

    for ticker in tickers:
        try:
            profile = _yahoo_company_info(ticker)
            industry = label(profile.get("industry"))
            code = "INDEX" if profile.get("quoteType") in {"ETF", "MUTUALFUND", "INDEX"} else etf_for(profile.get("sector"), industry)
            if not code:
                continue
            conn = get_db()
            try:
                _ensure(conn)
                conn.execute(
                    "INSERT INTO symbol_classifications (ticker, sector, industry) VALUES (?, ?, ?) "
                    "ON CONFLICT(ticker) DO UPDATE SET sector = excluded.sector, industry = excluded.industry",
                    (ticker, SECTOR_NAMES[code], industry),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("Sector lookup failed for %s: %s", ticker, exc)


def resolve_unknown_async(tickers, known, limit: int = 24) -> int:
    """Queue a bounded group of unresolved tickers with a cooldown on retries."""
    global _WORKING
    if os.environ.get("TRADESTAAR_NO_BACKGROUND", "").strip().lower() in {"1", "true", "yes"}:
        return 0
    now = monotonic()
    with _LOCK:
        if _WORKING:
            return 0
        expired = [ticker for ticker, retry in _RETRY_AFTER.items() if retry <= now]
        for ticker in expired:
            del _RETRY_AFTER[ticker]
        batch = [ticker for ticker in dict.fromkeys(tickers)
                 if ticker and ticker not in known and ticker not in _RETRY_AFTER
                 and re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", ticker)][:limit]
        if not batch:
            return 0
        _WORKING = True
        _RETRY_AFTER.update(dict.fromkeys(batch, now + _RETRY_SECONDS))

    def run():
        global _WORKING
        try:
            _resolve_batch(batch)
        finally:
            with _LOCK:
                _WORKING = False

    threading.Thread(target=run, daemon=True, name="sector_classification").start()
    return len(batch)
