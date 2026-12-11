"""The Bitfinex plugin, run against the app installed beside it: its symbols and candle requests, and
the app loading it from this package with its own version and the facts it had as a built-in."""
from __future__ import annotations

from datetime import datetime, timezone
from importlib.metadata import version

import pytest

from liminal_libs import composite, freshness
from liminal_libs.config import load_settings
from liminal_libs.errors import SourceError
from liminal_libs.freshness import Delay
from liminal_libs.sources import is_archive, markets, provider, rate_window, registry, supports
from liminal_libs.sources.archive import CryptoVenuePlugin
from liminal_libs.sources.http import PublicClient
from liminal_libs.symbols import resolve

import plugin_integrator_bitfinex
from plugin_integrator_bitfinex import (BASE_URL, MAX_PAGES, MAX_ROWS, PER_DAY, PER_RUN, TIER, BitfinexPlugin,
                                        BitfinexSource, bitfinex_symbol)

from .conftest import FakeResponse, FakeSession


def _client(responses):
    session = FakeSession(responses)
    return PublicClient("https://x.test/api", session=session, sleep=lambda s: None), session


def test_bitfinex_symbols_longer_than_three_letters_take_a_colon():
    assert bitfinex_symbol("BTC", "USD") == "tBTCUSD"
    assert bitfinex_symbol("DOGE", "USD") == "tDOGE:USD" and bitfinex_symbol("LINK", "USD") == "tLINK:USD"
    assert bitfinex_symbol("BCH", "USD") == "tBCHN:USD"


def test_it_asks_for_candles_by_frame_and_pages_by_time():
    t0 = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
    lo, hi = datetime.fromtimestamp(t0, timezone.utc), datetime.fromtimestamp(t0 + 3600, timezone.utc)
    client, session = _client([FakeResponse(200, [])])
    assert list(BitfinexSource(client).bar_pages("X:BTCUSD", lo, hi, "minute", 5)) == [[]]
    url, params, headers = session.calls[0]
    assert "/candles/trade:5m:tBTCUSD/hist" in url and params["sort"] == 1 and "liminal" in headers["User-Agent"]
    # a full page is followed by the next, from the last candle on; the window's bounds are kept
    ms = t0 * 1000
    rows = [[ms + i * 60_000, 1.0, 1.5, 2.0, 0.5, 10.0] for i in range(3)]
    client, session = _client([FakeResponse(200, rows), FakeResponse(200, [[ms + 3 * 60_000, 1, 1, 1, 1, 1]])])
    src = BitfinexSource(client)
    src.PAGE = 3
    pages = list(src.bar_pages("X:BTCUSD", lo, hi, "minute", 1))
    assert [b["t"] for b in pages[0]] == [ms, ms + 60_000, ms + 120_000] and pages[0][0] == {
        "t": ms, "o": 1.0, "c": 1.5, "h": 2.0, "l": 0.5, "v": 10.0, "vw": None, "n": None}
    assert session.calls[1][1]["start"] == ms + 120_001 and len(pages) == 2
    with pytest.raises(ValueError):
        list(BitfinexSource(client).bar_pages("X:BTCUSD", lo, hi, "minute", 3))  # not a Bitfinex frame
    assert BitfinexSource(client).native_frames("crypto") == (("minute", 5), ("hour", 1))
    inst = BitfinexSource(client).instrument("X:ETHUSD")
    assert inst.ticker == "ETHUSD" and inst.details["venue"] == "Bitfinex"


def test_the_app_loads_it_from_this_package_with_its_own_version():
    registry.reload()
    p = provider("bitfinex")
    assert p is not None, dict(registry.errors())
    assert p.origin in {"package: plugin-integrator-bitfinex (plugin_integrator_bitfinex:PLUGIN)", "plugins/plugin-integrator-bitfinex (plugin_integrator_bitfinex:PLUGIN)"}  # its package, or its checkout in the workspace\'s plugin directory
    assert p.version == version("plugin-integrator-bitfinex") and plugin_integrator_bitfinex.PLUGIN.version == ""
    assert registry.api_refusal(p.api) is None
    assert not [why for where, why in registry.errors() if "bitfinex" in where or "bitfinex" in why]
    row = {r["name"]: r for r in registry.menu()}["bitfinex"]
    assert (row["version"], row["api"]) == (version("plugin-integrator-bitfinex"), "2.2")


def test_it_keeps_the_facts_it_had_built_in():
    registry.reload()
    s = load_settings(env={}, env_file=None)
    view = s.for_source("bitfinex")
    assert (view.tier, view.max_requests_per_run, view.max_requests_per_day) == (TIER, PER_RUN, PER_DAY)
    assert rate_window("bitfinex", s) == (20, 60.0)
    limited = load_settings(env={"CRYPTO_VENUE_DAYS": "30"}, env_file=None).for_source("bitfinex")
    assert limited.tier.history_days == 30 and limited.tier.history_start == TIER.history_start
    assert not is_archive("bitfinex") and markets("bitfinex", s) == {"crypto": "bitfinex"}
    assert supports("bitfinex", resolve("BTCUSD")) and not supports("bitfinex", resolve("AAPL"))
    assert composite.feed_kind("bitfinex", "crypto") == "exchange"


