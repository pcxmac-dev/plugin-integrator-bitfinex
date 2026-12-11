"""Bitfinex (bitfinex.com) for Liminal: crypto minute and day bars from 2013, no key.

A Liminal plugin released on its own, a class on plugin API 2.2 (liminal_libs.sources.archive:
CryptoVenuePlugin, a crypto exchange's; liminal-libs 1.3.0: what it declares class attributes, what
it does methods), registered under the entry point group `liminal.providers` as `bitfinex`. It relies
on nothing of the app outside the contract (docs/ARCHITECTURE.md in liminal-charts: "Providers are
plugins"); its version is this distribution's (pyproject.toml), so PLUGIN.version is left empty.

Plugin API 2.2 (liminal-libs 1.49.0; the user, 2026-11-11: "each plugin should reflect the the API its attached to, and
present links that provide documentation"): `apis`, what it talks to (apis.py: Bitfinex's public REST API v2 with
Bitfinex's pages, every part of it and the call it makes among the rest), and `api_facts()`, what its client learned
while it ran (facts.py), asking nothing.
"""
from __future__ import annotations

from datetime import date
from typing import Iterator

from liminal_libs.config import Tier
from liminal_libs.errors import SourceError
from liminal_libs.freshness import Delay
from liminal_libs.models import Instrument
from liminal_libs.sources.archive import CRYPTO_PAIRS, EXCHANGE_FRAMES, Archive as _Archive, bounds as _bounds, crypto_pair as _pair
from liminal_libs.sources.archive import CryptoVenuePlugin
from liminal_libs.sources.dataset import num

from .apis import APIS
from .apis import NAME as API_NAME
from .facts import NOTES

BASE_URL = "https://api-pub.bitfinex.com/v2"
# Its plan and caps (once the app's config.PUBLIC_FEEDS["bitfinex"]): all the history it holds, unless
# CRYPTO_VENUE_DAYS limits it (CryptoVenuePlugin.view). Bitfinex allows about 30 candle requests a minute.
TIER = Tier("bitfinex-public", requests_per_minute=20, history_years=None, history_start=date(2013, 4, 1))
PER_RUN, PER_DAY = 300, 2000

BITFINEX_CODES = {"BCH": "BCHN"}  # Bitfinex's own names for a few coins
# One window's pages, and the rows kept from one answer, apart from the run's request budget.
# Minute candles since 2013 are about 720 pages of 10,000. 1,000 covers that pull and still stops
# a window whose bounds keep moving. Bitfinex returns at most 10,000 candles a request; a larger
# answer is not kept.
MAX_PAGES = 1000
MAX_ROWS = 10_000
_CANDLE = 6  # MTS, OPEN, CLOSE, HIGH, LOW, VOLUME


def bitfinex_symbol(base: str, quote: str) -> str:
    """Bitfinex's trading pair: tBTCUSD, but tDOGE:USD where a code is longer than three letters."""
    base, quote = BITFINEX_CODES.get(base, base), BITFINEX_CODES.get(quote, quote)
    return f"t{base}:{quote}" if len(base) > 3 or len(quote) > 3 else f"t{base}{quote}"


def _refuse(ticker, lo: int, hi: int, detail: str) -> SourceError:
    """Provider, the window asked ([lo, hi] ms), and why. Status 0: not an HTTP failure to retry."""
    return SourceError(0, f"bitfinex: candles for {ticker} in [{lo}, {hi}] {detail}")


def _candle(row) -> tuple[int, float, float, float, float, float] | None:
    """One candle's six finite numbers (ms, open, close, high, low, volume), or None when it is not."""
    if not isinstance(row, (list, tuple)) or len(row) < _CANDLE:
        return None
    values = [num(row[i]) for i in range(_CANDLE)]
    if any(v is None for v in values):
        return None
    ms, o, c, h, low, v = values
    return int(ms), o, c, h, low, v


def _candles(body, ticker, lo: int, hi: int) -> list[tuple[int, float, float, float, float, float]]:
    """The answer as candles. A body that is not a list, a short row, or a non-finite field is an
    invalid page (a source error), never an empty window. More than MAX_ROWS is not kept."""
    if not isinstance(body, list):
        raise _refuse(ticker, lo, hi, "are not a candle page")
    if len(body) > MAX_ROWS:
        raise _refuse(ticker, lo, hi, f"stopped at {MAX_ROWS} rows; the result is incomplete")
    out = []
    for row in body:
        candle = _candle(row)
        if candle is None:
            raise _refuse(ticker, lo, hi, "are not finite candle prices")
        out.append(candle)
    return out


