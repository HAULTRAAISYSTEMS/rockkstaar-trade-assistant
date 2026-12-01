"""The command centre shows the four things it used to link away for.

Its header advertised Elite News, Earnings, Watchlist and Trade Setup, and all
four were anchors to other pages — a menu wearing the name of a command
centre. These check the sections are assembled from cached data, that one cold
feed leaves a gap rather than an error page, and that nothing here starts a
round trip on page load.
"""
import os
from datetime import datetime

import pytest

os.environ.setdefault("SECRET_KEY", "test-only-not-a-real-key")
os.environ.setdefault("TRADESTAAR_NO_BACKGROUND", "1")

import app as legacy
import web_app


SUMMARY = {
    "market_news": [
        {"ticker": "NVDA", "headline": "Chips rally", "source": "Reuters",
         "time_ago": "2h ago", "url": "https://example.com/a", "impact": "high",
         "why_it_matters": "Momentum names lead the tape."},
        {"ticker": "MARKET", "headline": "Fed minutes land Wednesday",
         "source": "Bloomberg", "impact": "medium"},
    ],
    "economic_events": [
        {"date": "2026-09-11", "date_label": "Sep 11", "time": "8:30 AM ET",
         "event": "Consumer Price Index (CPI)", "impact": "HIGH", "days_away": 6},
        {"date": "2026-10-14", "date_label": "Oct 14", "time": "8:30 AM ET",
         "event": "CPI", "impact": "HIGH", "days_away": 39},
    ],
}


@pytest.fixture
def context(monkeypatch):
    monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: SUMMARY)
    monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
    monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: ["NVDA", "TSLA"])
    monkeypatch.setattr(legacy, "get_stock_data", lambda t: {
        "company_name": f"{t} Inc", "current_price": 100.0,
        "swing_score": 80 if t == "NVDA" else 0,
        "swing_setup_type": "Bull Flag", "swing_confidence": "A"})
    with web_app.app.test_request_context("/opportunity"):
        return legacy._command_center_context()


class TestThisWeek:
    def test_it_shows_what_is_coming(self, context):
        assert context["week"]

    def test_it_stops_at_seven_days(self, context):
        """A landing page is a read, not the whole calendar."""
        assert all((row.get("days_away") or 99) <= 7 for row in context["week"])
        assert not any("Oct 14" == row.get("date_label") for row in context["week"])

    def test_it_is_capped(self, context):
        assert len(context["week"]) <= legacy.COMMAND_WEEK


class TestEliteNews:
    def test_it_shows_stories(self, context):
        assert context["news"]

    def test_a_story_keeps_its_source_and_link(self, context):
        story = context["news"][0]
        assert story["source"] == "Reuters"
        assert story["url"] == "https://example.com/a"

    def test_a_watchlist_name_is_marked(self, context):
        story = next(n for n in context["news"] if n["ticker"] == "NVDA")
        assert story["on_watchlist"] is True

    def test_a_market_wide_story_is_not(self, context):
        story = next(n for n in context["news"] if n["ticker"] == "MARKET")
        assert story["on_watchlist"] is False

    def test_it_carries_why_it_matters(self, context):
        assert context["news"][0]["why"]

    def test_it_is_capped(self, context):
        assert len(context["news"]) <= legacy.COMMAND_NEWS


class TestSetupsAndWatchlist:
    def test_the_watchlist_is_listed(self, context):
        assert [r["ticker"] for r in context["watchlist"]] == ["NVDA", "TSLA"]

    def test_only_scored_names_are_setups(self, context):
        assert [r["ticker"] for r in context["setups"]] == ["NVDA"]

    def test_setups_come_best_first(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {})
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: ["A", "B", "C"])
        scores = {"A": 40, "B": 90, "C": 65}
        monkeypatch.setattr(legacy, "get_stock_data",
                            lambda t: {"swing_score": scores[t]})
        with web_app.app.test_request_context("/opportunity"):
            setups = legacy._command_center_context()["setups"]
        assert [r["ticker"] for r in setups] == ["B", "C", "A"]


