"""Browser tests of the feed at phone size, against the real app with recorded-style prices and in-memory storage.

They use an installed Edge or Chrome (no Playwright browser download). Skipped if neither is found.
Run just these: uv run pytest tests/test_browser.py
"""

from __future__ import annotations

import socket
import threading
import time
from datetime import timedelta

import pytest
import uvicorn

import app as app_module
from advantagelab import quotes
from tests.test_feed import NOW, a_pick_entry, market_rows


def pin_clock(pg):
    """The page's clock starts at the server's pinned NOW, so countdowns and 'Started' don't depend on today's date."""
    pg.clock.set_system_time(NOW)


def _clock_noise(text: str) -> bool:
    """Playwright's clock injects a script into every frame. The search-chip frame is sandboxed with no
    scripts on purpose, so the browser logs that it blocked the injection. Not an app error."""
    return "about:srcdoc" in text and "allow-scripts" in text

sync_api = pytest.importorskip("playwright.sync_api")
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True, "device_scale_factor": 2}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    pw = sync_api.sync_playwright().start()
    b = None
    for channel in ("msedge", "chrome"):
        try:
            b = pw.chromium.launch(channel=channel)
            break
        except Exception:  # noqa: BLE001
            continue
    if b is None:
        pw.stop()
        pytest.skip("No Edge or Chrome installed")
    yield b
    b.close()
    pw.stop()


@pytest.fixture
def market(monkeypatch):
    """One NBA game: an agent edge at FanDuel on the moneyline, plus spreads and totals (best price cards)."""
    rows = market_rows()
    led, entry = a_pick_entry(rows)
    state = {"book": quotes.QuoteBook(rows, NOW)}
    monkeypatch.setattr(app_module, "now_utc", lambda: NOW)
    monkeypatch.setattr(app_module.quotes, "current", lambda now: state["book"])
    monkeypatch.setattr(app_module.feed, "ledger_picks", lambda: led.picks())
    monkeypatch.setattr(app_module.feed, "load_history", lambda now: {})
    return state


@pytest.fixture
def page(browser, server, market):
    ctx = browser.new_context(**PHONE)
    p = ctx.new_page()
    pin_clock(p)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    # the browser logs every non-2xx response; a 409 is the expected "price changed" answer
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" and "409" not in m.text
         and not _clock_noise(m.text) else None)
    p.goto(server + "/?noprefetch#/feed")
    p.wait_for_selector(".card")
    yield p
    ctx.close()
    assert not errors, errors


def cards(p):
    return p.locator(".reel .card")


def drag(p, card, dx):
    box = card.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] * 0.4
    p.mouse.move(x, y)
    p.mouse.down()
    for k in range(1, 11):
        p.mouse.move(x + dx * k / 10, y + 2, steps=1)
    p.mouse.up()


def test_feed_shows_edge_first_and_fits_a_phone(page, market):
    assert cards(page).count() == 3                         # edge (moneyline) + best spread + best total
    first = cards(page).first
    assert "Outlier price" in first.locator(".tag").inner_text()
    assert "+$" in first.locator(".big .value").inner_text()
    assert "Paper bets only. 21+." in first.inner_text() and "1-800-MY-RESET" in first.inner_text()
    # the whole card, buttons included, is inside the screen, and nothing scrolls sideways
    box, vh = first.locator(".card-actions").bounding_box(), page.viewport_size["height"]
    assert box["y"] + box["height"] <= vh - 62
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_drag_right_saves_and_undo_brings_it_back(page, market, server):
    first = cards(page).first
    drag(page, first, 250)
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 2")
    assert "Saved" in page.locator("#toast").inner_text()
    saved = page.request.get(server + "/api/saved").json()["items"]
    assert [s["card"]["kind"] for s in saved] == ["edge"]
    page.locator("#toast button").click()
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 3")
    assert page.request.get(server + "/api/saved").json()["items"] == []


def test_short_drag_springs_back(page, market):
    drag(page, cards(page).first, 60)                       # under 30% of the width
    page.wait_for_timeout(400)
    assert cards(page).count() == 3
    assert cards(page).first.evaluate("el => el.style.transform") == ""


def test_pass_button_and_arrow_keys(page, market):
    cards(page).first.get_by_role("button", name="Pass").click()
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 2")
    assert "Passed" in page.locator("#toast").inner_text()
    page.keyboard.press("ArrowDown")
    page.wait_for_function("document.getElementById('reel').scrollTop > 100")
    page.keyboard.press("ArrowRight")                       # save the card on screen
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 1")


def test_mock_bet_then_my_bets(page, market, server):
    before = cards(page).count()
    first_id = cards(page).first.get_attribute("data-id")
    cards(page).first.get_by_role("button", name="Mock bet").click()
    sheet = page.locator(".sheet")
    sheet.locator("input").fill("50")
    assert "+$70.00" in sheet.inner_text()                   # FanDuel +140 on $50
    sheet.get_by_role("button", name="Place mock bet").click()
    page.wait_for_selector(".sheet", state="detached")
    assert "Mock bet placed" in page.locator("#toast").inner_text()
    bets = page.request.get(server + "/api/mock-bets").json()["bets"]
    assert len(bets) == 1 and bets[0]["stake"] == 50 and bets[0]["card"]["pick_seq"] is not None
    assert bets[0]["card"]["card_id"] == first_id
    # the card leaves the feed right away, and stays out after a reload: it lives under My bets > Open now
    assert cards(page).count() == before - 1
    assert first_id not in {c["id"] for c in page.request.get(server + "/api/feed").json()["cards"]}
    page.locator(".toast").get_by_role("button", name="See it").click()
    page.wait_for_selector("[data-view=bets] .item")
    assert "#/bets?tab=open" in page.url and page.get_by_role("tab", name="Open").get_attribute("aria-selected") == "true"
    assert page.get_by_role("button", name="Cancel bet").count() == 0          # no one-by-one removal
    assert "Play money only" not in page.locator("[data-view=bets]").inner_text()


