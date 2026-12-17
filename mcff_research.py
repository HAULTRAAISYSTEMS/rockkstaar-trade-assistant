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
import logging
import re

logger = logging.getLogger(__name__)

GATES = ("moat", "ceo", "future")
MAX_SEARCHES = 3

# Cost. Web search pulls whole pages into the model's input, so searches
# and the model's input price drive the bill. "quick" (the default) uses
# Haiku and two targeted searches; "deep" uses Sonnet and three.
DEPTHS = {
    "quick": {"model": "claude-haiku-5-5", "searches": 2, "label": "Quick (Haiku)"},
    "deep": {"model": "claude-sonnet-5-5", "searches": 3, "label": "Deep (Sonnet)"},
}
# USD per million tokens (input, output); Haiku's rate is for prompts up to
# 100k tokens, which these runs stay under.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.0, 10.0),
          "claude-sonnet-4-6": (3.0, 15.0)}
SEARCH_PRICE = 0.01
ESTIMATE = {"quick": 0.03, "deep": 0.20}


def cost(model: str, usage) -> float:
    """Dollars for one response, from its usage block."""
    if usage is None:
        return 0.0
    get = (lambda k: getattr(usage, k, None)) if not isinstance(usage, dict) else usage.get
    pin, pout = PRICES.get(model, (3.0, 15.0))
    tokens_in = sum(int(get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    tokens_out = int(get("output_tokens") or 0)
    stu = get("server_tool_use")
    searches = 0
    if stu is not None:
        searches = int((stu.get("web_search_requests") if isinstance(stu, dict) else getattr(stu, "web_search_requests", 0)) or 0)
    return round(tokens_in / 1e6 * pin + tokens_out / 1e6 * pout + searches * SEARCH_PRICE, 4)

SYSTEM = ("You are a careful equity research analyst writing for an individual investor. "
          "Prefer the company's own filings and earnings releases and reputable financial press. "
          "Never invent figures, dates or quotes. If a fact is not in the app's data or a source "
          "you found, say it is unverified.")


def prompt(ticker: str, m: dict, labels: dict, prompts: dict, searches: int = MAX_SEARCHES) -> str:
    fin = ((m.get("evaluation") or {}).get("gates") or {}).get("financials") or {}
    facts = []
    for e in (fin.get("evidence") or [])[:40]:
        meta = e.get("metadata") or {}
        facts.append(f"- {e.get('key') or e.get('label')}: {e.get('value')} | "
                     f"period {meta.get('period_end') or 'unknown'} | "
                     f"basis {meta.get('accounting_basis') or 'unknown'} | "
                     f"status {e.get('status') or 'unknown'} | refs {meta.get('input_refs') or []}")
    drafts = []
    for g in GATES:
        d = (m.get("drafts") or {}).get(g) or {}
        if d.get("available"):
            drafts.append(f"{labels[g]} data draft {d['score']}/10:\n" +
                          "\n".join(f"  - {x['text']}" for x in d.get("signals") or []))
    import business_type as _bt
    btype = fin.get("business_type") or "standard"
    rubric = fin.get("industry_rubric") or {}
    kind = (f"\nIndustry rubric: {rubric.get('label') or btype}; version {rubric.get('version') or 'legacy'}. "
            f"Required metrics: {rubric.get('required') or []}. Missing: {rubric.get('missing_required') or []}. "
            f"Unverified: {rubric.get('unverified_required') or []}.\n")
    return f"""Company: {m.get('company') or ticker} ({ticker}). Sector: {m.get('sector') or 'unknown'}.{kind}

APP DATA (SEC filings via the Fundamentals Engine; some rows are last-12-months, some fiscal-year):
{chr(10).join(facts) or '- none'}

APP DATA DRAFTS (numbers only):
{chr(10).join(drafts) or '- none'}

TASK
Use web search sparingly (at most {searches} searches). The app data above already covers the financials, so
search first for the company's latest quarterly earnings release, and only if needed for its proxy statement
(insider ownership, pay) or the 10-K risk factors.
Then grade three gates:
- moat: {prompts['moat']}
- ceo: {prompts['ceo']}
- future: {prompts['future']}

Rules:
- Historical ratios are context only. Independently justify the moat, CEO and future drafts.
- Cite specific filing or research evidence for each claim, including source date and what would invalidate the thesis.
- For CEO, distinguish named leadership, ownership disclosures, allocation record and incentives from financial proxies.
- For Future, discuss base, upside and downside demand scenarios and concrete disruption risks.
- Missing or conflicting metrics cannot support a positive conclusion. Never promote a draft to confirmed.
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


_PLACEHOLDER = re.compile(r"\b(placeholder|not (been )?researched|no [\w-]+ notes|not assessed|"
                          r"insufficient information|no information (was )?provided|cannot (be )?assess)", re.I)


def _gate(raw, valid_conf) -> dict | None:
    """One gate's grade, or None when there is no real grade: missing score,
    or a stand-in the model wrote because it had nothing on this gate
    ("placeholder", "not researched") — that is not a 0/10."""
    if not isinstance(raw, dict):
        return None
    if _PLACEHOLDER.search(prose(raw.get("evidence"))) or _PLACEHOLDER.search(prose(raw.get("risks"))) and not prose(raw.get("evidence")):
        return None
    try:
        score = round(max(0.0, min(10.0, float(raw.get("score")))) * 2) / 2
    except (TypeError, ValueError):
        return None
    check = raw.get("check") if isinstance(raw.get("check"), list) else []
    conf = raw.get("confidence") if raw.get("confidence") in valid_conf else "low"
    return {"score": score, "evidence": prose(raw.get("evidence"))[:3000],
            "risks": prose(raw.get("risks"))[:1500], "confidence": conf,
            "check": [str(c)[:300] for c in check][:4]}


def prose(v) -> str:
    """Model text as plain sentences: a JSON list of sentences becomes one
    paragraph instead of showing as ['…', '…']."""
    if isinstance(v, (list, tuple)):
        return " ".join(str(x).strip() for x in v if str(x).strip())
    return str(v or "").strip()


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


def _text(content) -> str:
    return "".join(getattr(b, "text", "") or "" for b in content or [] if getattr(b, "type", "text") == "text")


GATE_SCHEMA = {"type": "object", "properties": {
    "score": {"type": "number", "description": "0-10"},
    "evidence": {"type": "string", "description": "3-5 short sentences"},
    "risks": {"type": "string", "description": "2-3 short sentences"},
    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    "check": {"type": "array", "items": {"type": "string"}, "description": "2-3 things to verify and where"}},
    "required": ["score", "evidence", "risks", "confidence"]}


def submit(client, model: str, system: str, text: str, gates, max_tokens: int = 1800, require: bool = True):
    """Ask for grades through a required tool call: the answer comes back as
    the tool's JSON input, so it is always machine-readable (no prose, no
    code fences). Returns (data dict or None, response)."""
    props = {g: GATE_SCHEMA for g in gates}
    props["notes"] = {"type": "array", "items": {"type": "string"}}
    tool = {"name": "submit_grades", "description": "Record the grades.",
            "input_schema": {"type": "object", "properties": props, "required": list(gates) if require else []}}
    return tool_call(client, model, system, text, tool, max_tokens=max_tokens)


def tool_call(client, model: str, system: str, text: str, tool: dict, max_tokens: int = 1800):
    """Get one tool's JSON input back. Forces the tool where the model allows
    it; newer models reject a forced tool_choice ("type tool and any are not
    supported for this model"), so then the tool is offered with auto choice
    and a plain instruction, and a JSON object written as text is accepted too.
    Returns (dict or None, last response)."""
    name = tool["name"]
    msgs = [{"role": "user", "content": text}]
    try:
        resp = client.messages.create(model=model, max_tokens=max_tokens, system=system, tools=[tool],
                                      tool_choice={"type": "tool", "name": name}, messages=msgs)
    except Exception as exc:
        if "tool_choice" not in str(exc):
            raise
        msgs = [{"role": "user", "content": text + f"\n\nAnswer only by calling the {name} tool once."}]
        resp = client.messages.create(model=model, max_tokens=max_tokens, system=system, tools=[tool],
                                      tool_choice={"type": "auto"}, messages=msgs)
    for b in resp.content or []:
        if getattr(b, "type", "") == "tool_use" and isinstance(getattr(b, "input", None), dict):
            return b.input, resp
    written = _text(resp.content or [])
    start, end = written.find("{"), written.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(written[start:end + 1])
            if isinstance(data, dict):
                return data, resp
        except ValueError:
            pass
    return None, resp


def run(client, model: str, ticker: str, m: dict, labels: dict, prompts: dict,
        searches: int = MAX_SEARCHES) -> dict:
    """One research run. Smaller models sometimes stop between searches
    (stop_reason "pause_turn"), run out of room, or answer in prose instead
    of JSON; each case is handled instead of failing the whole run:
      - pause_turn: the turn is continued (up to twice),
      - no readable JSON: one cheap follow-up turns the research it wrote
        into JSON through a required tool call (see submit)."""
    user = {"role": "user", "content": prompt(ticker, m, labels, prompts, searches)}
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": searches}]
    resp = client.messages.create(model=model, max_tokens=3000, system=SYSTEM, tools=tools, messages=[user])
    content = list(resp.content or [])
    spent = cost(model, getattr(resp, "usage", None))
    for _ in range(2):
        if getattr(resp, "stop_reason", None) != "pause_turn":
            break
        resp = client.messages.create(model=model, max_tokens=3000, system=SYSTEM, tools=tools,
                                      messages=[user, {"role": "assistant", "content": content}])
        content += list(resp.content or [])
        spent += cost(model, getattr(resp, "usage", None))
    out = parse(content)
    if not out.get("ok"):
        written = _text(content).strip()
        logger.warning("mcff research %s: %s (stop=%s) text=%r", ticker, out.get("error"),
                       getattr(resp, "stop_reason", None), written[:300])
        if written:
            data, fix = submit(client, model, SYSTEM,
                               f"Here are research notes on {ticker}:\n\n{written[:12000]}\n\n"
                               "Record the moat, CEO and future grades from these notes with submit_grades. "
                               "Keep every figure and source as written; do not add facts. Leave out any gate "
                               "the notes do not cover — never write a placeholder grade.", GATES, require=False)
            spent += cost(model, getattr(fix, "usage", None))
            fixed = parse([type("T", (), {"type": "text", "text": json.dumps(data or {})})()])
            if fixed.get("ok"):
                srcs = _sources(content)
                for d in fixed["drafts"].values():
                    d["sources"] = srcs
                fixed["sources"] = srcs
                out = fixed
        else:
            out["error"] = ("The AI search finished without writing an answer"
                            + (f" (it stopped: {resp.stop_reason})" if getattr(resp, "stop_reason", None) else "")
                            + ". Run it again, or try Deep.")
    out["cost"] = round(spent, 4)
    out["model"] = model
    return out