def test_it_is_a_class_on_the_contract_and_the_app_loads_it_as_one():
    p = plugin_integrator_bitfinex.PLUGIN
    assert isinstance(p, BitfinexPlugin) and isinstance(p, CryptoVenuePlugin) and p.api == "2.2" and not p.is_record
    assert p.assets == frozenset({"crypto"}) and p.kind == "exchange"  # a crypto venue's, from its base
    assert p.gives("build") and p.gives("view") and p.gives("carries")
    assert not p.has_scan and not p.has_settings and not p.gives("rate") and not p.gives("markets")
    assert p.delays == {"bitfinex-public": {"crypto": Delay("delay")}} and p.hours == {}
    loaded = registry.reload()["bitfinex"]
    assert type(loaded) is BitfinexPlugin and (loaded.version, loaded.api) == (version("plugin-integrator-bitfinex"), "2.2")
    assert not [why for where, why in registry.errors() if "bitfinex" in where or "bitfinex" in why]
    src = loaded.build(load_settings(env={}, env_file=None), 5)  # its base's build, its client noted: its source on the public client
    assert isinstance(src, BitfinexSource) and isinstance(src.client, PublicClient) and src.client.base_url == BASE_URL
    assert freshness.plan_delay(TIER, "crypto").kind == "delay"  # its own rule (BitfinexPlugin.delays; the library's too)
    moved = p.with_(order=1)  # a changed copy (the registry's version and origin come this way)
    assert type(moved) is BitfinexPlugin and moved.order == 1 and p.order == 40


def _span(seconds: int):
    """A UTC window of `seconds` from 2024-01-01, and its start in ms."""
    t0 = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp())
    start, end = datetime.fromtimestamp(t0, timezone.utc), datetime.fromtimestamp(t0 + seconds, timezone.utc)
    return t0 * 1000, start, end


def _open(session, budget: int):
    return PublicClient("https://x.test/api", session=session, sleep=lambda s: None, request_budget=budget)


class _Repeat:
    """One body for every call. Stops past `stop_after` so a missing ceiling fails instead of hanging."""

    def __init__(self, body, stop_after: int):
        self.body = body
        self.stop_after = stop_after
        self.calls: list = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(params)
        if len(self.calls) > self.stop_after:
            raise AssertionError("kept asking")
        return FakeResponse(200, self.body(params) if callable(self.body) else self.body)


