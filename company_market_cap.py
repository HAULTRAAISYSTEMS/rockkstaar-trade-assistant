"""Normalize Finnhub profile2 capitalization (millions) without guessing currency."""
from datetime import datetime, timezone
import math
import re


def market_cap(profile):
    profile = profile if isinstance(profile, dict) else {}
    try:
        value = float(profile.get('marketCapitalization')) * 1_000_000
    except (ValueError, TypeError, OverflowError):
        value = 0
    currency = str(profile.get('currency') or '').strip().upper()
    if not math.isfinite(value) or value <= 0:
        return {'available': False, 'message': 'Market cap is unavailable from the connected source.'}
    if not re.fullmatch('[A-Z]{3}', currency):
        return {'available': False, 'message': 'Market cap is unavailable because its currency could not be verified.'}
    band = None
    if currency == 'USD':
        band = next(label for floor, label in [(200e9, 'Mega cap'), (10e9, 'Large cap'),
                     (2e9, 'Mid cap'), (300e6, 'Small cap'), (50e6, 'Micro cap'), (0, 'Nano cap')] if value >= floor)
    return {'available': True, 'value': value, 'currency': currency, 'size_band': band,
            'source': 'Finnhub company profile', 'fetched_at': datetime.now(timezone.utc).isoformat(),
            'source_url': str(profile.get('weburl') or '')}


def derived_market_cap(ticker, price=None, fundamentals=None):
    """Market cap from the company's own filed share count times the latest price, when the profile has none.

    Used only for a domestic filer (10-K/10-Q cover page, so the count is common shares and not depositary
    receipts) reporting in USD. The result says exactly how it was made and when the share count is from.
    """
    try:
        if fundamentals is None:
            from fundamentals_engine import get_fundamentals
            fundamentals = get_fundamentals(ticker)
        shares = (fundamentals or {}).get('shares_outstanding') or {}
        count = float(shares.get('value'))
        form = str(shares.get('form') or '').upper()
        currency = str((fundamentals or {}).get('currency') or '').upper()
        if not (math.isfinite(count) and count > 0 and form.startswith('10-') and currency == 'USD'):
            return None
        if price is None:
            price = _latest_price(ticker)
        price = float(price)
        if not (math.isfinite(price) and price > 0):
            return None
    except (TypeError, ValueError, OverflowError, KeyError, AttributeError):
        return None
    value = count * price
    band = next(label for floor, label in [(200e9, 'Mega cap'), (10e9, 'Large cap'), (2e9, 'Mid cap'),
                                           (300e6, 'Small cap'), (50e6, 'Micro cap'), (0, 'Nano cap')] if value >= floor)
    return {'available': True, 'value': value, 'currency': 'USD', 'size_band': band, 'derived': True,
            'source': f"Calculated: {count:,.0f} shares on the filing cover page (as of {shares.get('as_of') or 'date unknown'}) "
                      f"x latest price ${price:,.2f}",
            'fetched_at': datetime.now(timezone.utc).isoformat(), 'source_url': ''}


def _latest_price(ticker):
    """The same live print the rest of the app shows, then Finnhub's quote as a second route."""
    try:
        import app as _app
        live = _app._thesis_live_price(ticker, wait_s=2.0)
        if live and live.get('price'):
            return live['price']
    except Exception:
        pass
    try:
        from finnhub_ttm import fetch_finnhub_quote
        return (fetch_finnhub_quote(ticker) or {}).get('c')
    except Exception:
        return None


def fetch_market_cap(ticker):
    from finnhub_ttm import _finnhub_get
    result = market_cap(_finnhub_get('/stock/profile2', {'symbol': ticker}))
    if result.get('available'):
        return result
    derived = derived_market_cap(ticker)
    return derived or result
