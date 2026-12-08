"""Investment Committee (Project Apex, phase 5).

One data pull (the *dossier*) is read by seven analyst roles in a single AI
call. Their views come back side by side: the committee shows who agrees,
who dissents and why. It never averages them into one score.

Rules the committee cannot break:

* M.C.F.F. decides eligibility. If the four-gate status is DO NOT BUY or
  INSUFFICIENT EVIDENCE, no vote can turn that into a buy.
* Every analyst may only use facts in the dossier, cited by id. Citations to
  facts that don't exist are dropped and counted.
* Cost basis is not in the dossier: what was paid does not change the case.
"""
from __future__ import annotations

import json
from collections import Counter

ROLES = (
    ("quality", "Quality analyst", "Moat and management: how durable is the advantage, and can you trust the people running it?"),
    ("financials", "Financial analyst", "The filed numbers: growth, margins, cash conversion, balance sheet, dilution, red flags."),
    ("growth", "Growth analyst", "The future gate: where growth comes from over 5–10 years and what could stop it."),
    ("valuation", "Valuation analyst", "Price versus value: fair value, the reverse DCF, scenarios and the multiples against history."),
    ("risk", "Risk manager", "Portfolio fit: position weight, concentration, drawdown and what breaks the thesis."),
    ("bear", "Skeptic", "Make the strongest honest case against owning it. Do not soften it."),
    ("planner", "Wealth planner", "The investor's plan: roadmap goal, contributions, and whether this position helps or hurts it."),
)
ROLE_KEYS = tuple(k for k, _, _ in ROLES)
ROLE_LABEL = {k: label for k, label, _ in ROLES}
STANCES = ("buy", "accumulate", "hold", "avoid", "insufficient")
STANCE_LABEL = {"buy": "Buy", "accumulate": "Accumulate slowly", "hold": "Hold / wait", "avoid": "Avoid",
                "insufficient": "Not enough evidence"}
POSITIVE, NEUTRAL, NEGATIVE = {"buy", "accumulate"}, {"hold", "insufficient"}, {"avoid"}
BLOCKING = ("DO NOT BUY", "INSUFFICIENT EVIDENCE")

# One call, no web search. Input ~6k tokens, output ~3k.
# Room for seven full views: a cut-off answer is an unreadable one.
DEPTHS = {"quick": {"model": "claude-haiku-5-5", "label": "Quick (Haiku)", "max_tokens": 8000},
          "deep": {"model": "claude-sonnet-5-5", "label": "Deep (Sonnet)", "max_tokens": 12000}}
ESTIMATE = {"quick": 0.01, "deep": 0.08}
KEEP = 6


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def _money(v):
    v = _f(v)
    return f"${v:,.2f}" if v is not None else None


def _pct(v, d=0):
    v = _f(v)
    return f"{v * 100:.{d}f}%" if v is not None else None