class TestOneColdFeedIsAGapNotAnErrorPage:
    def _blow_up(self, *a, **k):
        raise RuntimeError("feed unavailable")

    def test_a_failing_intel_feed_still_renders_the_rest(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", self._blow_up)
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: ["NVDA"])
        monkeypatch.setattr(legacy, "get_stock_data", lambda t: {"swing_score": 70})
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert context["news"] == [] and context["week"] == []
        assert context["watchlist"]

    def test_a_failing_watchlist_still_renders_the_news(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: SUMMARY)
        monkeypatch.setattr(legacy, "get_active_wl_id", self._blow_up)
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert context["news"]
        assert context["watchlist"] == []

    def test_everything_failing_still_returns_the_shape(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", self._blow_up)
        monkeypatch.setattr(legacy, "get_active_wl_id", self._blow_up)
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert set(context) == {"week", "news", "setups", "watchlist",
                                "watchlist_name", "pulse", "next_up", "next_macro", "story",
                                "story_note", "sector_map",
                                "globe_markets", "globe_scores",
                                "news_refreshing", "news_note", "research_digest",
                                "earn_strip"}

    def test_no_watchlist_is_not_an_error(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: SUMMARY)
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert context["watchlist"] == [] and context["setups"] == []


class TestThePage:
    @pytest.fixture
    def client(self):
        c = web_app.app.test_client()
        with c.session_transaction() as sess:
            sess["user_id"] = 1
        return c

    def test_it_renders(self, client):
        assert client.get("/opportunity").status_code == 200

    def test_the_landing_route_is_the_same_page(self, client):
        assert client.get("/").status_code == 200

    @pytest.mark.parametrize("heading", ["This week", "What changed for you",
                                         "Trade setups", "Watchlist"])
    def test_each_section_is_on_the_page(self, client, heading):
        assert heading in client.get("/opportunity").get_data(as_text=True)

    def test_the_briefing_stays_on_the_home_page(self, client):
        assert "ai-brief-card" in client.get("/opportunity").get_data(as_text=True)

    def test_the_deep_macro_panels_moved_off_the_home_page(self, client):
        """Worth having, not worth scrolling past every morning."""
        html = client.get("/opportunity").get_data(as_text=True)
        assert "liq-card-flow" not in html
        assert "liq-card-scanner" not in html
        assert "liq-card-opp-alerts" not in html

    def test_they_are_all_on_the_macro_page(self, client):
        html = client.get("/macro").get_data(as_text=True)
        assert "MARKET RISK METER" in html.upper()
        assert "MONEY FLOW" in html.upper()
        assert "liq-card-scanner" in html

    def test_the_home_page_keeps_their_headline(self, client):
        """Nothing is lost — the liquidity score and the sector rotation come
        up into the pulse strip, with a way through to the detail."""
        html = client.get("/opportunity").get_data(as_text=True)
        assert "Liquidity" in html
        assert "/macro" in html

    def test_nothing_leaked_an_unrendered_expression(self, client):
        html = client.get("/opportunity").get_data(as_text=True)
        assert "{{" not in html and "{%" not in html

    def test_the_four_link_pills_are_gone(self):
        page = open("templates/liquidity.html").read()
        assert "liq-command-strip" not in page

    def test_every_class_the_sections_use_is_styled(self):
        page = rendered()
        for name in ("cc-hero", "cc-eyebrow", "cc-dot", "cc-title",
                     "cc-pulse", "cc-pulse-cell", "cc-pulse-k", "cc-pulse-v",
                     "cc-pulse-next", "cc-split", "cc-trio",
                     "cc-card", "cc-head", "cc-empty", "cc-week",
                     "cc-week-row", "cc-when", "cc-what", "cc-impact",
                     "cc-story-glow", "cc-story-badges", "cc-chip",
                     "cc-story-headline", "cc-story-bullets", "cc-story-perms",
                     "cc-news", "cc-news-row", "cc-sym", "cc-tag",
                     "cc-headline", "cc-meta", "cc-why", "cc-rows", "cc-row",
                     "cc-row-sym", "cc-row-mid", "cc-row-price", "cc-score",
                     "cc-rise"):
            assert f".{name}" in page, name


class TestOneBadTickerDoesNotEmptyTheSection:
    def test_a_ticker_that_cannot_be_read_costs_only_its_own_row(self, monkeypatch):
        """It used to cost the whole watchlist, and the setups built from it."""
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {})
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: ["OK", "BAD", "FINE"])

        def _lookup(ticker):
            if ticker == "BAD":
                raise RuntimeError("row unreadable")
            return {"company_name": f"{ticker} Inc", "swing_score": 50}

        monkeypatch.setattr(legacy, "get_stock_data", _lookup)
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert [r["ticker"] for r in context["watchlist"]] == ["OK", "BAD", "FINE"]
        assert [r["ticker"] for r in context["setups"]] == ["OK", "FINE"]

    def test_the_unreadable_row_is_blank_rather_than_invented(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {})
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: ["BAD"])
        monkeypatch.setattr(legacy, "get_stock_data",
                            lambda t: (_ for _ in ()).throw(RuntimeError("x")))
        with web_app.app.test_request_context("/opportunity"):
            row = legacy._command_center_context()["watchlist"][0]
        assert row["ticker"] == "BAD" and row["price"] is None and row["setup"] == ""


