"""Freeze price scenarios at publication. Compare with matched, split-adjusted
price returns only. These are conditional price scenarios, excluding dividends.
"""
from datetime import date
from statistics import mean
import future_projection as fp
import intrinsic_value as iv

HORIZONS = (3, 5, 10)


def freeze(data, assumptions, quote, observed):
    price = iv.positive(quote.get("price"))
    known, priced = iv.day(data.get("filed")), iv.day(quote.get("as_of"))
    if not price or not known or not priced or not known <= priced <= observed.date():
        return None
    if (observed.date() - priced).days > 5 or not data.get("share_basis_verified"):
        return None
    paths = {}
    for name in ("bear", "base", "bull"):
        try:
            path = fp.build(data, assumptions[name], price=price)
            if not path.get("available"):
                return None
            paths[name] = path["fair"]
        except (ArithmeticError, TypeError, KeyError, ValueError):
            return None
    forecast = {}
    for n in HORIZONS:
        values = [iv.number(paths[k].get(n)) for k in ("bear", "base", "bull")]
        if all(v is not None and v >= 0 for v in values) and values == sorted(values):
            forecast[str(n)] = [(v/price)**(1/n)-1 for v in values]
    return {"issued": observed.date().isoformat(), "priced": priced.isoformat(), "price": price,
            "version": iv.VERSION, "price_cagr": forecast} if forecast else None


def evaluate(records, outcomes, as_of):
    """Match frozen records with realized price factors for the same security and dates.

    outcomes maps (ticker, quote date, years) to {end, stock, benchmark}. Factors
    include split adjustments and any delisting recovery, with zero a total loss.
    Count one forecast per security, horizon, model version and non-overlapping window.
    """
    groups, used = {}, {}
    for ticker, record in sorted(records, key=lambda pair: pair[1]["issued"]):
        start, issued = iv.day(record["priced"]), iv.day(record["issued"])
        if not start or not issued or not start <= issued <= as_of or (issued-start).days > 5:
            continue
        for n in HORIZONS:
            band = record["price_cagr"].get(str(n))
            if not band:
                continue
            group = groups.setdefault((record["version"], n), {"pending": 0, "missing": 0, "overlap": 0, "rows": []})
            try:
                target = start.replace(year=start.year+n)
            except ValueError:
                target = date(start.year+n, 2, 28)
            if target > as_of:
                group["pending"] += 1
                continue
            key = (ticker, record["version"], n)
            if key in used and start < used[key]:
                group["overlap"] += 1
                continue
            obs = outcomes.get((ticker, record["priced"], n)) or {}
            end = iv.day(obs.get("end"))
            stock, benchmark = iv.number(obs.get("stock")), iv.positive(obs.get("benchmark"))
            if not end or end > as_of or not 0 <= (target-end).days <= 7 or stock is None or stock < 0 or not benchmark:
                group["missing"] += 1
                continue
            used[key] = target
            actual, index = stock**(1/n)-1, benchmark**(1/n)-1
            group["rows"].append((abs(actual-band[1]), band[0] <= actual <= band[2], actual-index, actual >= .20-1e-10))
    result = []
    for (version, years), group in sorted(groups.items()):
        rows = group.pop("rows")
        result.append(dict(group, version=version, years=years, n=len(rows),
                           **{name: mean(r[i] for r in rows) if rows else None for i, name in enumerate(
                               ("mean_absolute_error", "range_hit_rate", "mean_excess", "goal_hit_rate"))}))
    return result


def report(conn, outcomes, as_of):
    """Read frozen observations across the full tracked universe, including exited names."""
    from json import loads
    from intrinsic_research import KIND

    def records():
        rows = conn.execute("SELECT ticker,data FROM intel_snapshots WHERE kind = ?", (KIND,))
        for row in rows:
            forecast = loads(row["data"]).get("forecast_record")
            if forecast:
                yield row["ticker"], forecast

    return evaluate(records(), outcomes, as_of)


if __name__ == "__main__":
    import argparse
    import csv
    import json
    from database import get_db

    parser = argparse.ArgumentParser(description="Check saved price forecasts against realized prices and the S&P 500 price index.")
    parser.add_argument("outcomes_csv", help="ticker,priced,years,end,stock,benchmark")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = parser.parse_args()
    observed = {}
    with open(args.outcomes_csv, encoding="utf-8", newline="") as source:
        for row in csv.DictReader(source):
            key = (row["ticker"].strip().upper(), row["priced"], int(row["years"]))
            if key in observed:
                parser.error(f"Duplicate observation {key}")
            observed[key] = row
    conn = get_db()
    try:
        print(json.dumps(report(conn, observed, args.as_of), indent=2, allow_nan=False))
    finally:
        conn.close()