# ── the dossier: one data pull for every role ──────────────────────────────
def dossier(ticker: str, *, mcff: dict | None, valuation: dict | None, position: dict | None,
            portfolio: dict | None, roadmap: dict | None) -> dict:
    """Facts with ids. Each section is optional; a missing one is named."""
    facts, missing = [], []

    def add(section, label, value, source):
        if value in (None, "", [], {}):
            return
        facts.append({"id": f"F{len(facts) + 1}", "section": section, "label": label,
                      "value": str(value)[:600], "source": source})

    m = mcff or {}
    ev = m.get("evaluation") or {}
    if ev:
        add("mcff", "Company", " · ".join(x for x in (m.get("company"), m.get("sector")) if x), "Fundamentals Engine")
        add("mcff", "M.C.F.F. status", ev.get("status"), "M.C.F.F.")
        add("mcff", "Status reasons", " ".join(ev.get("reasons") or []), "M.C.F.F.")
        for g in ("moat", "ceo", "financials", "future"):
            x = (ev.get("gates") or {}).get(g) or {}
            label = {"moat": "Moat", "ceo": "CEO", "financials": "Financials", "future": "Future"}[g]
            state = "passes" if x.get("passed") is True else "fails" if x.get("passed") is False else "not scored"
            add("mcff", f"{label} gate", f"{x.get('score') if x.get('score') is not None else '—'}/10, {state} "
                f"(needs {x.get('threshold')})", "Your score" if g != "financials" else "SEC filings")
            evid = x.get("evidence")
            if isinstance(evid, list):
                evid = "; ".join(f"{e.get('label')}: {e.get('value')}" for e in evid[:8] if isinstance(e, dict))
            add("mcff", f"{label} evidence", evid, "Your write-up" if g != "financials" else "SEC filings")
            risks = x.get("risks")
            add("mcff", f"{label} risks", "; ".join(risks) if isinstance(risks, list) else risks,
                "Your write-up" if g != "financials" else "SEC filings")
        add("mcff", "Your thesis", (m.get("research") or {}).get("thesis"), "Your write-up")
        v2 = m.get("v2") or {}
        for c in v2.get("checks") or []:
            add("mcff", "Thesis check", f"{c['rule']}: latest year {c['actual_fmt']} "
                f"({'holds' if c['ok'] else 'broken' if c['ok'] is False else 'no data'})", "Your tripwire vs filings")
        for a in v2.get("alerts") or []:
            add("mcff", "Alert", a["text"], "M.C.F.F. 2.0")
    else:
        missing.append("M.C.F.F. research")

    v = valuation or {}
    if v.get("available"):
        add("valuation", "Price", _money(v.get("price")), v.get("price_source") or "Quote")
        add("valuation", "Valuation zone", f"{v.get('zone_label')} — {v.get('headline')}", "Valuation engine")
        add("valuation", "Base fair value", f"{v.get('fair_fmt')} (confidence {v.get('confidence')})", "Valuation engine")
        add("valuation", "Methods", "; ".join(f"{x['label']} {x['value_fmt']}" for x in v.get("methods") or []),
            "Valuation engine")
        for s in v.get("scenarios") or []:
            add("valuation", f"{s['label']} case", f"{s['value_fmt']}, about {_pct(s.get('annual_return'), 1)} a year "
                f"over 5 years ({s['how']})", "Valuation engine (estimate)")
        add("valuation", "Reverse DCF", (v.get("reverse") or {}).get("line"), "Valuation engine")
        add("valuation", "Multiples", "; ".join(f"{x['label']} {x['fmt']}" + (f" (history {x['range_fmt']})" if x.get("range_fmt") else "")
                                                for x in v.get("multiples") or [] if x.get("value") is not None), "Valuation engine")
        add("valuation", "Method note", (v.get("profile") or {}).get("note"), "Valuation engine")
        add("valuation", "Zone change", (v.get("change") or {}).get("line"), "Valuation engine")
    else:
        missing.append("valuation")

    p = position or {}
    if p.get("held"):
        add("portfolio", "Position", f"{p.get('shares'):g} shares worth {_money(p.get('value'))}, "
            f"{_pct(p.get('weight'), 1)} of the portfolio", "Your accounts")
    elif position is not None:
        add("portfolio", "Position", "Not held", "Your accounts")
    pf = portfolio or {}
    if pf.get("total"):
        add("portfolio", "Portfolio value", _money(pf.get("total")), "Your accounts")
        add("portfolio", "Largest holdings", ", ".join(f"{t} {_pct(w, 0)}" for t, w in (pf.get("top") or [])[:6]), "Your accounts")
        add("portfolio", "Cash", _money(pf.get("cash")), "Your accounts")
    else:
        missing.append("portfolio")
    r = roadmap or {}
    if r.get("goal"):
        add("plan", "Roadmap goal", f"{_money(r.get('goal'))}, planning on {r.get('return_pct')}% a year", "Millionaire Roadmap")
        add("plan", "Planned contributions", f"{_money(r.get('annual_contribution'))} a year ({r.get('frequency') or '—'})",
            "Millionaire Roadmap")
    else:
        missing.append("Millionaire Roadmap")
    return {"ticker": ticker, "facts": facts, "missing": missing,
            "sections": sorted({f["section"] for f in facts})}


def prompt(d: dict) -> str:
    lines = "\n".join(f"[{f['id']}] ({f['section']}) {f['label']}: {f['value']}  — {f['source']}" for f in d["facts"])
    roles = "\n".join(f"- {k} ({label}): {brief}" for k, label, brief in ROLES)
    return f"""You are the investment committee for one individual investor, reviewing {d['ticker']}.
Seven analysts each give their own view. They read the same dossier below and nothing else.

DOSSIER (cite facts by id, e.g. [F3]):
{lines or 'empty'}
Not available: {', '.join(d['missing']) or 'nothing'}.

ANALYSTS:
{roles}

Rules:
- Use only the dossier. Every claim that depends on a number or a fact cites its id. If something is not in the
  dossier, say it is not known — do not fill it from memory.
- Each analyst argues from their own role. Disagree when the facts point different ways; do not converge for harmony.
- stance is one of: buy, accumulate, hold, avoid, insufficient. Use "insufficient" when the dossier cannot support a view.
- Recommend buy or accumulate only with BUY ZONE status, which requires all four M.C.F.F. gates and a verified intrinsic entry;
  they may say what would need to change.
- What the investor paid is not in the dossier and must not be used.
- Plain English for a non-professional. Short sentences.

Record the views with submit_committee."""