class TestWhichWatchlistIsShown:
    """The reader has nine lists and several are automatic buckets that sit
    empty. Defaulting to the first one showed "no tickers" to someone with
    twenty-two names in another list."""

    LISTS = [
        {"id": 1, "name": "A+ Ready"},
        {"id": 2, "name": "Setups Forming"},
        {"id": 3, "name": "Buy & Hold"},
    ]

    def _wire(self, monkeypatch, active, contents):
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: active)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: self.LISTS)
        monkeypatch.setattr(legacy, "get_watchlist_stocks",
                            lambda wl: contents.get(wl, []))

    def test_the_active_list_wins_when_it_has_names(self, monkeypatch):
        self._wire(monkeypatch, 1, {1: ["NVDA"], 3: ["AAPL", "MSFT"]})
        with web_app.app.test_request_context("/opportunity"):
            tickers, name = legacy._command_watchlist()
        assert tickers == ["NVDA"] and name == "A+ Ready"

    def test_an_empty_active_list_falls_through_to_one_with_names(self, monkeypatch):
        self._wire(monkeypatch, 1, {1: [], 3: ["AAPL", "MSFT"]})
        with web_app.app.test_request_context("/opportunity"):
            tickers, name = legacy._command_watchlist()
        assert tickers == ["AAPL", "MSFT"] and name == "Buy & Hold"

    def test_it_takes_the_first_non_empty_list_predictably(self, monkeypatch):
        self._wire(monkeypatch, 1, {1: [], 2: ["TSLA"], 3: ["AAPL"]})
        with web_app.app.test_request_context("/opportunity"):
            tickers, name = legacy._command_watchlist()
        assert name == "Setups Forming"

    def test_all_lists_empty_reports_nothing_rather_than_guessing(self, monkeypatch):
        self._wire(monkeypatch, 1, {})
        with web_app.app.test_request_context("/opportunity"):
            tickers, name = legacy._command_watchlist()
        assert tickers == [] and name == "A+ Ready"

    def test_no_lists_at_all_is_not_an_error(self, monkeypatch):
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])
        with web_app.app.test_request_context("/opportunity"):
            assert legacy._command_watchlist() == ([], "")

    def test_a_list_that_cannot_be_read_is_skipped_not_fatal(self, monkeypatch):
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: self.LISTS)

        def _stocks(wl):
            if wl == 2:
                raise RuntimeError("unreadable")
            return {1: [], 3: ["AAPL"]}.get(wl, [])

        monkeypatch.setattr(legacy, "get_watchlist_stocks", _stocks)
        with web_app.app.test_request_context("/opportunity"):
            tickers, name = legacy._command_watchlist()
        assert tickers == ["AAPL"] and name == "Buy & Hold"

    def test_the_page_names_the_list_it_settled_on(self, monkeypatch):
        """With nine lists the reader should never have to guess which one."""
        page = open("templates/liquidity.html").read()
        assert "watchlist_name" in page


def rendered(path="/"):
    """What actually reaches the browser.

    The page is composed from several templates now, so reading one file no
    longer tells you what the reader sees.
    """
    client = web_app.app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = 1
    return client.get(path).get_data(as_text=True)


