"""M.C.F.F. research run: the AI does what an analyst would, then grades.

One call per company, with web search, covering Moat, CEO and Future:

  1. Start from the app's verified filing facts and its data drafts.
  2. Search the company's own latest earnings release / 10-K / proxy for
     what the filings alone can't show: one-time charges behind a margin
     dip, segment mix, insider ownership, guidance, export or competition
     risks.
  3. Reconcile: note where two of the app's figures are different periods
     (last 12 months vs fiscal year) rather than different facts.
  4. Grade each gate 0-10 with evidence, risks, what to check, and the
     web sources it actually used (URLs come from the search results, not
     from the model's text).

Drafts still need the investor's Confirm before they count.
"""
from __future__ import annotations

import json
import re

GATES = ("moat", "ceo", "future")
MAX_SEARCHES = 5

SYSTEM = ("You are a careful equity research analyst writing for an individual investor. "
          "Prefer the company's own filings and earnings releases and reputable financial press. "
          "Never invent figures, dates or quotes. If a fact is not in the app's data or a source "
          "you found, say it is unverified.")


def prompt(ticker: str, m: dict, labels: dict, prompts: dict) -> str:
    fin = ((m.get("evaluation") or {}).get("gates") or {}).get("financials") or {}
    facts = [f"- {e['label']}: {e['value']}" for e in fin.get("evidence") or []][:22]
    drafts = []
    for g in GATES:
        d = (m.get("drafts") or {}).get(g) or {}
        if d.get("available"):
            drafts.append(f"{labels[g]} data draft {d['score']}/10:\n" +
                          "\n".join(f"  - {x['text']}" for x in d.get("signals") or []))
    return f"""Company: {m.get('company') or ticker} ({ticker}). Sector: {m.get('sector') or 'unknown'}.

APP DATA (SEC filings via the Fundamentals Engine; some rows are last-12-months, some fiscal-year):
{chr(10).join(facts) or '- none'}

APP DATA DRAFTS (numbers only):
{chr(10).join(drafts) or '- none'}

TASK
Use web search (at most {MAX_SEARCHES} searches) for the company's latest earnings release, 10-K and proxy.
Then grade three gates:
- moat: {prompts['moat']}
- ceo: {prompts['ceo']}
- future: {prompts['future']}

Rules:
- Start from the data drafts; move a score more than 2 points only with a stated reason.
- Explain one-time items (write-downs, export charges, litigation) instead of treating them as trends.
- If two app figures disagree only because one is last-12-months and one is fiscal-year, say so in "notes".
- Every sentence that is not from the app data or a source you found ends with "(unverified)".

Reply with JSON only:
{{"moat": {{"score": 0-10, "evidence": "3-5 sentences", "risks": "2-3 sentences", "confidence": "low|medium|high", "check": ["...", "..."]}},
  "ceo": {{...same keys...}},
  "future": {{...same keys...}},
  "notes": ["data reconciliation or one-time items, short"]}}"""


def _sources(content) -> list[dict]:
    out, seen = [], set()
    for b in content or []:
        if getattr(b, "type", "") != "web_search_tool_result":
            continue
        items = getattr(b, "content", None) or []
        if not isinstance(items, list):
            continue
        for it in items:
            url = getattr(it, "url", None) or (it.get("url") if isinstance(it, dict) else None)
            title = getattr(it, "title", None) or (it.get("title") if isinstance(it, dict) else None)
            if url and url not in seen:
                seen.add(url)
                out.append({"label": str(title or url)[:120], "url": str(url)[:500]})
    return out[:8]


def _gate(raw, valid_conf) -> dict | None:
    if not isinstance(raw, dict):
        return None
    try:
        score = round(max(0.0, min(10.0, float(raw.get("score")))) * 2) / 2
    except (TypeError, ValueError):
        return None
    check = raw.get("check") if isinstance(raw.get("check"), list) else []
    conf = raw.get("confidence") if raw.get("confidence") in valid_conf else "low"
    return {"score": score, "evidence": str(raw.get("evidence") or "")[:3000],
            "risks": str(raw.get("risks") or "")[:1500], "confidence": conf,
            "check": [str(c)[:300] for c in check][:4]}


def parse(content, valid_conf=("low", "medium", "high")) -> dict:
    text = "".join(getattr(b, "text", "") or "" for b in content or [] if getattr(b, "type", "text") == "text")
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return {"ok": False, "error": "The AI answered in a form the app could not read."}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {"ok": False, "error": "The AI answer would not parse."}
    sources = _sources(content)
    gates = {}
    for g in GATES:
        d = _gate(data.get(g), valid_conf)
        if d:
            d["sources"] = sources
            gates[g] = d
    notes = [str(n)[:300] for n in data.get("notes") or [] if n][:5] if isinstance(data.get("notes"), list) else []
    return {"ok": bool(gates), "drafts": gates, "notes": notes, "sources": sources,
            "error": None if gates else "The AI returned no usable grades."}


def run(client, model: str, ticker: str, m: dict, labels: dict, prompts: dict) -> dict:
    resp = client.messages.create(
        model=model, max_tokens=2500, system=SYSTEM,
        tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_SEARCHES}],
        messages=[{"role": "user", "content": prompt(ticker, m, labels, prompts)}])
    return parse(resp.content)