ROLE_SCHEMA = {"type": "object", "properties": {
    "stance": {"type": "string", "enum": list(STANCES)},
    "conviction": {"type": "integer", "description": "1 (weak) to 5 (strong)"},
    "headline": {"type": "string", "description": "one sentence"},
    "points": {"type": "array", "items": {"type": "string"}, "description": "2-4 short points, each citing fact ids"},
    "would_change_mind": {"type": "string", "description": "one sentence: what evidence would flip this view"},
    "cites": {"type": "array", "items": {"type": "string"}, "description": "fact ids used"}},
    "required": ["stance", "conviction", "headline", "points", "would_change_mind", "cites"]}
TOOL = {"name": "submit_committee", "description": "Record each analyst's view.",
        "input_schema": {"type": "object", "properties": {
            **{k: ROLE_SCHEMA for k in ROLE_KEYS},
            "open_questions": {"type": "array", "items": {"type": "string"},
                               "description": "2-4 questions the dossier could not answer"}},
            "required": list(ROLE_KEYS)}}


# ── reading the answer ─────────────────────────────────────────────────────
STANCE_ALIASES = {"strong buy": "buy", "buy now": "buy", "accumulate slowly": "accumulate", "add": "accumulate",
                  "hold / wait": "hold", "hold/wait": "hold", "wait": "hold", "neutral": "hold", "sell": "avoid",
                  "pass": "avoid", "not enough evidence": "insufficient", "insufficient evidence": "insufficient",
                  "insufficient_evidence": "insufficient"}
_ROLE_BY_NAME = {**{k: k for k in ROLE_KEYS}, **{v.lower(): k for k, v in ROLE_LABEL.items()},
                 "skeptic": "bear", "bear case": "bear", "risk": "risk", "planner": "planner", "quality": "quality",
                 "financial": "financials", "valuation": "valuation", "growth": "growth"}


def _as_dict(x):
    """A view may arrive as an object or, from newer models, as that object
    serialised into a string."""
    if isinstance(x, str):
        try:
            x = json.loads(x)
        except ValueError:
            return None
    return x if isinstance(x, dict) else None


def normalise(raw) -> dict:
    """Accept the shapes models actually send: roles at the top level, under
    a wrapper ("views", "analysts", "committee"), as a list of objects with a
    role field, as JSON strings, or with display names for keys."""
    raw = _as_dict(raw) or {}
    for wrap in ("views", "analysts", "committee", "submit_committee"):
        inner = raw.get(wrap)
        if isinstance(inner, str):
            inner = _as_dict(inner) or inner
        if isinstance(inner, list):
            inner = {str((_as_dict(v) or {}).get("role") or (_as_dict(v) or {}).get("analyst") or ""): v for v in inner}
        if isinstance(inner, dict) and not any(k in raw for k in ROLE_KEYS):
            raw = {**inner, "open_questions": raw.get("open_questions") or inner.get("open_questions")}
            break
    out = {}
    for key, val in raw.items():
        k = _ROLE_BY_NAME.get(str(key).strip().lower().replace("_", " ")) or _ROLE_BY_NAME.get(str(key).strip().lower())
        if k and k not in out:
            v = _as_dict(val)
            if v is not None:
                st = str(v.get("stance") or "").strip().lower()
                v = {**v, "stance": st if st in STANCES else STANCE_ALIASES.get(st, st)}
            out[k] = v
    oq = raw.get("open_questions")
    if isinstance(oq, str):
        oq = _as_dict(oq) or [oq]
    out["open_questions"] = oq if isinstance(oq, list) else []
    return out


def clean(raw: dict | None, d: dict) -> dict:
    """Validate the model's views against the dossier; never trust the shape."""
    ids = {f["id"] for f in d["facts"]}
    views, dropped = {}, 0
    raw = normalise(raw)
    for k in ROLE_KEYS:
        x = raw.get(k)
        if not isinstance(x, dict) or x.get("stance") not in STANCES:
            views[k] = None
            continue
        raw_cites = x.get("cites") or []
        raw_cites = raw_cites.replace(",", " ").split() if isinstance(raw_cites, str) else raw_cites
        cites = [str(c).strip("[], ") for c in raw_cites if isinstance(c, (str, int))]
        good = [c for c in dict.fromkeys(cites) if c in ids]
        dropped += len(set(cites)) - len(good)
        try:
            conv = max(1, min(5, int(x.get("conviction"))))
        except (TypeError, ValueError):
            conv = 1
        pts = x.get("points") or []
        pts = [pts] if isinstance(pts, str) else pts
        pts = [str(p)[:400] for p in pts if str(p).strip()][:5]
        views[k] = {"role": k, "label": ROLE_LABEL[k], "stance": x["stance"], "stance_label": STANCE_LABEL[x["stance"]],
                    "conviction": conv, "headline": str(x.get("headline") or "")[:300], "points": pts,
                    "would_change_mind": str(x.get("would_change_mind") or "")[:300], "cites": good,
                    "uncited": not good}
    qs = [str(q)[:300] for q in (raw.get("open_questions") or []) if str(q).strip()][:5]
    return {"views": views, "open_questions": qs, "dropped_cites": dropped}