def test_a_repeated_full_page_stops_and_a_moving_window_returns():
    """cx-integrators-12: a full page that repeats the same stamps ends after a bounded number of
    calls, short of the request budget, in either direction. A finite run that moves returns. A
    page over MAX_ROWS is refused, a page of exactly MAX_ROWS is kept, and a window that keeps
    moving stops at MAX_PAGES."""
    ms, start, end = _span(3600)
    stuck = [[ms, 1.0, 1.5, 2.0, 0.5, 10.0], [ms + 60_000, 1.0, 1.5, 2.0, 0.5, 10.0]]
    session = _Repeat(stuck, stop_after=3)
    client = _open(session, MAX_PAGES * 3)
    src = BitfinexSource(client)
    src.PAGE = 2
    got: list = []
    with pytest.raises(SourceError, match="incomplete") as caught:
        for page in src.bar_pages("X:BTCUSD", start, end, "minute", 1):
            got.append(page)
    assert caught.value.status == 0 and "bitfinex" in str(caught.value) and str(ms + 60_001) in str(caught.value)
    assert len(got) == 1 and [b["t"] for b in got[0]] == [ms, ms + 60_000] and got[0][0]["c"] == 1.5
    assert len(session.calls) == 2 < MAX_PAGES and client.requests_made == 2 < client.request_budget
    assert session.calls[1]["start"] == ms + 60_001  # the first page moved; the repeat did not

    stamp = ms + 30 * 60_000  # inside the hour, so the first page can move the end down
    session = _Repeat([[stamp, 4.0, 4.5, 5.0, 3.5, 8.0]], stop_after=3)
    client = _open(session, MAX_PAGES * 3)
    src = BitfinexSource(client)
    src.PAGE = 1
    got = []
    with pytest.raises(SourceError, match="incomplete") as caught:
        for page in src.bar_pages("X:BTCUSD", start, end, "minute", 1, descending=True):
            got.append(page)
    assert caught.value.status == 0 and str(stamp - 1) in str(caught.value)
    assert len(got) == 1 and got[0][0] == {"t": stamp, "o": 4.0, "c": 4.5, "h": 5.0, "l": 3.5, "v": 8.0, "vw": None, "n": None}
    assert len(session.calls) == 2 < client.request_budget and session.calls[1]["end"] == stamp - 1

    rows = [[ms + i * 60_000, 1.0, float(i + 1), 2.0, 0.5, 10.0] for i in range(2)]
    tail = [[ms + 2 * 60_000, 3.0, 3.5, 4.0, 2.5, 6.0]]
    client, session = _client([FakeResponse(200, rows), FakeResponse(200, tail)])
    src = BitfinexSource(client)
    src.PAGE = 2
    assert [b["c"] for p in src.bar_pages("X:BTCUSD", start, end, "minute", 1) for b in p] == [1.0, 2.0, 3.5]
    assert session.calls[1][1]["start"] == ms + 60_001 and len(session.calls) == 2

    step = 60_000
    first = [[ms + 9 * step, 2.0, 2.5, 3.0, 1.5, 5.0], [ms + 8 * step, 1.0, 1.5, 2.0, 0.5, 4.0]]
    second = [[ms + 7 * step, 3.0, 3.5, 4.0, 2.5, 6.0]]
    client, session = _client([FakeResponse(200, first), FakeResponse(200, second)])
    src = BitfinexSource(client)
    src.PAGE = 2
    pages = list(src.bar_pages("X:BTCUSD", start, end, "minute", 1, descending=True))
    assert [b["c"] for p in pages for b in p] == [2.5, 1.5, 3.5]
    assert session.calls[1][1]["end"] == ms + 8 * step - 1 and session.calls[1][1]["sort"] == -1

    one = [ms, 1.0, 1.5, 2.0, 0.5, 10.0]
    session = FakeSession([FakeResponse(200, [one] * MAX_ROWS)])
    kept = list(BitfinexSource(_open(session, 3)).bar_pages("X:BTCUSD", start, end, "minute", 1, limit=MAX_ROWS))
    assert len(kept) == 1 and len(kept[0]) == MAX_ROWS and kept[0][0]["c"] == 1.5 and len(session.calls) == 1

    session = FakeSession([FakeResponse(200, [one] * (MAX_ROWS + 1))])
    client = _open(session, MAX_PAGES * 3)
    got = []
    with pytest.raises(SourceError, match="incomplete") as caught:
        got.extend(BitfinexSource(client).bar_pages("X:BTCUSD", start, end, "minute", 1, limit=MAX_ROWS))
    assert got == [] and f"stopped at {MAX_ROWS} rows" in str(caught.value) and "bitfinex" in str(caught.value)
    assert len(session.calls) == 1 and client.requests_made == 1 < client.request_budget

    session = _Repeat(lambda params: [[int(params["start"]), 1.0, 1.1, 1.2, 0.9, 3.0]], stop_after=MAX_PAGES)
    client = _open(session, MAX_PAGES * 3)
    src = BitfinexSource(client)
    src.PAGE = 1
    far = datetime.fromtimestamp(ms / 1000 + 10 * 86_400, timezone.utc)
    with pytest.raises(SourceError, match="incomplete") as caught:
        list(src.bar_pages("X:BTCUSD", start, far, "minute", 1))
    assert f"stopped at {MAX_PAGES} pages" in str(caught.value) and len(session.calls) == MAX_PAGES
    assert client.requests_made == MAX_PAGES < client.request_budget


def test_a_malformed_candle_page_is_a_source_error():
    """cx-integrators-13, G81: a valid candle keeps its prices. A short row, a non-numeric field, a
    non-finite price, and a body that is not a list of candles fail as a source error naming this
    provider and window. Nothing is given out, so the window is not an empty span that is done."""
    ms, start, end = _span(3600)
    a, hi = int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1
    row = [ms, 1.0, 1.5, 2.0, 0.5, 10.0]
    client, session = _client([FakeResponse(200, [row])])
    assert list(BitfinexSource(client).bar_pages("X:BTCUSD", start, end, "minute", 1)) == [[{
        "t": ms, "o": 1.0, "c": 1.5, "h": 2.0, "l": 0.5, "v": 10.0, "vw": None, "n": None}]]
    assert len(session.calls) == 1

    bad = (
        [[ms, 1.0, 1.5, 2.0, 0.5]],  # short: indexing it used to raise
        [[ms, 1.0, "n/a", 2.0, 0.5, 10.0]],  # incomplete
        [[ms, 1.0, float("nan"), 2.0, 0.5, 10.0]],  # not a finite price
        [[ms, 1.0, float("inf"), 2.0, 0.5, 10.0]],
        [{"mts": ms, "open": 1.0, "close": 1.5}],  # a mapping, not six positions
        ["error", 10020, "limit"],  # Bitfinex's error array, not candles
        {"error": "down"},  # unexpected body
        {},  # falsy: used to become an empty page
    )
    for body in bad:
        client, session = _client([FakeResponse(200, body)])
        got: list = []
        with pytest.raises(SourceError) as caught:
            got.extend(BitfinexSource(client).bar_pages("X:BTCUSD", start, end, "minute", 1))
        text = str(caught.value)
        assert got == [] and caught.value.status == 0 and len(session.calls) == 1
        assert "bitfinex" in text and str(a) in text and str(hi) in text