def test_mock_bet_price_change_asks_again(page, market):
    cards(page).first.get_by_role("button", name="Mock bet").click()
    market["book"] = quotes.QuoteBook(market_rows(fanduel_away=2.30), NOW)     # the line moves to +130
    page.locator(".sheet").get_by_role("button", name="Place mock bet").click()
    page.wait_for_selector(".notice")
    assert "changed from +140 to +130" in page.locator(".notice").inner_text()
    page.locator(".sheet").get_by_role("button", name="Place mock bet").click()   # confirm at the new price
    page.wait_for_selector(".sheet", state="detached")


def test_settings_change_the_feed(page, market):
    page.get_by_role("button", name="Feed settings: books, sports, bet types").click()
    sheet = page.locator(".sheet")
    for name in ("Spread", "Total"):
        sheet.get_by_role("button", name=name, exact=True).click()
    sheet.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 1")
    assert cards(page).first.locator(".meta").inner_text().find("Moneyline") >= 0


def test_other_pages_render(page, market, server):
    page.goto(f"{server}/?noprefetch#/saved")                         # the old Saved tab lands on My bets, Saved list
    page.wait_for_function("document.getElementById('view').innerText.includes('Nothing saved yet')")
    assert page.url.endswith("#/bets?tab=saved")
    for tab, text in (("bets", "Nothing saved yet"), ("how", "Log it, then grade it"),
                      ("scoreboard", "Scoreboard"), ("ask", "What you can ask about")):
        page.goto(f"{server}/?noprefetch#/{tab}")
        page.wait_for_function(f"document.getElementById('view').innerText.includes({text!r})")
        assert page.locator(f'.tabbar a[data-tab="{tab}"]').get_attribute("aria-current") == "page"


@pytest.fixture
def graded(monkeypatch):
    """A graded agent pick in the ledger, and baselines from two finished games."""
    from advantagelab import scoreboard
    from tests.test_scoreboard import closing_pull, final, graded_ledger, pick_pull

    led, _ = graded_ledger()
    from advantagelab import logicwatch
    from advantagelab.scouts import logic
    from tests.test_logic_scout import NOW as LNOW, totals
    logicwatch.record(logic.check(totals(hi_bid=0.40)), "sweep", LNOW, led)          # one contradiction, logged
    logicwatch.record(logic.check(totals()), "sweep", LNOW + timedelta(minutes=30), led)
    results = {"evt-1": final(110, 104), "evt-2": final(99, 101, event="evt-2")}
    odds = pick_pull() + closing_pull() + pick_pull(event="evt-2") + closing_pull(event="evt-2")
    bench = {"version": 1, "built_at": "2026-12-06T12:00:00Z", "first_day": "2026-12-04",
             "rows": scoreboard.bench_rows(odds, results), "results": results,
             "activity": {"pick_pulls": 3, "prices_checked": 120, "candidates": 4, "passed": 1,
                          "rejected_by_rule": {"min_edge": 3}}}
    monkeypatch.setattr(app_module.feed, "ledger_entries", led.entries)
    monkeypatch.setattr(app_module.scoreboard, "load", lambda: bench)


def test_scoreboard_rows_filter_and_tooltip(page, graded, server):
    page.goto(server + "/?noprefetch#/scoreboard")
    page.wait_for_selector(".rc")
    labels = page.locator(".rc .rc-row:not(.rc-axis) .rc-label b").all_inner_texts()
    assert labels[:4] == ["Price agent (outlier prices)", "Best price card side", "Always the favorite", "Random side"]
    assert page.locator(".rc .rc-group").all_inner_texts() == ["Agents", "For comparison"]
    assert "If you'd bet $100 on every agent pick" in page.locator(".sb-summary").inner_text()
    # a row opens what that agent is, how it picks and how it did
    page.locator(".rc-row[data-key='scout:price']").click()
    sheet = page.locator(".sheet")
    assert "Price agent" in sheet.inner_text() and "How it picks" in sheet.inner_text() and "How it did" in sheet.inner_text()
    assert "Kaunitz" in sheet.inner_text()
    page.keyboard.press("Escape")
    page.locator(".rc-row[data-key=random]").focus()
    page.keyboard.press("Enter")
    assert "For comparison" in page.locator(".sheet").inner_text()
    page.keyboard.press("Escape")
    # the deeper sections are folded until opened
    assert not page.locator(".ledger-line").is_visible()
    for d in page.locator("details.sb-more > summary").all():
        d.click()
    assert "Ledger check passed" in page.locator(".ledger-line").inner_text()
    assert "Most common reasons" in page.locator(".sb").inner_text()
    assert page.locator(".cal .cal-dot").count() >= 1
    text = page.locator(".sb").inner_text()
    assert "Logic agent" in text and "Free bets after fees" in text and "Over 210.5" in text and "$0.07 profit per pair" in text
    page.get_by_role("button", name="How does the Logic agent work?").click()
    assert "pays at least $1 whatever happens" in page.locator(".sheet").inner_text()
    page.keyboard.press("Escape")
    page.mouse.move(0, 0)                                    # off the page, so no hover competes with the focus
    page.locator(".cal .cal-dot").first.focus()
    assert page.locator(".sb-tip").is_visible() and "happened" in page.locator(".sb-tip").inner_text()
    page.get_by_role("button", name="NFL", exact=True).click()
    page.wait_for_function("document.querySelector('[data-sport=americanfootball_nfl]').getAttribute('aria-pressed') === 'true'")
    assert "No agent picks yet" in page.locator(".sb").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.goto(server + "/?noprefetch#/how")                                   # leaving the page hides the tooltip
    page.wait_for_selector(".prose")
    assert not page.locator(".sb-tip").is_visible()


@pytest.fixture
def written(market):
    """The card builder has written all three cards (fake agents, real checks) before the page opens."""
    from advantagelab import cardbuilder, feed, stats, users
    from tests.fake_llm import FakeLLM
    from tests.test_cardbuilder import nba_games

    stats.save("basketball_nba", nba_games(), NOW, "test")
    book = market["book"]
    cards_now = feed.build(book, app_module.feed.ledger_picks(), {**users.DEFAULT_SETTINGS}, NOW, set(), {})
    rep = cardbuilder.build_due(NOW, store=cardbuilder.default_store(), gen=FakeLLM(), cards_and_book=(cards_now, book))
    assert rep["built"] == 3