class TestTheLayout:
    """The page opened on a 400px narrative banner and named itself second,
    then ran a column of identical full-width slabs."""

    PAGE = rendered()

    def test_the_title_comes_before_the_market_story(self):
        assert self.PAGE.index("Command Center") < self.PAGE.index("market-story-banner")

    def test_the_header_is_a_band_not_a_card(self):
        assert "<header class=\"elite-hero" in self.PAGE
        assert "liq-hero" not in self.PAGE

    def test_the_pulse_strip_is_above_the_sections(self):
        assert self.PAGE.index("cc-pulse") < self.PAGE.index("Today's read")

    def test_the_story_and_the_week_share_a_row(self):
        assert "cc-split" in self.PAGE

    def test_the_three_lists_share_a_row(self):
        assert "cc-trio" in self.PAGE

    def test_the_market_story_hooks_survived_the_rearrangement(self):
        """The banner is populated by JS; renaming its ids would blank it."""
        # The sentiment/regime chips are gone: the mood dial is the one verdict.
        for hook in ("market-story-banner", "ms-glow", "ms-headline", "ms-bullets",
                     "ms-permissions"):
            assert f'id="{hook}"' in self.PAGE, hook

    def test_the_controls_survived(self):
        # The All / Investing / Trading switch was removed (it changed nothing).
        for hook in ("refreshAll()", 'id="liq-last-updated"'):
            assert hook in self.PAGE, hook

    def test_nothing_loops_except_the_live_dot_and_loading_skeletons(self):
        """A page that keeps moving is harder to read a number off. A pulse on
        the live indicator earns its place; a shimmer on a skeleton stops when
        the data lands. Anything else is decoration competing with the data."""
        import re
        looping = re.findall(r"animation:\s*([a-z-]+)[^;]*infinite", self.PAGE)
        allowed = {"cc-pulse-dot", "brief-shimmer", "elite-pulse", "liq-shimmer"}
        assert set(looping) <= allowed, set(looping) - allowed

    def test_reduced_motion_is_honoured(self):
        assert "prefers-reduced-motion" in self.PAGE

    def test_it_collapses_to_one_column_on_a_phone(self):
        assert "max-width: 900px" in self.PAGE


class TestThePulseStrip:
    @pytest.fixture
    def client(self):
        c = web_app.app.test_client()
        with c.session_transaction() as sess:
            sess["user_id"] = 1
        return c

    def test_it_renders_the_four_tone_setting_numbers(self, client, monkeypatch):
        # Session-specific CLOSE/day labels have separate coverage below.
        monkeypatch.setattr(legacy._mkt, "market_session", lambda: "regular")
        html = client.get("/").get_data(as_text=True)
        # The regime is the "Trend" input under the mood dial now, not its own cell.
        for label in ("Trend", "VIX", "SPY", "QQQ"):
            assert f">{label}<" in html

    def test_the_live_pulse_has_refreshable_hooks_and_vix_freshness(self, client):
        html = client.get("/").get_data(as_text=True)
        for hook in ("cc-regime", "cc-vix", "cc-vix-meta", "cc-spy", "cc-qqq"):
            assert f'id="{hook}"' in html
        assert "Latest available" in html or "As of" in html

    def test_it_counts_down_to_the_next_event(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: SUMMARY)
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert context["next_up"]["title"].startswith("Consumer Price Index")

    def test_it_prefers_a_high_impact_event_to_the_merely_nearest(self, monkeypatch):
        summary = {"economic_events": [
            {"date": "2026-09-06", "date_label": "Sep 6", "time": "9:00 AM ET",
             "event": "Minor print", "impact": "MEDIUM", "days_away": 1},
            {"date": "2026-09-08", "date_label": "Sep 8", "time": "8:30 AM ET",
             "event": "CPI", "impact": "HIGH", "days_away": 3},
        ]}
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: summary)
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert context["next_up"]["title"] == "CPI"

    def test_no_events_means_no_countdown_rather_than_a_guess(self, monkeypatch):
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {})
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])
        with web_app.app.test_request_context("/opportunity"):
            assert legacy._command_center_context()["next_up"] is None

    def test_a_failing_market_context_leaves_the_strip_blank_not_broken(self, monkeypatch):
        monkeypatch.setattr(legacy, "_get_mkt_ctx",
                            lambda: (_ for _ in ()).throw(RuntimeError("x")))
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {})
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])
        with web_app.app.test_request_context("/opportunity"):
            assert legacy._command_center_context()["pulse"] == {}


