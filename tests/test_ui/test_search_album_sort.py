"""The Search page's Albums panel sort toggle.

The toggle sits on the Albums title line and names the sort a click applies:
"Sort alphabetical" (from YouTube's order or from date order) and "Sort by
date" (from alphabetical; newest first, undated releases last). The choice
sticks for later artists and searches and survives page navigation.
"""

from __future__ import annotations

from typing import Any

from textual.widgets import ListView, Static

from tests.test_ui.test_search_drilldown import (
    SEARCH_ARTISTS,
    _Host,
    _searched,
    _select,
    _settle,
)
from ytm_player.ui.pages.search import SearchPage, SearchResultPanel


def _release(title: str, year: str, browse_id: str, kind: str = "Album") -> dict[str, Any]:
    return {
        "category": "artist_album",
        "title": title,
        "year": year,
        "type": kind,
        "browseId": browse_id,
    }


# YouTube's order. Two 1959 releases (a tie), two without a usable year, a
# single mixed in, and lower-case titles to check the sort ignores case.
RELEASES = [
    _release("so What", "1959", "b1"),
    _release("Bitches Brew", "1970", "b2"),
    _release("kind of Blue", "1959", "b3"),
    _release("Amandla", "", "b4"),
    _release("Tutu", "198x", "b5"),
    _release("Blue in Green", "1997", "b6", kind="Single"),
]
ALPHA = ["Amandla", "Bitches Brew", "Blue in Green", "kind of Blue", "so What", "Tutu"]
# Newest first; the 1959 tie and the two undated keep YouTube's order.
BY_DATE = ["Blue in Green", "Bitches Brew", "so What", "kind of Blue", "Amandla", "Tutu"]
YOUTUBE_ORDER = [r["title"] for r in RELEASES]

TOGGLE = "#albums-panel .sort-toggle"


def _albums(app: _Host) -> SearchResultPanel:
    return app.query_one("#albums-panel", SearchResultPanel)


def _shown(app: _Host) -> list[str]:
    return [item["title"] for item in _albums(app)._items]


def _toggle_label(app: _Host) -> str:
    return str(app.query_one(TOGGLE, Static).render())


async def _with_releases(app: _Host, pilot) -> SearchPage:
    page = await _searched(app, pilot)
    page._show_albums(list(RELEASES), "Miles Davis")
    await pilot.pause()
    return page


async def test_the_toggle_cycles_alphabetical_and_date() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        await _with_releases(app, pilot)
        assert _shown(app) == YOUTUBE_ORDER
        assert _toggle_label(app) == "Sort alphabetical"

        await pilot.click(TOGGLE)
        assert _shown(app) == ALPHA
        assert _toggle_label(app) == "Sort by date"

        await pilot.click(TOGGLE)
        assert _shown(app) == BY_DATE
        assert _toggle_label(app) == "Sort alphabetical"

        await pilot.click(TOGGLE)
        assert _shown(app) == ALPHA
        assert _toggle_label(app) == "Sort by date"

        # The rows on screen follow the sort, not just the backing list.
        rows = list(_albums(app).query_one(ListView).children)
        assert len(rows) == len(ALPHA)
        # The title line itself is unchanged.
        assert str(app.query_one("#albums-panel .panel-title").render()) == ("Albums · Miles Davis")


async def test_selection_opens_the_row_shown_after_sorting() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        await _with_releases(app, pilot)
        await pilot.click(TOGGLE)  # alphabetical: "Amandla" is now row 0

        list_view = _albums(app).query_one(ListView)
        list_view.index = 0
        list_view.action_select_cursor()
        await pilot.pause()
        await _settle(app, pilot)

        app.ytmusic.get_album.assert_awaited_once_with("b4")


async def test_the_sort_sticks_for_later_artists_and_searches() -> None:
    app = _Host()
    app.ytmusic.get_artist_albums.return_value = [
        _release("Zebra", "2010", "z"),
        _release("apple", "2001", "a"),
    ]
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        await pilot.click(TOGGLE)

        _select(page, SEARCH_ARTISTS[1], "artists-panel")
        await _settle(app, pilot)
        # The artist's albums (a "see all" list) plus their single, mixed.
        assert _shown(app) == ["apple", "Single One", "Zebra"]

        page._start_search("again")
        await _settle(app, pilot)
        assert _albums(app).sort_mode == "alpha"
        assert _toggle_label(app) == "Sort by date"


async def test_the_sort_survives_page_navigation() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _with_releases(app, pilot)
        await pilot.click(TOGGLE)
        await pilot.click(TOGGLE)  # by date
        state = page.get_nav_state()

    assert state["albums_sort"] == "date"
    restored = _Host(**state)
    async with restored.run_test() as pilot:
        await pilot.pause()
        assert _shown(restored) == BY_DATE
        assert _toggle_label(restored) == "Sort alphabetical"


async def test_the_default_order_is_not_saved() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _with_releases(app, pilot)
        assert "albums_sort" not in page.get_nav_state()


async def test_only_the_albums_panel_has_a_toggle() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        await _searched(app, pilot)
        assert app.query(TOGGLE)
        assert not app.query("#artists-panel .sort-toggle")