class BitfinexSource(_Archive):
    """Bitfinex public candles: up to 10,000 per request ([ms, open, close, high, low, volume]).
    Prices carry 5 significant digits (whole dollars for Bitcoin)."""

    name = "bitfinex"
    assets = ("crypto",)
    archival = False
    PAGE = 10000
    FRAMES = {("minute", 1): ("1m", 60_000), ("minute", 5): ("5m", 300_000), ("hour", 1): ("1h", 3_600_000),
              ("day", 1): ("1D", 86_400_000)}

    def resolutions(self, asset: str) -> tuple[str, ...]:
        return ("minute",) if asset == "crypto" else ()

    def native_frames(self, asset: str) -> tuple[tuple[str, int], ...]:
        return EXCHANGE_FRAMES if asset == "crypto" else ()

    def covers(self, ticker: str) -> bool:
        return ticker.upper().removeprefix("X:") in CRYPTO_PAIRS

    def bar_pages(self, ticker, start, end, timespan, multiplier=1, descending=False, asset="crypto",
                  limit: int | None = None) -> Iterator[list[dict]]:
        if (timespan, multiplier) not in self.FRAMES:
            raise ValueError(f"Bitfinex frames: {tuple(self.FRAMES)}")
        base, quote = _pair(ticker)
        frame, step = self.FRAMES[(timespan, multiplier)]
        a, b = _bounds(start, end)
        hi = b - 1
        lo = a
        pages = 0
        page_limit = limit or self.PAGE
        path = f"/candles/trade:{frame}:{bitfinex_symbol(base, quote)}/hist"
        while lo <= hi:
            if pages >= MAX_PAGES:
                raise _refuse(ticker, lo, hi, f"stopped at {MAX_PAGES} pages; the result is incomplete")
            params = {"start": lo, "end": hi, "limit": page_limit, "sort": -1 if descending else 1}
            candles = _candles(self.client.get(path, params), ticker, lo, hi)
            pages += 1
            # A full page whose newest (or oldest) stamp does not move the bound is the same window
            # again. Stop before giving it out: the span is not finished.
            full = not limit and len(candles) >= page_limit
            if full:
                edge = min(c[0] for c in candles) - 1 if descending else max(c[0] for c in candles) + 1
                moved = edge < hi if descending else edge > lo
                if not moved:
                    raise _refuse(ticker, lo, hi, "did not advance; the result is incomplete")
            bars = [{"t": t, "o": o, "c": c, "h": h, "l": low, "v": v, "vw": None, "n": None}
                    for t, o, c, h, low, v in candles if a <= t < b]
            yield bars
            if not full:
                return
            if descending:
                hi = edge
            else:
                lo = edge

    def instrument(self, ticker: str, resolve_exchange: bool = True) -> Instrument:
        base, quote = _pair(ticker)
        return Instrument(ticker=base + quote, name=f"{base}/{quote} on Bitfinex", details={"venue": "Bitfinex"})


class BitfinexPlugin(CryptoVenuePlugin):
    """The feed's plugin, a crypto exchange's (its `assets` and `kind`; its source on the contract's
    public client at `base_url`; its view: the plan and caps, all the history it holds unless
    CRYPTO_VENUE_DAYS limits it): what it declares as attributes, what it does as a method (the pairs
    it carries); the contract's defaults for the rest."""

    api = "2.2"  # the contract it is written for (2.2: what it attaches to, `apis`); its version: the distribution's
    name = "bitfinex"
    title = "Bitfinex"
    about = "crypto minute and day bars from 2013 (no key)"
    order = 40
    base_url = BASE_URL
    source_class = BitfinexSource
    tier = TIER
    per_run = PER_RUN
    per_day = PER_DAY
    limits = "about 30 candle requests per minute"
    per_request = {"day": BitfinexSource.PAGE, "minute": BitfinexSource.PAGE}
    # when its data is published (the library's freshness row for its plan): each minute once it closes
    delays = {"bitfinex-public": {"crypto": Delay("delay")}}
    # what it attaches to (plugin API 2.2): Bitfinex's public REST API v2 (apis.py)
    apis = APIS

    def build(self, settings, request_budget):
        """The public feed's own build (PublicFeedPlugin.build), its client noted under the API (held weakly:
        api_facts reads what it learned)."""
        source = super().build(settings, request_budget)
        NOTES.note(API_NAME, source.client)
        return source

    def api_facts(self):
        """What its client learned of Bitfinex's public API while it ran (the requests made, the last answer's
        clock, the rate-limit headers its server sent), from what this process already holds: nothing is asked
        (facts.py)."""
        return NOTES.facts(a.name for a in self.apis)

    def carries(self, spec):
        return spec.ticker.upper() in CRYPTO_PAIRS


PLUGIN = BitfinexPlugin()