class TestTheStripReadsAsEnglish:
    @pytest.fixture
    def client(self):
        c = web_app.app.test_client()
        with c.session_transaction() as sess:
            sess["user_id"] = 1
        return c

    # A regime string on its own is not a market read — the strip shows a dash
    # for that now (see test_a_regime_with_no_market_behind_it_shows_a_dash),
    # so these carry the index moves that make the context a real one.
    @staticmethod
    def _ctx(regime):
        return {"regime": regime, "qqq_1d_pct": -0.4, "spy_1d_pct": -0.2,
                "fallback": False}

    def test_a_regime_with_no_market_behind_it_shows_a_dash(self, client, monkeypatch):
        """An empty market cache carries regime NEUTRAL with longs_ok True,
        and the strip printed it as a finding. A regime with no index data
        behind it is not a read, and the cell says so instead."""
        monkeypatch.setattr(legacy, "_get_mkt_ctx", lambda: {"regime": "NEUTRAL"})
        html = client.get("/").get_data(as_text=True)
        assert "not read yet" in html
        assert 'id="cc-regime">Neutral<' not in html

    def test_the_regime_is_not_shown_as_a_key(self, client, monkeypatch):
        """It rendered "Risk_on" — the underscore is how the value is stored,
        not how it is read."""
        monkeypatch.setattr(legacy, "_get_mkt_ctx", lambda: self._ctx("risk_on"))
        html = client.get("/").get_data(as_text=True)
        # The trend input reads in trend words; the verdict word is the dial's.
        assert 'id="cc-regime">Uptrend<' in html
        assert "Risk_on" not in html and "Risk_On" not in html

    def test_a_hyphenated_regime_reads_the_same_way(self, client, monkeypatch):
        monkeypatch.setattr(legacy, "_get_mkt_ctx", lambda: self._ctx("Risk-Off"))
        html = client.get("/").get_data(as_text=True)
        assert 'id="cc-regime">Downtrend<' in html

    def test_the_loading_notice_does_not_sit_above_the_title(self):
        """The first thing the page said was that a lower panel was fetching."""
        page = rendered()
        assert page.index("Command Center") < page.index('id="liq-status-banner"')


class TestTheNewsSectionAsksToBeFilled:
    """The intel caches live in memory, so every deploy empties them. The
    section rendered "nothing cached yet" until something asked for a refill,
    and only startup ever did — so the news stayed blank for anyone who did not
    happen to visit the Intel page first."""

    def _wire(self, monkeypatch, stories, calls, status=None):
        monkeypatch.setattr(legacy._intel, "get_intel_summary",
                            lambda: {"market_news": stories,
                                     "news_status": status or {}})
        monkeypatch.setattr(legacy._intel, "trigger_background_refresh",
                            lambda: calls.append(1))
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])

    def test_an_empty_feed_asks_for_a_refill(self, monkeypatch):
        calls = []
        self._wire(monkeypatch, [], calls)
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert calls == [1]
        assert context["news_refreshing"] is True

    def test_a_full_feed_asks_for_nothing(self, monkeypatch):
        calls = []
        self._wire(monkeypatch, [{"headline": "A story", "ticker": "NVDA"}], calls)
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert calls == []
        assert context["news_refreshing"] is False

    def test_the_request_never_blocks_the_page(self, monkeypatch):
        """It is fire-and-forget: a refill that raises must not cost the load."""
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: {})
        monkeypatch.setattr(legacy._intel, "trigger_background_refresh",
                            lambda: (_ for _ in ()).throw(RuntimeError("busy")))
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: None)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: [])
        with web_app.app.test_request_context("/opportunity"):
            context = legacy._command_center_context()
        assert context["news_refreshing"] is False

    def test_the_empty_state_says_what_is_happening(self, monkeypatch):
        """"Nothing cached" to someone who cannot act on it is a shrug."""
        calls = []
        self._wire(monkeypatch, [], calls)
        client = web_app.app.test_client()
        with client.session_transaction() as sess:
            sess["user_id"] = 1
        # The news card left the page (news is in Notifications); the route
        # still says what is happening for the news page that uses it.
        with web_app.app.test_request_context("/opportunity"):
            note = legacy._command_center_context()["news_note"]
        assert "Fetching catalysts now" in note

    def test_it_prefers_the_engines_own_explanation(self, monkeypatch):
        """The engine knows whether it is mid-refresh, missing a key, or
        holding a provider error. That beats a guess made from an empty list."""
        calls = []
        self._wire(monkeypatch, [], calls, status={
            "configured": True,
            "message": "News refresh is running. This page will update when "
                       "provider responses arrive."})
        with web_app.app.test_request_context("/opportunity"):
            note = legacy._command_center_context()["news_note"]
        assert "provider responses arrive" in note

    def test_a_provider_error_is_shown_rather_than_hidden(self, monkeypatch):
        calls = []
        self._wire(monkeypatch, [], calls,
                   status={"configured": True, "last_error": "Finnhub 429 rate limited"})
        with web_app.app.test_request_context("/opportunity"):
            note = legacy._command_center_context()["news_note"]
        assert "429" in note

    def test_a_missing_api_key_says_which_keys(self, monkeypatch):
        """The one empty state the reader can actually do something about."""
        calls = []
        self._wire(monkeypatch, [], calls, status={"configured": False})
        with web_app.app.test_request_context("/opportunity"):
            note = legacy._command_center_context()["news_note"]
        assert "FINNHUB_API_KEY" in note

    def test_no_status_still_says_something_useful(self, monkeypatch):
        calls = []
        self._wire(monkeypatch, [], calls, status={})
        with web_app.app.test_request_context("/opportunity"):
            note = legacy._command_center_context()["news_note"]
        assert note