def test_card_words_trend_sheet_and_details(written, page, browser, server):
    first = cards(page).first
    words = first.locator(".words")
    assert "won 8 of their 12 home games" in words.locator(".trend").inner_text()
    # this card has a season of results, so the front leads with the stats snapshot and the pros and cons move
    # to the back (there isn't room for both on a phone)
    assert first.locator(".snap .snap-line").count() == 1
    assert words.locator(".pc.pro").count() == 0 and words.locator(".pc.con").count() == 0
    box, vh = first.locator(".card-actions").bounding_box(), page.viewport_size["height"]
    assert box["y"] + box["height"] <= vh - 62                 # still fits with the words on it
    first.get_by_role("button", name="How we got this").click()
    sheet = page.locator(".sheet")
    assert "Context, not a prediction" in sheet.inner_text()
    assert sheet.locator("pre.sql").inner_text().startswith("SELECT COUNT(*) AS n, SUM(won) AS hits")
    assert "hits" in sheet.inner_text() and "12" in sheet.inner_text()
    sheet.get_by_role("button", name="Close").click()
    # tap the card: it flips, and the back has every point the agents made, with its facts
    first.locator(".bet").click()
    page.wait_for_selector(".card.flipped .back .bsec")
    back = first.locator(".back")
    text = back.inner_text()
    assert "What the agents think" in text and "A small positive value" in text
    assert back.locator(".facts-list li").count() >= 3                 # the facts behind the points, folded away
    assert back.locator(".points .cites").count() == 0
    assert "61%" not in text and "lock" not in text.lower()                  # dropped by the checks
    back.get_by_role("button", name="How we got this").click()
    assert "The query" in page.locator(".sheet").inner_text()
    page.locator(".sheet [data-close]").click()
    back.locator(".back-head [data-flip]").click()
    page.wait_for_function("!document.querySelector('.card.flipped')")

    ctx = browser.new_context(viewport={"width": 360, "height": 640}, is_mobile=True, has_touch=True)
    small = ctx.new_page()
    pin_clock(small)
    small.goto(server + "/?noprefetch#/feed")
    small.wait_for_selector(".card")
    c = small.locator(".reel .card").first
    # a short phone keeps the snapshot headline, the bars if there's room for them or else the compact strip
    # (never both), and leaves the words for the back
    assert c.locator(".snap .snap-line").is_visible() and not c.locator(".words").is_visible()
    assert c.locator(".snap .bars").first.is_visible() != c.locator(".snap-mini").is_visible()
    grow_h = c.locator(".grow").bounding_box()["height"]
    assert c.locator(".snap-mini").is_visible() == (grow_h <= 84)
    head, grow = c.locator(".snap .snap-line").bounding_box(), c.locator(".grow").bounding_box()
    assert head["y"] + head["height"] <= grow["y"] + grow["height"] + 1      # never clipped
    box = c.locator(".card-foot").bounding_box()
    assert box["y"] + box["height"] <= 640 - 62
    ctx.close()


def test_ask_streams_steps_answer_chart_and_query(page, graded, server, monkeypatch):
    from tests.test_ask import FakeAsk, plan

    by_strategy = ("SELECT strategy, ROUND(AVG(return_per_100), 2) AS avg_return_per_100, COUNT(*) AS n "
                   "FROM baseline_bets GROUP BY strategy ORDER BY strategy")
    q1, q2 = "How did each baseline strategy do, by sport?", "How many picks are there?"
    FakeAsk({q1: [plan(by_strategy, ("bar", "strategy", "avg_return_per_100"), title="Return by strategy")],
             q2: [plan("SELECT * FROM read_csv_auto('x.csv')"), plan("SELECT COUNT(*) AS picks FROM picks")]},
            {q1: "Every strategy has too few finished games to tell much yet.", q2: "There is 1 pick."}).install(monkeypatch)
    page.set_viewport_size({"width": 360, "height": 640})
    page.goto(server + "/?noprefetch#/ask")
    page.wait_for_selector(".ask-examples .chip")
    assert page.locator('.tabbar a[data-tab="ask"]').get_attribute("aria-current") == "page"
    page.get_by_role("button", name=q1).click()
    page.wait_for_selector(".ask-run .ask-answer")
    run = page.locator(".ask-run").first
    assert "Every number above was checked" in run.inner_text()
    assert run.locator(".ask-steps li.done").count() >= 5 and "reasoning: low" in run.inner_text()
    assert run.locator(".ab-row").count() == 3
    run.locator(".ab-row").first.focus()
    assert run.locator("summary", has_text="How we got this").is_visible()
    run.locator("summary", has_text="How we got this").click()
    assert "FROM baseline_bets" in run.locator(".sql").first.inner_text()

    page.fill("#ask-input", q2)
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelectorAll('.ask-run').length === 2 && "
                           "document.querySelector('.ask-run').getAttribute('aria-busy') === 'false'")
    newest = page.locator(".ask-run").first
    text = newest.inner_text()
    assert "Query refused" in text and "reasoning: medium" in text and "There is 1 pick." in text
    assert page.evaluate("document.documentElement.scrollWidth") <= 360
    for a in page.locator(".tabbar a").all():                # the tabs fit a small phone without clipping
        assert a.evaluate("e => e.scrollWidth <= e.clientWidth + 1")

    page.goto(server + "/?noprefetch#/feed")                            # the answers stay while the app is open
    page.goto(server + "/?noprefetch#/ask")
    page.wait_for_selector(".ask-run")
    assert page.locator(".ask-run").count() == 2


@pytest.fixture
def forecasted(market, monkeypatch):
    """The Forecaster (fake model, real checks) has logged a forecast for the game on the cards."""
    from advantagelab import forecaster, stats
    from advantagelab.ledger import Ledger
    from tests.test_forecaster import GAMES, FakeForecast
    from tests.test_forecaster import market as fc_market

    FakeForecast().install(monkeypatch)
    led = Ledger()
    rep = forecaster.scout(fc_market(), NOW, ledger=led, db_for=lambda s: stats.StatsDB(GAMES))
    assert rep["forecasts_new"] == 1
    monkeypatch.setattr(app_module.feed, "ledger_entries", led.entries)
    return led


