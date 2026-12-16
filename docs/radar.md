# Tradestaar Radar — small-cap momentum and breaking news

Radar discovers, scores and alerts. It never places, routes or automates an
order; execution stays in Webull. It is kept apart from the long-term research,
M.C.F.F., portfolio and valuation systems (its own `radar_*` tables, alert kind
and pages).

## What runs where

All of it runs in the one background-leader process on the web server, so it
keeps working whether or not anyone has the Radar page open. Browser and phone
push reach the user when the page is closed (if they enabled push).

| Piece | Module | Source | Refresh |
|---|---|---|---|
| Whole-market quotes | `radar.py` | Schwab Market Data (existing OAuth) | listed universe every ~90 s, movers every 10 s |
| Mover stream | `market_depth.py` | Schwab streamer (existing) | tick-by-tick for up to 150 movers |
| Breaking news | `radar_news.py` | Benzinga via Alpaca News WebSocket (existing keys) | real time; REST backfill on reconnect |
| Halts / resumptions | `radar.py` | Nasdaq Trader halt RSS | every 15 s |
| Float | `radar_data.py` | Yahoo float (unofficial) + SEC cover-page shares outstanding | 24 h cache, candidates only |
| Same-time-of-day volume | `radar_data.py` | Alpaca 5-minute bars, last 10 sessions (consolidated tape, 15-min delayed on the free plan — fine for history) | once per day per candidate |
| Dilution / risk | `radar_risk.py` | SEC filing index, 424B5 text, XBRL facts, latest 10-K/10-Q, news stream, quote data | 6 h cache, opened from the side panel |
| Alert results | `radar_alerts.py` | Radar's own observed prices | 15 s while an alert is under an hour old |

## Scoring rules (what the page shows)

* Five pillars, always out of 5: price, gain, relative volume, float, catalyst.
  Unknown never counts as a pass. Price + gain + volume passing with float or
  news still unknown is a *partial* match.
* Float passes on a float figure under the limit, or on shares outstanding under
  the limit (float can't exceed it). Otherwise float stays unknown.
* Relative volume: same time of day over the last 10 sessions (premarket
  included) when available, else the 10-day average scaled by a typical
  intraday volume curve. Closed days use the last complete session.
* Spreads carry a state: ok / wide / unreliable / extended hours / market closed
  / stale quote. Only current regular-session spreads count as tradable.
* Catalyst score 0–100 = category + deal size vs. company (only when known) +
  freshness + float. It measures the strength of the news; it is **not** a
  probability that the price rises. Recycled stories and commentary are capped.

Three scanners (defaults; every threshold is editable and saved per user):

| | Price | Gain | Rel. vol | Float | News |
|---|---|---|---|---|---|
| Early Detection | $2–$20 | 2% | 2x | < 20M | 24 h |
| Developing Momentum | $2–$20 | 5% | 3x | < 20M | 24 h |
| Five-Pillar Momentum | $2–$20 | 10% | 5x | < 20M | 24 h |

Early-momentum rules (experimental, not trading signals): +2% in ~60 s, +3% in
~2 min, high-of-day break, premarket-high break, volume surge, halt-up and
resumption after a halt.

## Environment variables

Already present (no change needed): `SCHWAB_CLIENT_ID`, `SCHWAB_CLIENT_SECRET`,
`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `ANTHROPIC_API_KEY`, `FMP_API_KEY`,
`FINNHUB_API_KEY`, web-push keys.

New, all optional:

| Variable | Default | Effect |
|---|---|---|
| `RADAR_AI_ENABLED` | off | `1` turns on the background AI review of stories scoring 40+. Adds Anthropic usage cost. |
| `RADAR_AI_MAX_PER_HOUR` | 20 | Cap on AI reviews per hour. |
| `RADAR_AI_MODEL` | `ANTHROPIC_NEWS_MODEL` | Model for the AI review. |
| `RADAR_SLIPPAGE_PCT` | 0.25 | Slippage per round trip used in simulated alert results (on top of the spread). |
| `RADAR_DIR` | `/tmp/radar` | Where the shared scan snapshot and stream status live. |

## When quotes are interrupted

If Schwab stops returning usable batches during a trading session, Radar
clears its momentum history and retries the primary feed every 10 seconds,
subject to provider backoff. During the interruption it requests up to 600
rotating symbols plus recent news names and movers via existing Alpaca
snapshots. The shared quote service also covers a smaller priority list.
These requests use existing provider quotas. Premarket coverage can be thin.

Backup prices require a trade timestamp within 120 seconds and a positive
comparison close. The coverage count reflects available prices. Volume,
spread and momentum alerts stay unavailable until the primary scan recovers.
If neither feed supplies a current price, Radar shows the outage and retries.

Breaking news remains readable without a price unless the user selects
**Only my price range**. **Breaking before the move** requires both a
detection price and a current price, with a move under 2% in either direction.
Without Alpaca credentials, the news stream reports that it is unconfigured.

No new Python dependencies (`simple-websocket` comes with `flask-sock`,
`yfinance` was already installed).

## Known limits on the current (free) data

* Benzinga through Alpaca is a subset of Benzinga's newswire, not the full
  Benzinga Pro feed or every press-release wire.
* Whole-market quotes are polled (~90 s for the full market); only movers are
  streamed. A stock that starts moving from a standstill is seen within the
  next pass, or at once if news on it arrives first.
* VWAP reclaim and buy/sell-side (aggressor) activity are not detected: Schwab
  quotes carry neither and free Alpaca bars are 15 minutes delayed.
* Float from Yahoo is unofficial and can lag. SEC shares outstanding is
  official but is total shares, not float.
* The price "when news was published" is shown only when Radar saw the story
  within two minutes of publication; otherwise the detection price is shown
  and labelled as such.

## Data-provider options (prices checked December 2026; verify before buying)

| Setup | Adds | Monthly | What improves |
|---|---|---|---|
| Lowest cost (current) | nothing | $0 new | Everything above, with the limits listed |
| Recommended | FMP Starter (personal) | $29 | Official float for all US stocks; 300 calls/min |
| Recommended + | Alpaca Algo Trader Plus | +$99 | Real-time consolidated trades/quotes/1-min bars over WebSocket, unlimited symbols: real-time VWAP, true time-of-day volume, faster whole-market detection |
| Premium | Massive (formerly Polygon) Stocks Advanced | $199 | Full-market real-time WebSocket and whole-market snapshots; 20+ years of history for backtests |
| Premium news | Benzinga newsfeed API (direct) | by quote | Full Benzinga newsfeed, faster than the Alpaca subset |

All individual plans above are personal-use licences. Showing the data to other
paying users requires the providers' business plans.

Nothing is purchased or enabled without the owner's approval.