class TestTheHeaderRow:
    def test_the_timestamp_shares_the_row_with_the_controls(self):
        """flex-wrap sent it to a line of its own the moment the row ran short
        of space, so the header grew a mostly-empty row."""
        css = open("templates/_liq_scripts.html").read()
        assert ".cc-hero-right { display: flex; flex-wrap: nowrap;" in css

    def test_it_shrinks_rather_than_wrapping(self):
        css = open("templates/_liq_scripts.html").read()
        block = css[css.index(".cc-updated {"):css.index(".cc-updated {") + 300]
        assert "text-overflow: ellipsis" in block
        assert "min-width: 0" in block

    def test_a_phone_is_still_allowed_to_wrap(self):
        css = open("templates/_liq_scripts.html").read()
        assert ".cc-hero-right { flex-wrap: wrap }" in css


class TestThisWeekShowsWhatMatters:
    """Chronological order alone filled the section with whatever reported
    soonest. When the earnings feed warmed, eight medium-impact reports for
    companies the reader does not hold pushed CPI and PPI off the list."""

    def _week(self, monkeypatch, events, earnings, watch=()):
        summary = {"economic_events": events,
                   "earnings": {"this_week": earnings}}
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: summary)
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_all_watchlists",
                            lambda uid: [{"id": 1, "name": "Main"}])
        monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: list(watch))
        monkeypatch.setattr(legacy, "get_stock_data", lambda t: {})
        with web_app.app.test_request_context("/opportunity"):
            return legacy._command_center_context()

    MACRO = [{"date": "2026-09-11", "date_label": "Sep 11", "time": "8:30 AM ET",
              "event": "Consumer Price Index (CPI)", "impact": "HIGH", "days_away": 6}]
    NOISE = [{"ticker": f"T{i}", "date": "2026-09-07", "date_label": "Sep 7",
              "time_label": "TBD", "days_away": 2} for i in range(9)]

    def test_a_high_impact_release_is_not_pushed_off_by_earnings_noise(self, monkeypatch):
        week = self._week(monkeypatch, self.MACRO, self.NOISE)["week"]
        assert any("Consumer Price Index" in r["title"] for r in week)

    def test_noise_never_dominates_the_card(self, monkeypatch):
        """One high-impact release plus nine irrelevant reports used to render
        as one row of signal and seven of filler."""
        week = self._week(monkeypatch, self.MACRO, self.NOISE)["week"]
        assert len(week) == legacy.COMMAND_WEEK_MIN

    def test_a_week_full_of_signal_carries_no_filler_at_all(self, monkeypatch):
        macro = [dict(self.MACRO[0], event=f"Release {i}", days_away=i + 1)
                 for i in range(5)]
        week = self._week(monkeypatch, macro, self.NOISE)["week"]
        assert len(week) == 5
        assert not any(r["title"].startswith("T") for r in week)

    def test_a_watchlist_name_reporting_counts_as_signal(self, monkeypatch):
        earnings = [{"ticker": "NVDA", "date": "2026-09-07", "date_label": "Sep 7",
                     "time_label": "AMC", "days_away": 2}]
        week = self._week(monkeypatch, self.MACRO, earnings + self.NOISE,
                          watch=["NVDA"])["week"]
        assert any(r["title"].startswith("NVDA") for r in week)

    def test_a_quiet_week_backfills_rather_than_showing_almost_nothing(self, monkeypatch):
        week = self._week(monkeypatch, [], self.NOISE)["week"]
        assert len(week) >= 4

    def test_the_backfilled_week_is_still_in_date_order(self, monkeypatch):
        mixed = ([{"ticker": "LATE", "date": "2026-09-09", "date_label": "Sep 9",
                   "time_label": "AMC", "days_away": 4}]
                 + [{"ticker": "SOON", "date": "2026-09-06", "date_label": "Sep 6",
                     "time_label": "BMO", "days_away": 1}])
        week = self._week(monkeypatch, [], mixed)["week"]
        assert [r["days_away"] for r in week] == sorted(r["days_away"] for r in week)

    def test_it_is_still_capped(self, monkeypatch):
        many = [dict(self.MACRO[0], event=f"Release {i}") for i in range(20)]
        week = self._week(monkeypatch, many, [])["week"]
        assert len(week) <= legacy.COMMAND_WEEK

    def test_the_countdown_still_finds_the_high_impact_release(self, monkeypatch):
        context = self._week(monkeypatch, self.MACRO, self.NOISE)
        assert "Consumer Price Index" in context["next_up"]["title"]

    def test_today_zero_is_not_treated_as_missing(self, monkeypatch):
        monkeypatch.setattr(legacy, "_et_now", lambda: datetime(2026, 9, 16, 5, 19))
        fomc = [{"date": "2026-09-16", "date_label": "Sep 16",
                 "time": "2:00 PM ET", "event": "FOMC Interest Rate Decision",
                 "impact": "HIGH", "days_away": 0}]
        context = self._week(monkeypatch, fomc, [])
        assert any("FOMC" in row["title"] for row in context["week"])
        assert "FOMC" in context["next_up"]["title"]

    def test_a_same_day_event_that_already_happened_is_not_next(self, monkeypatch):
        monkeypatch.setattr(legacy, "_et_now", lambda: datetime(2026, 9, 16, 15, 0))
        fomc = [{"date": "2026-09-16", "date_label": "Sep 16",
                 "time": "2:00 PM ET", "event": "FOMC Interest Rate Decision",
                 "impact": "HIGH", "days_away": 0}]
        context = self._week(monkeypatch, fomc, [])
        assert context["week"] == [] and context["next_up"] is None

    def test_nothing_at_all_is_not_an_error(self, monkeypatch):
        context = self._week(monkeypatch, [], [])
        assert context["week"] == [] and context["next_up"] is None

    def test_the_earnings_boilerplate_is_not_repeated_down_the_list(self):
        """Every earnings row carries the same sentence, which says nothing
        eight times over."""
        page = open("templates/liquidity.html").read()
        assert "e.kind != 'EARNINGS'" in page