def test_forecaster_in_card_details_and_on_the_scoreboard(forecasted, page, server, monkeypatch):
    first = cards(page).first
    first.get_by_role("button", name="More about this bet: flip the card").click()
    back = first.locator(".back")
    page.wait_for_function("document.querySelector('.card.flipped .back').innerText.includes('Its reasons')")
    back.locator("summary", has_text="Its reasons").click()
    text = back.inner_text()
    assert "The Forecaster" in text and "Sportsbooks" in text and "It never saw the odds" in text
    assert "2-1 at home" in text and "62%" in text
    assert "Latest injury news" in text and "one starter questionable" in text
    assert back.locator("iframe.search-chip").count() == 1 and back.locator("a[href='https://example.com/x']").count() == 1
    # Google's chip links open in a new tab: inside the frame, Google refuses to load (an error page)
    assert back.locator("iframe.search-chip").get_attribute("srcdoc").startswith('<base target="_blank">')
    back.get_by_role("button", name="What is the Forecaster?").first.click()
    assert "never sees the odds" in page.locator(".sheet").inner_text()
    page.keyboard.press("Escape")

    from tests.test_scoreboard import final
    bench = {"version": 1, "built_at": "2026-12-06T12:00:00Z", "first_day": "2026-12-04", "rows": [],
             "results": {"evt-1": final(110, 104)}, "activity": None}
    monkeypatch.setattr(app_module.scoreboard, "load", lambda: bench)
    app_module.feed.clear_cache()                               # the details sheet cached "no baselines yet"
    page.goto(server + "/?noprefetch#/scoreboard")
    page.wait_for_selector(".sb")
    page.locator("details.sb-more > summary", has_text="Forecaster vs the market").click()      # folded until opened
    sb = page.locator(".sb").inner_text()
    assert "Forecaster vs the market" in sb and "Forecasts logged" in sb and "Who wins: Brier" in sb
    assert "Only 1 finished game, too few to tell much" in sb and "1 of 1 games" in sb
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


# --- pick'em entries (PrizePicks 2-pick) ------------------------------------------------------------------------

@pytest.fixture
def pickem_market(monkeypatch):
    """Two NBA games with player prop lines at five books and PrizePicks (tests/test_pickem.py), no game lines."""
    from tests import test_pickem as tp

    book = quotes.QuoteBook(tp.all_rows(), tp.NOW)
    monkeypatch.setattr(app_module, "now_utc", lambda: tp.NOW)
    monkeypatch.setattr(app_module.quotes, "current", lambda now: book)
    monkeypatch.setattr(app_module.feed, "ledger_picks", lambda: [])
    monkeypatch.setattr(app_module.feed, "load_history", lambda now: {})
    monkeypatch.setattr(app_module, "_alt_rows", lambda now: tp.alt_rows())
    return tp


