"""Read an earnings press release: the quarter, the numbers, the outlook.

Works on the HTML of the release itself, wherever it came from: the SEC 8-K
exhibit 99.1 or the company's investor-relations page. Both carry the same
document, usually with the statement of operations and a GAAP to non-GAAP
reconciliation as HTML tables, and the headline numbers repeated in prose.

What it extracts, each only when read with confidence:

  revenue, net_income, eps_gaap (diluted), eps_adj (non-GAAP / adjusted diluted)
  the same for the year-ago quarter (from the matching table column), and
  year-over-year growth from those pairs
  guidance: next-period revenue / EPS ranges, with the sentences they came from
  the fiscal period: "Q3 FY2027", the period end date, and a key that is the
  same whichever source reported the quarter

Tables first, prose as the fallback. A number this cannot place is left out:
a missing figure shows as missing, a misread one would be repeated as fact.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from html.parser import HTMLParser

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}

_TOTAL_REVENUE = {"total revenue", "total revenues", "total net revenue", "total net revenues", "total revenue, net"}
_REVENUE = {"revenue", "revenues", "net revenue", "net revenues", "revenue, net"}
_NET_SALES = {"sales", "net sales", "total sales", "total net sales"}
_DATE = re.compile(r"(january|february|march|april|may|june|july|august|september|october|november|december|"
                   r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\.?\s+(\d{1,2})(?:,\s*|\s+)(\d{4})", re.I)
_NUMCELL = re.compile(r"^\(?\s*\$?\s*(\d[\d,]*(?:\.\d+)?)\s*\)?$")
_DASH = {"—", "–", "-", "— ", "−"}


# ── HTML → tables and text ─────────────────────────────────────────────────
class _Doc(HTMLParser):
    """Tables as lists of rows (cell text), each table with the scale last
    seen above or inside it; plus the document's plain text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self.text: list[str] = []
        self.scale: float | None = None
        self._depth = 0
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "table":
            self._depth += 1
            if self._depth == 1:
                self.tables.append({"rows": [], "scale": self.scale})
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")
        elif tag in ("br", "p", "div", "li") and self._cell is None:
            self.text.append(" ¶ ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            cells = [c for c in self._row if c]
            if cells and self.tables:
                self.tables[-1]["rows"].append(cells)
            self._row = None
            self.text.append(" ¶ ")
        elif tag == "table":
            self._depth = max(0, self._depth - 1)
        elif tag in ("p", "div", "li"):
            self.text.append(" ¶ ")

    def handle_data(self, data):
        if self._skip:
            return
        low = data.lower()
        scale = (1e6 if "in millions" in low else 1e3 if "in thousands" in low
                 else 1e9 if "in billions" in low else None)
        if scale:
            self.scale = scale
            if self.tables and self._depth:
                self.tables[-1]["scale"] = scale
        if self._cell is not None:
            self._cell.append(data)
        if not self._depth:              # prose only: table cells are read as tables
            self.text.append(data)


def _parse_html(doc: str) -> _Doc:
    p = _Doc()
    try:
        p.feed(doc or "")
    except Exception:
        pass
    return p


def _label(cell: str) -> str:
    return re.sub(r"[:\s]+$", "", re.sub(r"\(\w\)|\s+", " ", cell).strip().lower())


def _values(cells: list[str]) -> list[float | None]:
    """The numbers in a data row, in column order. "$" cells are dropped,
    dashes keep an unavailable column, "(1.2" + ")" and "(1.2)" are negative, % cells are
    not values of this row's unit and are dropped."""
    out: list[float | None] = []
    i = 0
    while i < len(cells):
        c = cells[i].strip().replace(" ", "").replace("\xa0", " ")
        if not c or c == "$" or c == ")" or c.endswith("%") or c == "%":
            i += 1
            continue
        if c in _DASH:
            out.append(None)
            i += 1
            continue
        neg = c.startswith("(") or c.startswith("$(") or c.startswith("$ (")
        m = _NUMCELL.match(c.replace("$ ", "$"))
        if not m:
            i += 1
            continue
        v = float(m.group(1).replace(",", ""))
        out.append(-v if neg else v)
        i += 1
    return out


def _date_of(m) -> date | None:
    mon = m.group(1).lower().rstrip(".")
    try:
        return date(int(m.group(3)), MONTHS["sep" if mon == "sept" else mon], int(m.group(2)))
    except (KeyError, ValueError):
        return None


def _header_dates(rows: list[list[str]]) -> list[date]:
    """Column dates from the header rows ("October 31, 2026 | August 1, 2026 | ...")."""
    for cells in rows[:8]:
        found = []
        for c in cells:
            for m in _DATE.finditer(c):
                d = _date_of(m)
                if d:
                    found.append(d)
        if len(found) >= 2:
            return found
    # years only ("2026 | 2025") under a "Three months ended October 31," row
    for i, cells in enumerate(rows[:8]):
        years = [int(c) for c in cells if re.fullmatch(r"(19|20)\d{2}", c.strip())]
        if len(years) >= 2:
            md = None
            for prev in rows[max(0, i - 3):i]:
                m = re.search(r"(january|february|march|april|may|june|july|august|september|october|november|december)"
                              r"\s+(\d{1,2})", " ".join(prev), re.I)
                if m:
                    md = (MONTHS[m.group(1).lower()], int(m.group(2)))
            if md:
                out = []
                for y in years:
                    try:
                        out.append(date(y, md[0], md[1]))
                    except ValueError:
                        pass
                if len(out) >= 2:
                    return out
    return []


def _prior_index(dates: list[date]) -> int | None:
    """The column holding the same quarter a year earlier."""
    if len(dates) < 2:
        return None
    for i, d in enumerate(dates[1:], start=1):
        if 340 <= (dates[0] - d).days <= 390:
            return i
    return None


def _num_in(text: str) -> float | None:
    m = re.search(r"\(?\$?\s*(\d[\d,]*(?:\.\d+)?)\)?", text)
    return float(m.group(1).replace(",", "")) if m else None


# ── the numbers ────────────────────────────────────────────────────────────
def _tables(p: _Doc, reported_end: str | None, *, quarterly: bool) -> dict:
    out, ranks = {}, {}

    def put(key, cur, prior, rank):
        if ranks.get(key, -1) >= rank or cur is None:
            return
        ranks[key] = rank
        out[key] = cur
        if prior is not None:
            out[key + "_prior"] = prior
        else:
            out.pop(key + "_prior", None)

    for t in p.tables:
        rows, scale = t["rows"], t["scale"]
        dates = _header_dates(rows)
        header = " ".join(" ".join(row) for row in rows[:4]).lower()
        quarter_columns = re.search(r"three months|3 months|quarter ended|(?:12|13|14|twelve|thirteen|fourteen) weeks ended", header)
        longer_columns = re.search(r"(?:six|nine|twelve|6|9|12) months ended|(?:year|52 weeks|53 weeks) ended", header)
        if quarterly and longer_columns and (not quarter_columns or longer_columns.start() < quarter_columns.start()):
            continue
        if reported_end and dates and dates[0].isoformat() != reported_end:
            continue
        pi = _prior_index(dates)
        period_rank = (10 if quarter_columns else 0) + (5 if dates else 0)
        context = ""
        for cells in rows:
            label = _label(cells[0])
            vals = _values(cells[1:])
            if label and not vals:
                context = label
                continue
            if not label or not vals:
                continue
            # Common/ordinary shares are still per-share amounts. Bare Diluted
            # rows following a weighted-average share heading are share counts.
            label = re.sub(r"per (?:(?:common|ordinary) )?shares?\b", "per share", label)
            context = re.sub(r"per (?:(?:common|ordinary) )?shares?\b", "per share", context)
            if (label in ("diluted", "basic") and ("per share" in context or "eps" in context)
                    and "weighted" not in context and "shares used" not in context):
                label = context + " " + label
            adj = any(w in label for w in ("non-gaap", "non gaap", "adjusted"))
            per_share = "per share" in label or "per diluted share" in label or bool(re.search(r"\beps\b", label))
            if any(w in label for w in ("margin", "weighted", "growth", "%", "shares used", "impact", "adjustments")):
                continue
            cur = vals[0]
            if cur is None:
                continue
            prior = vals[pi] if pi is not None and pi < len(vals) else None
            key, rank = None, period_rank
            if scale and not adj and label in _TOTAL_REVENUE | _REVENUE | _NET_SALES | {"membership fees"}:
                key = ("revenue" if label in _TOTAL_REVENUE | _REVENUE else
                       "net_sales" if label in _NET_SALES else "membership_fees")
                rank += 2 if label in _TOTAL_REVENUE else 0
                cur, prior = cur * scale, prior * scale if prior is not None else None
            elif (scale and not adj and not per_share
                  and re.match(r"(gaap )?net \(?(income|loss)\)?", label)
                  and not any(w in label for w in ("noncontrolling", "attributable to non", "before", "from discontinued"))):
                key = "net_income"
                cur, prior = cur * scale, prior * scale if prior is not None else None
            elif per_share and abs(cur) < 1000 and ("diluted" in label or (adj and "basic" not in label)):
                key = "eps_adj" if adj else "eps_gaap"
                rank += 2 if "diluted" in label else 0
            if key:
                if "loss" in label and "income" not in label:
                    cur, prior = -abs(cur), -abs(prior) if prior is not None else None
                put(key, cur, prior, rank)
                if dates:
                    put("period_end", dates[0].isoformat(), None, period_rank)
    return out


_UNIT = {"billion": 1e9, "million": 1e6, "thousand": 1e3}


def _prose(text: str) -> dict:
    """Headline numbers from the release's opening paragraphs."""
    out: dict = {}
    flat = " ".join(text.split())
    flat = re.split(r"¶\s*(?:financial |business )?(?:outlook|guidance)\s*[:.]?\s*¶", flat,
                    maxsplit=1, flags=re.I)[0]
    # Forward-looking sentences and standalone guide sections are never actuals.
    flat = " ¶ ".join(s for s in re.split(r"(?<=[.;])\s+(?=[A-Z•·])|¶", flat)
                      if not re.search(r"\b(?:expects?|expected to|anticipates?|forecasts?|projects?|guidance for)\b", s, re.I))
    for label, key in ((r"(?:total )?(?:net )?revenues?", "revenue"),
                       (r"(?:net )?sales", "net_sales")):
        m = re.search(r"(?<![\w-])" + label + r" (?:for the [^.$]{0,80}? )?(?:was|were|of|totaled|reached) "
                      r"(?:a record )?\$([\d,.]+) (billion|million)", flat, re.I)
        if m and not re.search(r"(?:adjusted|non-gaap|expects?|forecasts?|guidance)\s*$",
                               flat[max(0, m.start() - 35):m.start()], re.I):
            out[key] = float(m.group(1).replace(",", "")) * _UNIT[m.group(2).lower()]
    m = re.search(
        r"(?<![-\w])(?:(GAAP) )?net (income|loss)(?: for the [^.$¶]{0,60}?)? (?:was |of )?"
        r"\$\(?([\d,.]+)\)? (billion|million|thousand)\s*[,;]?(?:\s+or)?\s+"
        r"\$\(?([\d,]+(?:\.\d+)?)\)? per diluted share",
        flat, re.I)
    if m and (m.group(1) or not re.search(r"(?:adjusted|non-gaap)\s*$", flat[max(0, m.start() - 20):m.start()], re.I)):
        sign = -1 if m.group(2).lower() == "loss" else 1
        out["net_income"] = sign * float(m.group(3).replace(",", "")) * _UNIT[m.group(4).lower()]
        out["eps_gaap"] = sign * float(m.group(5).replace(",", ""))
    m = re.search(r"(?:non-gaap|adjusted) (?:net income|earnings)[^.]{0,120}?\$\(?(\d+\.\d{2})\)? per (?:diluted )?share",
                  flat, re.I) or re.search(r"(?:non-gaap|adjusted) (?:diluted )?(?:eps|earnings per (?:diluted )?share)"
                                           r"(?: was| of)? \$\(?(\d+\.\d{2})", flat, re.I)
    if m:
        out["eps_adj"] = float(m.group(1))
    if "eps_gaap" not in out:
        m = (re.search(r"(?<![-\w])GAAP diluted net (?:income|loss|\(loss\) income|income \(loss\)) per share (?:of|was) \$\(?(\d+\.\d{2})", flat, re.I)
             or re.search(r"(?<![-\w])GAAP basic and diluted net (?:income|loss) per share were \$\(?\d+\.\d{2}\)? and \$\(?(\d+\.\d{2})", flat, re.I))
        if m:
            out["eps_gaap"] = float(m.group(1)) * (-1 if "loss" in m.group(0).lower() and "income" not in m.group(0).lower() else 1)
    if "eps_adj" not in out:
        m = re.search(r"non-gaap diluted net (?:income|earnings) per share (?:of|was) \$\(?(\d+\.\d{2})", flat, re.I)
        if m:
            out["eps_adj"] = float(m.group(1))
    return out


# ── the outlook ────────────────────────────────────────────────────────────
_GUIDE_CUE = re.compile(r"expected to be|expects?|outlook|guidance|anticipates?|forecasts?|projects?", re.I)
_SECTION = re.compile(r"(financial )?outlook|guidance|(?:company|we) (?:now )?expects?:|following (?:guidance|outlook)", re.I)
_MONEY = r"\$\s?\(?([\d,]+(?:\.\d+)?)\)?\s*(billion|million|thousand)?"


def _segments(flat: str):
    """Candidate guidance statements: sentences with a forward-looking cue,
    and every bullet in the text that follows an Outlook / "expects:" cue."""
    seen = set()
    for s in re.split(r"(?<=[.;])\s+(?=[A-Z•·])|¶", flat):
        s = s.strip()
        if s and _GUIDE_CUE.search(s):
            seen.add(s)
            yield s
    for m in _SECTION.finditer(flat):
        window = flat[m.start():m.start() + 1500]
        for s in re.split(r"[•·;¶]|(?<=\.)\s+(?=[A-Z])", window):
            s = s.strip()
            if s and s not in seen:
                seen.add(s)
                yield s


def guidance(text: str) -> list[dict]:
    flat = " ".join(text.split())
    out, keys = [], set()
    for s in _segments(flat):
        if len(s) > 400 or "$" not in s:
            continue
        low = s.lower()
        if re.search(r"\b(was|were|grew|increased|decreased|compared to|compared with)\b", low) and "expect" not in low:
            continue
        if "revenue" in low or "sales" in low:
            metric = "revenue"
        elif "per share" in low or re.search(r"\beps\b", low):
            metric = "eps"
        else:
            continue
        basis = "adjusted" if re.search(r"non-gaap|adjusted", low) else "gaap"
        item = {"metric": metric, "basis": basis, "text": s[:300]}
        rng = re.search(_MONEY + r"\s*(?:to|and|-|–)\s*" + _MONEY, s, re.I)
        pm = re.search(_MONEY + r"\s*(?:\+/-|±|plus or minus)\s*\$?\s?([\d,.]+)\s*(%|billion|million)?", s, re.I)
        if pm:
            u = _UNIT.get((pm.group(2) or "").lower(), 1)
            mid = float(pm.group(1).replace(",", "")) * u
            band = float(pm.group(3).replace(",", ""))
            band = mid * band / 100 if pm.group(4) == "%" else band * _UNIT.get((pm.group(4) or "").lower(), u)
            item.update({"mid": mid, "low": mid - band, "high": mid + band})
        elif rng:
            u1 = _UNIT.get((rng.group(2) or rng.group(4) or "").lower(), 1)
            u2 = _UNIT.get((rng.group(4) or rng.group(2) or "").lower(), 1)
            lo, hi = float(rng.group(1).replace(",", "")) * u1, float(rng.group(3).replace(",", "")) * u2
            if hi >= lo:
                item.update({"low": lo, "high": hi, "mid": (lo + hi) / 2})
        else:
            m = re.search(_MONEY, s, re.I)
            if m:
                item["mid"] = float(m.group(1).replace(",", "")) * _UNIT.get((m.group(2) or "").lower(), 1)
        if "mid" not in item:
            continue
        if metric == "eps" and abs(item["mid"]) > 1000:
            continue
        key = (metric, basis, round(item["mid"], 4))
        if key in keys:
            continue
        keys.add(key)
        out.append(item)
        if len(out) >= 6:
            break
    return out


# ── the fiscal period ──────────────────────────────────────────────────────
RELEASE_PARSE_VERSION = 3


def fiscal_from_text(text: str) -> tuple[int | None, int | None]:
    flat = " ".join(text.split())
    for pat, qi, yi in ((r"\b(first|second|third|fourth) (?:fiscal )?quarter and (?:fiscal )?year (\d{4}) (?:financial |earnings )?results", 1, 2),
                        (r"\b(first|second|third|fourth) (?:fiscal )?quarter (?:of )?(?:the )?fiscal (?:year )?(\d{4})", 1, 2),
                        (r"\bfiscal (?:year )?(\d{4}) (first|second|third|fourth) quarter", 2, 1),
                        (r"\b(first|second|third|fourth) quarter (?:of )?(?:fiscal )?(\d{4})", 1, 2),
                        (r"\bQ([1-4]) (?:FY|fiscal (?:year )?)\s?'?(\d{2,4})\b", 1, 2)):
        m = re.search(pat, flat, re.I)
        if m:
            q = ORDINAL.get(m.group(qi).lower()) if not m.group(qi).isdigit() else int(m.group(qi))
            y = int(m.group(yi))
            y = y + 2000 if y < 100 else y
            if q and 2000 <= y <= 2100:
                return q, y
    return None, None


def period_end_from_text(text: str) -> str | None:
    m = re.search(r"(?:quarter(?: and (?:fiscal )?year)?|three months|period) ended,?\s+" + _DATE.pattern,
                  " ".join(text.split()), re.I)
    d = _date_of(m) if m else None
    return d.isoformat() if d else None


def fiscal_period(period_end: str | None, fye_mmdd: str | None) -> tuple[int | None, int | None]:
    """(quarter, fiscal year) from the period end and the company's fiscal
    year end (SEC submissions "fiscalYearEnd", e.g. "0131"). Handles 52/53-week
    years whose quarters end a few days off the month end."""
    try:
        pe = date.fromisoformat(str(period_end)[:10])
        m, d = int(str(fye_mmdd)[:2]), int(str(fye_mmdd)[2:4])
    except (TypeError, ValueError):
        return None, None
    if not 1 <= m <= 12:
        return None, None
    for y in (pe.year, pe.year + 1):
        end = date(y, m, min(d, calendar.monthrange(y, m)[1]))
        if end >= pe - timedelta(days=7):
            months = (end.year * 12 + end.month) - (pe.year * 12 + pe.month)
            if end.day < 8 and months > 0:           # FY ends early in a month (e.g. May 2): count to April
                months -= 1
            if pe.day < 8:
                months += 1
            q = 4 - round(months / 3)
            return (q, end.year) if 1 <= q <= 4 else (None, None)
    return None, None


def period_month(period_end: str | None) -> str | None:
    """'2026-10' for Oct 31 and for Nov 1 alike: a 52/53-week quarter that
    ends in the first week of a month belongs to the month before."""
    try:
        pe = date.fromisoformat(str(period_end)[:10])
    except (TypeError, ValueError):
        return None
    if pe.day <= 7:
        pe = pe.replace(day=1) - timedelta(days=1)
    return f"{pe.year:04d}-{pe.month:02d}"


def validation_issues(primary: dict, secondary: dict, reason: str) -> dict:
    """Check comparable reported figures, allowing published headline rounding."""
    issues = {}
    for key in ("revenue", "eps_gaap", "eps_adj"):
        first, second = primary.get(key), secondary.get(key)
        if first is None or second is None:
            continue
        if key == "revenue":
            if primary.get("revenue_basis") != secondary.get("revenue_basis"):
                continue
            limit = max(abs(first), abs(second)) * 0.005
        else:
            limit = 0.01
        if abs(first - second) > limit + 1e-8:
            issues[key] = reason
    return issues


# ── entry point ────────────────────────────────────────────────────────────
def parse(doc: str) -> dict:
    """Everything this module can read from one release. Never raises."""
    p = _parse_html(doc)
    text = "".join(p.text)
    q, fy = fiscal_from_text(text)
    reported_end = period_end_from_text(text)
    out = _tables(p, reported_end, quarterly=bool(q or re.search(r"\bquarter\b", text, re.I)))
    lead = " ".join(text.split())[:800]
    # Keep the public announcement date separate from the SEC filing date,
    # the reported period, and any suggested earnings-calendar date.
    dateline = re.search(_DATE.pattern + r"\s*(?:—|–|--|-)\s*[^.]{0,180}?"
                         r"\b(?:reported|reports|announced|announces)\b", lead, re.I)
    if announced := (_date_of(dateline) if dateline else None):
        out["public_release_date"] = announced.isoformat()
    if re.search(r"\bpreliminary (?:financial |earnings )?results\b", lead, re.I):
        out["preliminary_results"] = True
    prose = _prose(text)
    issues = validation_issues(out, prose, "Statement and headline figures disagree")
    for k, v in prose.items():
        out.setdefault(k, v)
    if out.get("revenue") is not None:
        out["revenue_basis"] = "total_revenue"
        if ("membership_fees" in out and "net_sales" in out
                and out["net_sales"] + out["membership_fees"] > out["revenue"] * 1.001):
            issues["revenue"] = "Revenue components exceed the reported consolidated total"
    elif "net_sales" in out:
        out["revenue_basis"] = "net_sales"
        out["revenue"] = out["net_sales"]
        if "net_sales_prior" in out:
            out["revenue_prior"] = out["net_sales_prior"]
    if issues:
        out["validation_issues"] = issues
    for k in ("revenue", "net_income", "eps_gaap", "eps_adj"):
        cur, prior = out.get(k), out.get(k + "_prior")
        if cur is not None and prior not in (None, 0):
            out[k + "_yoy"] = (cur - prior) / abs(prior)
    if q:
        out["fiscal_quarter"], out["fiscal_year"] = q, fy
    out.setdefault("period_end", reported_end)
    if out.get("period_end") is None:
        out.pop("period_end", None)
    g = guidance(text)
    if g:
        out["guidance"] = g
    out["is_results"] = out.get("revenue") is not None and any(
        out.get(k) is not None for k in ("eps_gaap", "eps_adj", "net_income"))
    return out