def side(stance):
    return "for" if stance in POSITIVE else "against" if stance in NEGATIVE else "wait"


def outcome(views: dict, mcff_status: str | None) -> dict:
    """Show the split. Never average it."""
    got = [v for v in views.values() if v]
    tally = Counter(v["stance"] for v in got)
    sides = Counter(side(v["stance"]) for v in got)
    pairs = []
    fors = [v for v in got if side(v["stance"]) == "for"]
    againsts = [v for v in got if side(v["stance"]) == "against"]
    for a in sorted(fors, key=lambda v: -v["conviction"])[:2]:
        for b in sorted(againsts, key=lambda v: -v["conviction"])[:2]:
            pairs.append({"for": a["role"], "against": b["role"],
                          "line": f"{a['label']}: {a['headline']} — {b['label']}: {b['headline']}"})
    if not got:
        shape = "No views"
    elif len(sides) == 1:
        shape = {"for": "United for", "against": "United against", "wait": "United: wait"}[next(iter(sides))]
    elif sides["for"] and sides["against"]:
        shape = "Split"
    else:
        shape = "Leaning " + ("for" if sides["for"] else "against" if sides["against"] else "wait")
    blocked = mcff_status != "BUY ZONE"
    if blocked:
        gate = (f"M.C.F.F. says {mcff_status}. The committee cannot override it: whatever the votes, "
                "this is not a buy until the gates pass with evidence.")
    elif mcff_status:
        gate = f"M.C.F.F. says {mcff_status}. The votes below are opinions on top of that rule, not a replacement for it."
    else:
        gate = "No M.C.F.F. status — research the four gates before acting on any vote."
    line = (f"{shape}: {sides['for']} for, {sides['wait']} wait, {sides['against']} against."
            if got else "The committee returned no readable views.")
    return {"shape": shape, "line": line, "tally": dict(tally), "sides": dict(sides),
            "clashes": pairs[:4], "blocked": blocked, "gate": gate, "mcff_status": mcff_status,
            "missing_roles": [ROLE_LABEL[k] for k, v in views.items() if not v]}


def session(raw: dict | None, d: dict, mcff_status: str | None, *, model: str, cost: float, at: str,
            depth: str) -> dict:
    c = clean(raw, d)
    # The hard rule, enforced after the model: a blocked company can't carry a buy vote.
    if mcff_status != "BUY ZONE":
        for v in c["views"].values():
            if v and v["stance"] in POSITIVE:
                v["overruled"] = True
                v["stance_note"] = f"Voted {v['stance_label'].lower()}; overruled by the M.C.F.F. rule."
                v["stance"], v["stance_label"] = "hold", STANCE_LABEL["hold"]
    return {"ok": True, "ticker": d["ticker"], "at": at, "model": model, "depth": depth, "cost": round(cost, 4),
            "views": [c["views"][k] for k in ROLE_KEYS if c["views"][k]], "outcome": outcome(c["views"], mcff_status),
            "open_questions": c["open_questions"], "dropped_cites": c["dropped_cites"],
            "facts": d["facts"], "missing": d["missing"]}


COMPACT = ("\n\nKeep it tight: each analyst gives a headline and exactly two points of under 25 words, "
           "and each value in submit_committee is a JSON object, not a string.")


def call(client, model: str, d: dict, max_tokens: int = 4000, *, compact: bool = False):
    """One request: the views come back as a forced tool call's JSON."""
    import mcff_research
    return mcff_research.tool_call(
        client, model, "You run a disciplined investment committee. You never invent data, and you let analysts disagree.",
        prompt(d) + (COMPACT if compact else ""), TOOL, max_tokens=max_tokens)


def readable(raw, d) -> bool:
    return any(clean(raw, d)["views"].values())


def to_json(x) -> str:
    return json.dumps(x, allow_nan=False, default=str)