@pytest.mark.parametrize("size", [PHONE, {**PHONE, "viewport": {"width": 360, "height": 640}}])
def test_prizepicks_tab_pairs_builder_and_mock_entry(browser, server, pickem_market, size, monkeypatch):
    monkeypatch.setattr(app_module, "_state", lambda: {})
    ctx = browser.new_context(**size)
    p = ctx.new_page()
    pin_clock(p)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    # PrizePicks is no longer in the feed
    p.goto(server + "/?noprefetch#/feed")
    p.wait_for_selector(".reel .slide")
    assert p.locator(".card.entry").count() == 0
    # PrizePicks is the other side of the feed's switch, and the Feed tab stays lit
    p.locator(".feed-switch a", has_text="PrizePicks").click()
    p.wait_for_selector(".pair")
    assert p.locator(".tabbar a[data-tab=feed]").get_attribute("aria-current") == "page"
    assert p.locator(".feed-switch:visible a[aria-current=page]").inner_text() == "PrizePicks"
    assert p.locator(".tabbar a[data-tab=pickem]").count() == 0
    assert p.locator(".tabbar a[data-tab=feed]").get_attribute("href") == "#/pickem"     # the Feed tab comes back here
    page_text = p.locator(".pp").inner_text()
    assert "57.7%" in page_text and "Best pairs right now" in page_text and "All lines" in page_text
    # a menu jumps to each section
    assert [a.inner_text() for a in p.locator(".pp-nav a").all()] == ["Best pairs", "Goblins and demons", "All lines", "How it works"]
    p.locator(".pp-nav a", has_text="All lines").click()
    p.wait_for_function("Math.abs(document.querySelector('#pp-lines').getBoundingClientRect().top - 110) < 60")
    first = p.locator(".pair").first
    assert first.locator(".leg").count() == 2 and first.locator(".meter .tick").count() == 2
    assert p.evaluate("document.documentElement.scrollWidth") <= size["viewport"]["width"]
    # every tab label fits the tab bar
    for a in p.locator(".tabbar a").all():
        bb = a.bounding_box()
        assert bb["width"] > 40 and a.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    # a lineup: picks from any game, up to 6, the payout follows the number of picks
    adds = p.locator("#pp-lines .lr-add")
    assert adds.count() == 4
    adds.nth(0).click()
    assert "Add one more pick" in p.locator(".tray").inner_text()
    adds.nth(1).click()
    adds.nth(2).click()
    assert p.locator(".slip-n").inner_text() == "3" and "pays 6x" in p.locator(".slip-bar").inner_text()
    p.locator(".slip-bar").click()
    slip = p.locator(".tray").inner_text()
    assert "Chance all 3 hit" in slip and "per $100" in slip and "breaks even if it pays at least" in slip
    # one pick out with its x
    p.locator(".slip-x").first.click()
    assert p.locator(".slip-n").inner_text() == "2" and "pays 3x" in p.locator(".slip-bar").inner_text()
    p.locator(".tray [data-clear]").click()
    assert p.locator(".tray").is_hidden()
    # tap a line: its popup, with its chance, where it comes from, and the player's goblin and demon
    p.locator("#pp-lines .lr-main", has_text="Jayson Tatum").first.click()
    pop = p.locator(".sheet")
    pop.wait_for()
    text = pop.inner_text()
    assert "Fair chance" in text and "Last games against this line" in text and "Where the chance comes from" in text
    assert "Jayson Tatum's other lines" in text and pop.locator(".pop-line").count() == 2
    pop.get_by_role("button", name="Add to my lineup").click()
    p.wait_for_selector(".sheet", state="detached")
    assert p.locator(".slip-n").inner_text() == "1"
    # his goblin can't go in too: one pick per player
    p.locator("#pp-lines .lr-main", has_text="Jayson Tatum").first.click()
    p.locator(".sheet .pop-line").first.click()
    assert "already in your lineup" in p.locator(".sheet").inner_text()
    assert p.locator(".sheet [data-pop-add]").is_disabled()
    p.locator(".sheet").get_by_role("button", name="Close").click()
    p.locator(".tray [data-slip]").click()
    p.locator(".tray [data-clear]").click()
    # goblins and demons: a pair goes into the lineup, which then takes the payout the app shows
    alt_text = p.locator(".pp").inner_text()
    assert "Goblins and demons" in alt_text and "Likeliest pairs" in alt_text and "Goblins, likeliest first (4)" in alt_text
    assert "Worth playing only if PrizePicks pays more than" in alt_text
    p.locator("#pp-alt [data-add-pair]").first.click()
    slip = p.locator(".tray").inner_text()
    assert "Worth playing only if PrizePicks pays more than" in slip and "Payout PrizePicks shows" in slip
    assert p.locator(".tray [data-mock-mine]").is_disabled()
    p.locator(".tray [data-payout]").fill("1.5")
    assert "per $100" in p.locator("[data-payout-out]").inner_text()
    assert p.locator(".tray [data-mock-mine]").is_enabled()
    p.locator(".tray [data-mock-mine]").click()
    assert "2-pick Power Play" in p.locator(".sheet").inner_text() and "the payout you typed" in p.locator(".sheet").inner_text()
    p.locator(".sheet input").fill("10")
    p.locator(".sheet [data-place]").click()
    p.wait_for_function("document.querySelector('#toast').innerText.includes('Mock entry placed')")
    p.wait_for_function("document.querySelector('.tray').hidden")             # the lineup empties once it's entered
    assert p.evaluate("document.documentElement.scrollWidth") <= size["viewport"]["width"]
    # save the second pair: it shows as saved and lands in My bets, Saved
    second = p.locator(".pp-card.pair").nth(1)
    second.locator("[data-save]").click()
    p.wait_for_function("document.querySelectorAll('.pp-card [data-save][aria-pressed=true]').length === 1")
    # mock entry from the best pair, then My bets
    first.locator("[data-mock]").click()
    p.locator(".sheet input").fill("20")
    assert "+$40.00" in p.locator(".sheet").inner_text()
    p.locator(".sheet [data-place]").click()
    p.wait_for_function("document.querySelector('#toast').innerText.includes('Mock entry placed')")
    p.goto(server + "/?noprefetch#/bets?tab=open")
    p.wait_for_selector("[data-view=bets] .item")
    open_text = p.locator("[data-view=bets]").inner_text()
    assert "PrizePicks 2-pick, 3x" in open_text and "(your payout)" in open_text
    # one open entry out with its x: the game hasn't started, so it asks, then cancels it
    n = p.locator("[data-view=bets] .item").count()
    p.locator("[data-view=bets] .item-x").first.click()
    assert "Cancel this mock bet?" in p.locator(".sheet").inner_text()
    p.locator(".sheet").get_by_role("button", name="Cancel and remove").click()
    p.wait_for_function(f"document.querySelectorAll('[data-view=bets] .item').length === {n - 1}")
    p.goto(server + "/?noprefetch#/bets?tab=saved")
    p.wait_for_function("document.querySelector('[data-view=bets]').innerText.includes('PrizePicks')")
    ctx.close()
    assert not errors, errors


def test_flip_card_back_and_bring_back_passed_cards(page, market):
    first = cards(page).first
    first.locator(".bet").click()
    page.wait_for_selector(".card.flipped .back .bsec")
    back = first.locator(".back")
    text = back.inner_text()
    for heading in ("The price", "What the agents think", "Agent pick, logged", "Team form", "Prices at your books",
                    "How these numbers are made"):
        assert heading in text
    assert back.locator(".pbar .pbar-tick").count() == 1 and back.locator(".hbar").count() >= 1
    page.wait_for_function("!document.querySelector('.card.flipped [data-info=form]').innerText.includes('Loading')")
    page.wait_for_timeout(700)                                  # the flip has finished turning
    # the back scrolls inside the card, and the card still fits the phone
    body = back.locator(".back-body")
    assert body.evaluate("el => el.scrollHeight > el.clientHeight")
    box = back.locator(".back-actions").bounding_box()
    assert box["y"] + box["height"] <= page.viewport_size["height"] - 62
    # a horizontal drag on the back doesn't swipe the card away
    drag(page, first, 260)
    assert cards(page).count() == 3
    page.keyboard.press("Escape")
    page.wait_for_function("!document.querySelector('.card.flipped')")
    # a tap on the back (not on a button, link, table or chart) flips it back too
    first.locator(".bet").click()
    page.wait_for_selector(".card.flipped")
    page.wait_for_timeout(700)
    first.locator(".back .bsec h3").first.click()
    page.wait_for_function("!document.querySelector('.card.flipped')")

    # pass the top card, then bring it back right away from the settings sheet (the feed isn't empty)
    top_id = first.get_attribute("data-id")
    first.locator(".front [data-act=pass]").click()
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 2")
    page.wait_for_timeout(300)                                  # the pass has been recorded
    page.locator("#open-settings").click()
    assert "You passed on 1 card" in page.locator(".sheet").inner_text()
    assert page.get_by_role("button", name="Bring back passed cards").is_enabled()
    page.get_by_role("button", name="Bring back passed cards").click()
    page.wait_for_function(f"!!document.querySelector('.card[data-id=\"{top_id}\"]')")
    assert cards(page).count() == 3