class TestPulseFutures:
    """All four tiles: SPY/QQQ keep their numbers; ES/NQ ride beside them."""

    def _ctx(self, monkeypatch, session, day_label="today"):
        mkt = {
            "regime": "CAUTION", "vix_level": 18.4, "vix_as_of_label": "4:15 PM ET",
            "vix_source": "test", "spy_1d_pct": 0.42, "qqq_1d_pct": 1.21,
            "spy_trend": "Above 20 EMA", "qqq_trend": "Above 20 EMA",
            "leading_sectors": ["XLY"], "weak_sectors": ["XLE"],
            "es_1d_chg": -0.09, "nq_1d_chg": -0.43,
            "longs_ok": True, "shorts_ok": False, "signal": "",
            "qqq_5d_pct": 1.0, "yield_10y": None, "yield_1d_chg": None,
        }
        monkeypatch.setattr(legacy, "_get_mkt_ctx", lambda: mkt)
        monkeypatch.setattr(legacy._mkt, "market_session", lambda: session)
        # _day_label reads the real clock, so the tile's suffix depended on
        # the hour the suite happened to run at: "SPY CLOSE" after a close,
        # "SPY MON" before the next open. Pin it, and assert the labelling
        # rule rather than whatever today happens to be.
        monkeypatch.setattr(legacy._mkt, "_day_label", lambda *a, **k: day_label)
        # No extended-hours prints in these cases. Without this the pre-market
        # tests read the real tape whenever the suite ran during pre-market.
        monkeypatch.setattr(legacy._mkt, "get_market_tape", lambda: [])
        monkeypatch.setattr(legacy._mkt, "fast_pulse_quotes", lambda: {})
        monkeypatch.setattr(legacy._intel, "get_intel_summary", lambda: SUMMARY)
        monkeypatch.setattr(legacy, "get_active_wl_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_watchlist_stocks", lambda wl: ["NVDA"])
        monkeypatch.setattr(legacy, "get_stock_data", lambda t: {
            "company_name": "NVDA Inc", "current_price": 100.0,
            "swing_score": 0, "swing_setup_type": "", "swing_confidence": ""})
        with web_app.app.test_request_context("/"):
            return legacy._command_center_context()

    def test_premarket_shows_all_four(self, monkeypatch):
        pulse = self._ctx(monkeypatch, "pre")["pulse"]
        assert pulse["spy"] == 0.42 and pulse["qqq"] == 1.21  # closes stay
        assert pulse["es"] == -0.09 and pulse["nq"] == -0.43  # futures join
        assert pulse["spy_label"] == "SPY CLOSE"
        assert pulse["qqq_label"] == "QQQ CLOSE"

    def test_premarket_names_the_session_the_close_belongs_to(self, monkeypatch):
        """Before Tuesday's open the number on the tile is Monday's close,
        and saying "CLOSE" leaves which close unanswered."""
        pulse = self._ctx(monkeypatch, "pre", day_label="Monday")["pulse"]
        assert pulse["spy_label"] == "SPY MON"
        assert pulse["qqq_label"] == "QQQ MON"

    def test_regular_hours_plain_labels(self, monkeypatch):
        pulse = self._ctx(monkeypatch, "regular")["pulse"]
        assert pulse["spy_label"] == "SPY" and pulse["qqq_label"] == "QQQ"
        assert pulse["es"] == -0.09  # futures tiles still available


