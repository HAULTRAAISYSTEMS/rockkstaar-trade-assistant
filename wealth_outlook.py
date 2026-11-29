"""Long-term outlook for a portfolio: ranges and odds, never a single guess.

Everything here is a model of what COULD happen, stated with its
assumptions:

  assumptions   each holding's expected return and volatility. Volatility,
                beta and correlation come from its own daily history; the
                expected return blends that history with a market prior
                (4% risk-free + beta x 5% equity premium), weighting history
                less the shorter it is (never more than 35%), and capped at
                -2%..+20% a year so one great run isn't projected forever.
  projection    thousands of simulated paths of yearly returns with your
                yearly contribution added: the 10th / 25th / 50th / 75th /
                90th percentile value for each year out to 30.
  goals         the chance of reaching a target by a year, and the yearly
                contribution that would lift it to 80%.
  stress        what the current mix would have lost in the 2008, 2020 and
                2022 sell-offs: each holding's real drop when its history
                covers it, else beta x the market's drop (marked "est.").
  income        dividends now and in ten years, reinvested.

Pure (numpy); the route supplies holdings, bars and goals.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np

RF = 0.04
ERP = 0.05
CASH_RATE = 0.04
MU_MIN, MU_MAX = -0.02, 0.20
VOL_MIN, VOL_MAX = 0.10, 0.90
HISTORY_WEIGHT_MAX = 0.35
DEFAULT_RHO = 0.5
PATHS = 4000
YEARS = 30
PCTS = (10, 25, 50, 75, 90)

SCENARIOS = (
    {"key": "gfc", "name": "2008 financial crisis", "start": "2007-10-09", "end": "2009-03-09",
     "market": -0.552, "recovery_months": 49},
    {"key": "covid", "name": "2020 COVID crash", "start": "2020-02-19", "end": "2020-03-23",
     "market": -0.337, "recovery_months": 5},
    {"key": "bear22", "name": "2022 rate-hike bear market", "start": "2022-01-03", "end": "2022-10-12",
     "market": -0.254, "recovery_months": 24},
)


def _series(bars) -> dict[int, float]:
    """{day number: close} from {"timestamps", "closes"} (UTC days)."""
    out = {}
    if not bars:
        return out
    for t, c in zip(bars.get("timestamps") or [], bars.get("closes") or []):
        if t is None or c is None:
            continue
        try:
            c = float(c)
        except (TypeError, ValueError):
            continue
        if c > 0 and math.isfinite(c):
            out[int(t) // 86400] = c
    return out


def _returns(series: dict[int, float], days: list[int] | None = None) -> np.ndarray:
    keys = days if days is not None else sorted(series)
    px = np.array([series[d] for d in keys], dtype=float)
    return np.diff(np.log(px)) if len(px) > 1 else np.array([])


def stats(bars, market_bars=None) -> dict:
    """Annualised volatility, mean log return, beta to the market, years of history."""
    s = _series(bars)
    if len(s) < 60:
        return {"years": 0.0, "vol": None, "hist": None, "beta": None}
    days = sorted(s)
    r = _returns(s)
    years = (days[-1] - days[0]) / 365.25
    vol = float(np.std(r, ddof=1) * math.sqrt(252))
    hist = float(np.mean(r) * 252 + vol * vol / 2)          # arithmetic annual mean
    beta = None
    m = _series(market_bars)
    common = [d for d in days if d in m][-756:]               # last ~3 years
    if len(common) > 60:
        ra, rm = _returns(s, common), _returns(m, common)
        var = float(np.var(rm, ddof=1))
        if var > 0:
            beta = float(np.cov(ra, rm, ddof=1)[0, 1] / var)
    return {"years": round(years, 1), "vol": vol, "hist": hist, "beta": beta}


def assume(st: dict) -> dict:
    """Expected return and volatility for one holding from its stats."""
    beta = st.get("beta")
    beta = 1.2 if beta is None else max(0.3, min(2.5, beta))
    prior = RF + beta * ERP
    hist, years = st.get("hist"), st.get("years") or 0.0
    w = min(HISTORY_WEIGHT_MAX, years / 20.0) if hist is not None else 0.0
    mu = w * max(-0.30, min(0.60, hist)) + (1 - w) * prior if hist is not None else prior
    vol = st.get("vol") or 0.30
    return {"mu": max(MU_MIN, min(MU_MAX, mu)), "vol": max(VOL_MIN, min(VOL_MAX, vol)), "beta": beta,
            "history_weight": round(w, 2), "years": years}


def correlation(bars_by_ticker: dict, tickers: list[str]) -> np.ndarray:
    """Pairwise correlation of daily returns on common days (default 0.5)."""
    n = len(tickers)
    rho = np.full((n, n), DEFAULT_RHO)
    np.fill_diagonal(rho, 1.0)
    series = {t: _series(bars_by_ticker.get(t)) for t in tickers}
    for i in range(n):
        for j in range(i + 1, n):
            a, b = series[tickers[i]], series[tickers[j]]
            common = sorted(set(a) & set(b))[-504:]
            if len(common) > 60:
                c = float(np.corrcoef(_returns(a, common), _returns(b, common))[0, 1])
                if math.isfinite(c):
                    rho[i, j] = rho[j, i] = max(-0.5, min(0.95, c))
    return rho


def portfolio(weights: np.ndarray, mus: np.ndarray, vols: np.ndarray, rho: np.ndarray,
              cash_weight: float = 0.0) -> tuple[float, float]:
    """Expected yearly return and volatility of the mix (cash earns CASH_RATE)."""
    cov = np.outer(vols, vols) * rho
    mu = float(weights @ mus + cash_weight * CASH_RATE)
    sigma = float(math.sqrt(max(0.0, weights @ cov @ weights)))
    return mu, sigma


def simulate(value: float, contrib: float, mu: float, sigma: float, years: int = YEARS,
             paths: int = PATHS, seed: int = 7, draws: np.ndarray | None = None) -> np.ndarray:
    """Paths x (years + 1) of values; contributions land at the start of each year."""
    if draws is None:
        draws = np.random.default_rng(seed).standard_normal((paths, years))
    s2 = math.log(1 + sigma * sigma / (1 + mu) ** 2)
    growth = np.exp(math.log(1 + mu) - s2 / 2 + math.sqrt(s2) * draws)
    out = np.empty((draws.shape[0], years + 1))
    out[:, 0] = value
    v = np.full(draws.shape[0], float(value))
    for y in range(years):
        v = (v + contrib) * growth[:, y]
        out[:, y + 1] = v
    return out


def projection(value: float, contrib: float, mu: float, sigma: float, years: int = YEARS) -> dict:
    sims = simulate(value, contrib, mu, sigma, years)
    bands = {f"p{p}": [round(float(x), 2) for x in np.percentile(sims, p, axis=0)] for p in PCTS}
    contributed = [round(value + contrib * y, 2) for y in range(years + 1)]
    return {"years": years, "bands": bands, "contributed": contributed}


def goal_odds(value: float, contrib: float, mu: float, sigma: float, target: float, year_n: int,
              want: float = 0.8) -> dict:
    """Chance of being at or above `target` after `year_n` years, and the
    yearly contribution that would make it `want` (same random draws)."""
    year_n = max(1, min(YEARS, int(year_n)))
    draws = np.random.default_rng(11).standard_normal((PATHS, year_n))
    def p(c):
        return float(np.mean(simulate(value, c, mu, sigma, year_n, draws=draws)[:, -1] >= target))
    prob = p(contrib)
    needed = None
    if prob < want:
        lo, hi = contrib, max(contrib * 2, 1000.0)
        while p(hi) < want and hi < 1e7:
            hi *= 2
        if hi < 1e7:
            for _ in range(30):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if p(mid) < want else (lo, mid)
            needed = round(hi, -1)
    return {"target": target, "years": year_n, "probability": round(prob, 3),
            "contribution_for_80": needed, "contribution": contrib}


def _iso_day(s: str) -> int:
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()) // 86400


def stress(holdings: list[dict], bars_by_ticker: dict, betas: dict, value: float, cash: float) -> list[dict]:
    """Each scenario's loss for today's mix."""
    out = []
    invested = sum(h["value"] for h in holdings)
    total = invested + (cash or 0)
    if total <= 0:
        return out
    for sc in SCENARIOS:
        a, b = _iso_day(sc["start"]), _iso_day(sc["end"])
        rows, loss = [], 0.0
        for h in holdings:
            s = _series(bars_by_ticker.get(h["ticker"]))
            days = [d for d in sorted(s) if a <= d <= b]
            if days and min(s) <= a + 5:
                peak, dd = s[days[0]], 0.0
                for d in days:
                    peak = max(peak, s[d])
                    dd = min(dd, s[d] / peak - 1)
                drop, est = dd, False
            else:
                beta = betas.get(h["ticker"]) or 1.2
                drop, est = max(-0.95, min(0.0, beta * sc["market"])), True
            loss += h["value"] / total * drop
            rows.append({"ticker": h["ticker"], "drop": round(drop, 4), "est": est})
        out.append({**{k: sc[k] for k in ("key", "name", "market", "recovery_months")},
                    "loss_pct": round(loss, 4), "loss": round(loss * total, 2), "holdings": rows})
    return out


def income(dividends_12m: float | None, value: float, growth: float = 0.05, years: int = 10) -> dict:
    d = float(dividends_12m or 0)
    yld = d / value if value else 0.0
    future = d * ((1 + growth) ** years) * ((1 + yld) ** years)   # raises + reinvested shares
    return {"annual": round(d, 2), "yield": round(yld, 4), "in_10y": round(future, 2), "growth": growth}


def build(holdings: list[dict], cash: float, contrib: float, bars_by_ticker: dict, market_bars,
          dividends_12m: float | None = None) -> dict:
    """The whole outlook for today's holdings ([{ticker, value}]), cash and yearly contribution."""
    holdings = [h for h in holdings if (h.get("value") or 0) > 0]
    invested = sum(h["value"] for h in holdings)
    value = invested + max(0.0, cash or 0.0)
    if value <= 0:
        return {"ok": False, "error": "No holdings to project."}
    tickers = [h["ticker"] for h in holdings]
    per = {}
    for t in tickers:
        st = stats(bars_by_ticker.get(t), market_bars)
        per[t] = {**st, **assume(st)}
    w = np.array([h["value"] / value for h in holdings])
    mus = np.array([per[t]["mu"] for t in tickers])
    vols = np.array([per[t]["vol"] for t in tickers])
    rho = correlation(bars_by_ticker, tickers)
    mu, sigma = portfolio(w, mus, vols, rho, cash_weight=max(0.0, cash or 0.0) / value)
    return {
        "ok": True, "value": round(value, 2), "cash": round(cash or 0, 2), "contribution": contrib,
        "mu": round(mu, 4), "sigma": round(sigma, 4),
        "holdings": [{"ticker": t, "weight": round(float(wi), 4), "mu": round(per[t]["mu"], 4),
                      "vol": round(per[t]["vol"], 4), "beta": round(per[t]["beta"], 2),
                      "hist": round(per[t]["hist"], 4) if per[t]["hist"] is not None else None,
                      "years": per[t]["years"], "history_weight": per[t]["history_weight"]}
                     for t, wi in zip(tickers, w)],
        "projection": projection(value, contrib, mu, sigma),
        "stress": stress(holdings, bars_by_ticker, {t: per[t]["beta"] for t in tickers}, value, cash),
        "income": income(dividends_12m, value),
    }