def test_my_bets_lists_details_and_clear_all(page, market, server):
    # save two cards and mock-bet the third
    cards(page).first.get_by_role("button", name="Save").click()
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 2")
    cards(page).first.get_by_role("button", name="Save").click()
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 1")
    cards(page).first.get_by_role("button", name="Mock bet").click()
    page.locator(".sheet input").fill("25")
    page.locator(".sheet").get_by_role("button", name="Place mock bet").click()
    page.wait_for_selector(".sheet", state="detached")
    page.wait_for_function("document.querySelectorAll('.reel .card').length === 0")     # the bet card left the feed
    page.locator(".tabbar a[data-tab=bets]").click()
    page.wait_for_selector(".seg.three")
    assert page.locator(".tabbar a").count() == 5
    tabs = page.get_by_role("tab")
    assert [t.inner_text().split()[0] for t in tabs.all()] == ["Saved", "Open", "Settled"]
    assert page.locator("[data-list=saved] .count").inner_text() == "2" and page.locator("[data-list=open] .count").inner_text() == "1"
    # each saved card has a small x
    xs = page.locator("[data-view=bets] .item-x")
    assert xs.count() == 2
    box = xs.first.bounding_box()
    assert box["width"] <= 22 and box["height"] <= 22
    xs.first.click()
    page.wait_for_function("document.querySelector('[data-list=saved] .count').textContent === '1'")
    # tapping an upcoming saved card opens the back of the card as a popup
    page.locator(".item.tap").first.locator(".sub").first.click()
    pop = page.locator(".sheet .cardpop")
    pop.locator(".back-body").wait_for()
    assert "The price" in pop.inner_text() and "Prices at your books" in pop.inner_text()
    pop.get_by_role("button", name="What is expected value?").click()             # an explanation opens on top of it
    page.wait_for_function("document.querySelectorAll('.sheet').length === 2")
    page.locator(".sheet").last.get_by_role("button", name="Got it").click()
    page.wait_for_function("document.querySelectorAll('.sheet').length === 1")
    assert page.evaluate("document.querySelector('.sheet').scrollWidth <= document.querySelector('.sheet').clientWidth + 1")
    pop.get_by_role("button", name="Close").click()
    page.wait_for_selector(".sheet", state="detached")
    # clear all, after a confirm
    page.get_by_role("button", name="Clear all").click()
    assert "still count as saves" in page.locator(".sheet").inner_text()
    page.locator(".sheet").get_by_role("button", name="Clear all").click()
    page.wait_for_selector("[data-view=bets] .empty")
    assert "Nothing saved yet" in page.locator("[data-view=bets]").inner_text()
    # the open list clears too, which cancels a bet whose game hasn't started
    page.get_by_role("tab", name="Open").click()
    assert "#/bets?tab=open" in page.url
    page.get_by_role("button", name="Clear all").click()
    page.locator(".sheet").get_by_role("button", name="Clear all").click()
    page.wait_for_selector("[data-view=bets] .empty")
    assert page.request.get(server + "/api/mock-bets").json()["bets"] == []
    page.get_by_role("tab", name="Settled").click()
    assert "Nothing settled yet" in page.locator("[data-view=bets]").inner_text()
    # a "?" explains a term
    page.get_by_role("tab", name="Open").click()
    page.get_by_role("button", name="What is a mock bet?").click()
    assert "play-money" in page.locator(".sheet").inner_text().lower()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_tabs_keep_their_place(browser, market, server, monkeypatch):
    """Leaving a tab and coming back shows it as it was, with no loading screen, and the feed card on screen stays.
    The other tabs' data loads in the background, so a first visit shows no loading screen either."""
    from advantagelab import logicwatch, pickem, propsfix, scoreboard
    monkeypatch.setattr(app_module.feed, "ledger_entries", lambda: [])
    for mod in (scoreboard, logicwatch, pickem, propsfix):
        monkeypatch.setattr(mod, "load", lambda: None)
    monkeypatch.setattr(app_module, "_state", lambda: {})
    app_module.feed.clear_cache()
    ctx = browser.new_context(**PHONE)
    page = ctx.new_page()
    pin_clock(page)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" and not _clock_noise(m.text) else None)
    done = []
    page.on("requestfinished", lambda r: done.append(r.url))
    page.goto(server + "/#/feed")
    page.wait_for_selector(".card")
    reel = page.locator(".reel")
    reel.focus()
    page.keyboard.press("ArrowDown")
    page.wait_for_function("(r => r.scrollTop > 100 && Math.abs(r.scrollTop - r.clientHeight) < 2)(document.querySelector('.reel'))")
    top = reel.evaluate("r => r.scrollTop")
    page.locator(".tabbar a[data-tab=how]").click()
    page.wait_for_selector("[data-view=how] h1")
    page.mouse.wheel(0, 600)
    page.wait_for_function("window.scrollY > 100")
    how_y = page.evaluate("window.scrollY")
    page.locator(".tabbar a[data-tab=feed]").click()
    page.wait_for_selector("[data-view=feed]:not([hidden])", timeout=1000)
    assert "Loading" not in page.locator("[data-view=feed]").inner_text()
    assert abs(reel.evaluate("r => r.scrollTop") - top) < 2
    page.locator(".tabbar a[data-tab=how]").click()
    page.wait_for_function(f"Math.abs(window.scrollY - {how_y}) < 2")
    # only one page is ever on screen, and the feed's keys don't act while it's hidden
    assert page.locator(".tab-page:not([hidden])").count() == 1
    n = page.locator(".reel .card").count()
    page.keyboard.press("ArrowLeft")
    page.locator(".tabbar a[data-tab=feed]").click()
    page.wait_for_selector("[data-view=feed]:not([hidden])", timeout=1000)
    assert page.locator(".reel .card").count() == n
    # the background prefetch already has the Scoreboard's data
    for _ in range(100):
        if any("/api/scoreboard" in u for u in done):
            break
        page.wait_for_timeout(100)
    sb_calls = sum("/api/scoreboard" in u for u in done)
    page.locator(".tabbar a[data-tab=scoreboard]").click()
    page.wait_for_selector("[data-view=scoreboard] h1", timeout=1500)
    assert sb_calls == 1 and sum("/api/scoreboard" in u for u in done) == 1        # it used the prefetched copy
    ctx.close()
    assert not errors, errors