class TestTapeWatchlistTiers:
    """The banner carries every list's stocks, tiered by their best list."""

    def _items(self, monkeypatch):
        lists = [
            {"id": 1, "name": "A+ Ready"},
            {"id": 2, "name": "Buy & Hold"},
            {"id": 3, "name": "Avoid / Blocked"},
            {"id": 4, "name": "Trend Watch"},
            {"id": 5, "name": "Setups Forming"},
        ]
        stocks = {1: ["NVDA"], 2: ["NVDA", "AAPL"], 3: ["TSLA"],
                  4: ["AMD"], 5: ["PLTR"]}
        monkeypatch.setattr(legacy, "current_user_id", lambda: 1)
        monkeypatch.setattr(legacy, "get_all_watchlists", lambda uid: lists)
        monkeypatch.setattr(legacy, "get_watchlist_stocks",
                            lambda wl: stocks.get(wl, []))
        monkeypatch.setattr(legacy._mkt, "_fetch_prices_chart",
                            lambda tickers, period="5d":
                            {t: [100.0, 101.0] for t in tickers})
        monkeypatch.setattr(legacy._mkt, "extended_quotes", lambda t: {})
        legacy._WL_TAPE_CACHE.update(at=0.0, user=None, items=[],
                                     refreshing_for=None)
        legacy._rebuild_tape_watchlist(1)  # background in prod; direct here
        return legacy._tape_watchlist_items()

    def test_all_lists_contribute(self, monkeypatch):
        items = self._items(monkeypatch)
        assert {i["symbol"] for i in items} == {"NVDA", "AAPL", "TSLA", "AMD", "PLTR"}

    def test_aplus_leads_and_tiers_stick(self, monkeypatch):
        items = self._items(monkeypatch)
        assert items[0]["symbol"] == "NVDA" and items[0]["tier"] == "aplus"
        tiers = {i["symbol"]: i["tier"] for i in items}
        assert tiers["TSLA"] == "avoid"      # blocked beats standard flow
        assert tiers["PLTR"] == "forming"
        assert tiers["AAPL"] == "standard"   # NVDA took aplus from its other list

    def test_tier_classifier(self):
        assert legacy._tape_tier("A+ Ready") == "aplus"
        assert legacy._tape_tier("Avoid / Blocked") == "avoid"
        assert legacy._tape_tier("Extended / Chase Zone") == "extended"
        assert legacy._tape_tier("Setups Forming") == "forming"
        assert legacy._tape_tier("Buy & Hold") == "standard"
        assert legacy._tape_tier("My Custom List") == "standard"


def test_next_up_pulse_layout_styles():
    from pathlib import Path
    css = Path('static/css/workspace.css').read_text(encoding='utf-8')
    assert '.cc-pulse>.cc-pulse-next' in css
    assert 'grid-column:1/-1!important' in css
    assert '@media(max-width:540px)' in css