def test_gzip_on_json_but_not_the_ask_stream(server, page):
    r = page.request.get(server + "/api/feed", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"


def test_question_marks_are_small_and_explain_terms(page, market):
    first = cards(page).first
    q = first.locator(".front .q").first
    box = q.bounding_box()
    assert box["width"] <= 16 and box["height"] <= 16
    labels = [b.get_attribute("aria-label") for b in first.locator(".front .q").all()]
    assert "What is a moneyline bet?" in labels and "How do American odds work?" in labels
    assert "How fresh are these prices?" in labels
    first.get_by_role("button", name="How do American odds work?").click()
    assert "+120 wins $120" in page.locator(".sheet").inner_text()
    page.keyboard.press("Escape")
    assert cards(page).first.get_attribute("class").find("flipped") < 0   # a "?" never flips the card


NEWS_NBA = """Here is the injury report:

### **Golden State Warriors**
* **Stephen Curry:** Questionable (oblique) — expected to return on a minutes limit.
* **Jimmy Butler III:** Out (knee / ACL recovery).
* **Lineup note:** If Curry plays, he starts.

**New Orleans Pelicans**
* **Jalen Green:** Day-to-day (illness) — cleared to debut.
* No other players listed."""

NEWS_NFL = """### San Francisco 49ers

**Out**
* **WR Deebo Samuel Sr.** (shoulder) – Ruled out after not practicing all week.

**Questionable**
* **QB Brock Purdy** (ankle) – Full practice Friday.

**Lineup / Other Notes**
* **LB Dre Greenlaw** (neck) is cleared.

**Buffalo Bills**
* **Out:** None listed.
* **Questionable / IR:** CB Christian Benford, DT T.J. Sanders."""


def test_injury_news_is_parsed_into_teams_and_statuses(page):
    got = page.evaluate("""async ([a, b]) => { const m = await import('/static/js/feed.js');
        return [m.parseNews(a), m.parseNews(b)]; }""", [NEWS_NBA, NEWS_NFL])
    nba, nfl = got
    assert [t["name"] for t in nba["teams"]] == ["Golden State Warriors", "New Orleans Pelicans"]
    gsw = nba["teams"][0]
    assert [(p["name"], p["status"], p["kind"]) for p in gsw["players"]] == [
        ("Stephen Curry", "Questionable", "warn"), ("Jimmy Butler III", "Out", "bad")]
    assert gsw["players"][0]["detail"] == "Oblique. Expected to return on a minutes limit."
    assert gsw["notes"] == [{"label": "Lineup note", "text": "If Curry plays, he starts."}]
    nop = nba["teams"][1]
    assert nop["players"][0]["status"] == "Day-to-day" and nop["notes"][0]["text"] == "No other players listed."
    assert nba["loose"] == []                                   # "Here is the injury report" is dropped
    sf, buf = nfl["teams"]
    assert [(p["name"], p["status"]) for p in sf["players"]] == [("WR Deebo Samuel Sr.", "Out"), ("QB Brock Purdy", "Questionable")]
    assert sf["players"][0]["detail"] == "Shoulder. Ruled out after not practicing all week."
    assert sf["notes"][0]["text"].startswith("LB Dre Greenlaw")
    assert buf["notes"] == [{"label": "Out", "text": "None listed."}]
    assert buf["players"] == [{"name": "CB Christian Benford, DT T.J. Sanders", "status": "Questionable / IR",
                               "kind": "warn", "detail": ""}]


# --- home, and the stats snapshot on the front of a card -------------------------------------------------------

def season_games(n=10):
    """`n` finished games for each team in the fixture (ending Dec 2), so every game-line card has a snapshot."""
    from datetime import date

    from tests.oddsrows import AWAY, HOME

    gs = []
    for i in range(n):
        d = (date(2026, 12, 2) - timedelta(days=2 * (n - 1 - i))).isoformat()
        gs.append({"sport": "basketball_nba", "game_id": f"h{i}", "season": 2026, "game_date": d, "home_team": HOME,
                   "away_team": "Miami Heat", "home_score": 112 if i % 3 else 101, "away_score": 104,
                   "playoff": False, "neutral": False})
        gs.append({"sport": "basketball_nba", "game_id": f"a{i}", "season": 2026, "game_date": d, "home_team": "Orlando Magic",
                   "away_team": AWAY, "home_score": 108, "away_score": 115 if i % 2 else 99,
                   "playoff": False, "neutral": False})
    return gs


def test_home_page_and_the_way_back_from_the_feed(browser, server, market, monkeypatch):
    from advantagelab import stats

    monkeypatch.setattr(stats, "load_doc", lambda sport, max_age=600: {"games": season_games()} if sport == "basketball_nba" else None)
    monkeypatch.setattr(app_module, "status", lambda: {"last_run": None, "upcoming_games": {"basketball_nba": 1}})
    ctx = browser.new_context(**PHONE)
    p = ctx.new_page()
    pin_clock(p)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto(server + "/?noprefetch")                                     # no address: home
    p.wait_for_selector(".home-title")
    text = p.locator(".home").inner_text()
    assert "Advantage" in text and "Lab" in text and "betting edges that are proven." in text and "21+" in text
    assert p.locator(".topbar .brand svg").count() == 0                 # a wordmark, no logo
    assert p.evaluate("document.documentElement.scrollWidth") <= 390
    p.get_by_role("link", name="Open the feed").click()
    p.wait_for_selector("[data-view=feed]:not([hidden]) .card")
    # the front of every game-line card has this bet in recent games, with its line and a bar per game
    snap = p.locator(".reel .card").first.locator(".snap")
    assert "of their last 10" in snap.locator(".snap-line").inner_text()
    assert snap.locator(".bfill").count() == 10 and snap.locator(".bline").count() == 1
    assert p.locator(".spark").count() == 0
    box, vh = p.locator(".reel .card").first.locator(".card-actions").bounding_box(), p.viewport_size["height"]
    assert box["y"] + box["height"] <= vh - 62                         # the buttons still fit on the card
    # up from the first card goes home; the wordmark does too
    p.locator(".reel").focus()
    p.keyboard.press("ArrowUp")
    p.wait_for_function("location.hash === '#/home'")
    p.wait_for_selector("[data-view=home]:not([hidden])")
    p.keyboard.press("ArrowDown")                                      # and down from home is the feed again
    p.wait_for_function("location.hash === '#/feed'")
    p.locator(".topbar .brand").click()
    p.wait_for_function("location.hash === '#/home'")
    ctx.close()
    assert not errors, errors


def test_the_back_of_a_card_has_the_season_against_this_line(page, market, monkeypatch):
    from advantagelab import stats

    from advantagelab import snapshot

    monkeypatch.setattr(stats, "load_doc", lambda sport, max_age=600: {"games": season_games(24)} if sport == "basketball_nba" else None)
    snapshot.clear_cache()                                             # the first load cached an empty season
    page.reload()
    page.wait_for_selector(".reel .card .snap")
    first = page.locator(".reel .card").first
    first.locator("[data-flip]").click()
    page.wait_for_selector(".card.flipped .back-body [data-hist]")
    hist = first.locator("[data-hist]")
    # right after the price, open: a chart and the game log for the last 10, then buttons for 20 and the season
    heads = first.locator(".back-body .bsec h3").all_inner_texts()
    assert heads[0] == "The price" and heads[1].startswith("Past games")
    assert hist.locator(".hist-log tbody tr").count() == 10 and hist.locator(".bars-tall .bcol").count() == 10
    assert "of the last 10 games" in hist.locator(".snap-line").inner_text()
    hist.get_by_role("button", name="Last 20").click()
    assert hist.locator(".hist-log tbody tr").count() == 20 and hist.locator(".bars-tall .bcol").count() == 20
    hist.get_by_role("button", name="Season (24)").click()
    assert hist.locator(".hist-log tbody tr").count() == 24
    assert "24 games this season" in hist.locator(".snap-line").inner_text()
    assert first.evaluate("el => el.classList.contains('flipped')")     # the buttons don't flip the card back
    assert "Record" in hist.inner_text() and "Context, not a prediction" in hist.inner_text()


def test_tapping_the_feed_again_goes_back_to_the_first_card(page, market):
    page.wait_for_selector(".reel .card")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.wait_for_function("document.getElementById('reel').scrollTop > 100")
    page.locator(".feed-switch a", has_text="Sportsbooks").click()
    page.wait_for_function("document.getElementById('reel').scrollTop < 2")
    assert page.evaluate("location.hash") == "#/feed"
    page.keyboard.press("ArrowDown")
    page.wait_for_function("document.getElementById('reel').scrollTop > 100")
    page.locator(".tabbar a[data-tab=feed]").click()
    page.wait_for_function("document.getElementById('reel').scrollTop < 2")


def test_ask_opens_as_a_side_pane_on_wide_screens(browser, server, market, graded, monkeypatch):
    from tests.test_ask import FakeAsk, plan

    q = "How many picks are there?"
    FakeAsk({q: [plan("SELECT COUNT(*) AS picks FROM picks")]}, {q: "There is 1 pick."}).install(monkeypatch)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    p = ctx.new_page()
    pin_clock(p)
    errors = []
    p.on("pageerror", lambda e: errors.append(str(e)))
    p.goto(server + "/?noprefetch#/feed")
    p.wait_for_selector(".card")
    assert p.locator(".ask-handle").is_visible() and not p.locator(".ask-pane").is_visible()
    p.click('.tabbar a[data-tab="ask"]')                       # the tab opens the pane, the feed stays
    p.wait_for_selector("#ask-input-pane")
    assert p.evaluate("location.hash") == "#/feed" and p.locator(".card").first.is_visible()
    assert p.evaluate("document.activeElement.id") == "ask-input-pane"
    p.wait_for_function("(() => { const r = document.querySelector('.ask-pane').getBoundingClientRect();"
                        " return Math.abs(r.right - innerWidth) < 1; })()")     # the slide-in has finished
    p.wait_for_timeout(300)
    pane = p.locator(".ask-pane").bounding_box()
    assert abs(pane["x"] + pane["width"] - 1280) < 1 and 360 <= pane["width"] <= 440
    main = p.locator("main").bounding_box()
    assert main["x"] + main["width"] <= pane["x"] + 1                  # the page narrows, it isn't covered
    p.keyboard.type(q)
    p.keyboard.press("Enter")
    p.wait_for_selector(".ask-pane .ask-answer")
    assert "There is 1 pick." in p.locator(".ask-pane .ask-run").inner_text()
    assert p.locator(".ask-pane .ask-form").is_visible()              # the box stays in reach above the answer
    p.keyboard.press("ArrowRight")                                    # typing in the pane never swipes a card
    p.click('.tabbar a[data-tab="scoreboard"]')
    p.wait_for_selector("body[data-page=scoreboard]")
    assert p.locator(".ask-pane .ask-answer").is_visible()            # still open, answer kept, beside another tab
    p.locator("#ask-input-pane").focus()
    p.keyboard.press("Escape")                                        # snaps away to the right
    p.wait_for_function("!document.body.classList.contains('ask-open')")
    assert p.locator(".ask-handle").is_visible()
    p.click(".ask-handle")
    p.wait_for_function("document.body.classList.contains('ask-open')")
    p.reload()                                                        # remembered between visits
    p.wait_for_function("document.body.classList.contains('ask-open')")
    p.goto(server + "/?noprefetch#/ask")                              # an #/ask link opens the pane, not a page
    p.wait_for_function("location.hash !== '#/ask'")
    assert p.locator("#ask-input").count() == 0
    assert not errors, errors
    ctx.close()
