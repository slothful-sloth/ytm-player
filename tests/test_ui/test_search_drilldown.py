"""SearchPage drill-down: selecting an artist or album fills the other panels
in place instead of navigating to the context page.

- An artist fills Albums with its full discography (albums + singles) and
  Songs with its top songs (the preview, then the full songs list).
- An album fills Songs with its track list; Albums is left alone.
- Artists always keeps the search results.
- A newer selection or a new search supersedes a drill-down still loading.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from textual.app import App, ComposeResult
from textual.widgets import Label, ListView
from textual.worker import WorkerCancelled, WorkerFailed, WorkerState

from ytm_player.ui.pages.search import SearchPage, SearchResultPanel
from ytm_player.ui.widgets.track_table import TrackTable


def _song(video_id: str) -> dict[str, Any]:
    return {
        "videoId": video_id,
        "title": f"Song {video_id}",
        "artists": [{"name": "Artist", "id": "UCartist"}],
        "duration_seconds": 100,
    }


SEARCH_SONGS = [_song("s1"), _song("s2")]
SEARCH_ALBUMS = [{"resultType": "album", "title": "Found Album", "browseId": "MPREfound"}]
SEARCH_ARTISTS = [
    {"resultType": "artist", "artist": "Artist", "browseId": "UCartist"},
    {"resultType": "artist", "artist": "Other", "browseId": "UCother"},
]

ARTIST_DATA = {
    "name": "Artist",
    "songs": {"results": [_song("top1")], "browseId": "VLartistsongs"},
    # A "see all" section: the preview is swapped for get_artist_albums' list.
    "albums": {"results": [{"title": "Preview"}], "browseId": "UCartist", "params": "p"},
    "singles": {"results": [{"title": "Single One", "browseId": "MPREs1", "type": "Single"}]},
}
FULL_ALBUMS = [
    {"title": "First", "browseId": "MPREa1", "year": "2001", "type": "Album"},
    {"title": "Second", "browseId": "MPREa2", "year": "2005", "type": "Album"},
]
FULL_SONGS = [_song("full1"), _song("full2"), _song("full3")]
ALBUM_DATA = {"title": "First", "tracks": [_song("t1"), _song("t2")]}


class _Host(App[None]):
    def __init__(self, **page_kwargs: Any) -> None:
        super().__init__()
        self._page_kwargs = page_kwargs
        self.playlist_started = asyncio.Event()
        self.playlist_gate = asyncio.Event()
        self.playlist_gate.set()
        self.navigate_to = AsyncMock()
        self._replace_queue_and_play = AsyncMock()
        self.play_track = AsyncMock()
        self.ytmusic = MagicMock()
        self.ytmusic.search = AsyncMock(side_effect=self._search)
        self.ytmusic.get_artist = AsyncMock(
            side_effect=lambda _id: {
                k: (dict(v) if isinstance(v, dict) else v) for k, v in ARTIST_DATA.items()
            }
        )
        self.ytmusic.get_artist_albums = AsyncMock(return_value=list(FULL_ALBUMS))
        self.ytmusic.get_playlist = AsyncMock(side_effect=self._get_playlist)
        self.ytmusic.get_playlist_remaining = AsyncMock(return_value=[])
        self.ytmusic.get_album = AsyncMock(return_value=ALBUM_DATA)
        self.history = MagicMock()
        self.history.log_search = AsyncMock()

    async def _search(self, query, filter=None, limit=10):
        return {
            "songs": list(SEARCH_SONGS),
            "albums": list(SEARCH_ALBUMS),
            "artists": list(SEARCH_ARTISTS),
        }.get(filter, [])

    async def _get_playlist(self, browse_id, limit=None):
        self.playlist_started.set()
        await self.playlist_gate.wait()
        return {"tracks": list(FULL_SONGS), "trackCount": len(FULL_SONGS)}

    def get_css_variables(self) -> dict[str, str]:
        return {**super().get_css_variables(), "selected-item": "#3a3a3a"}

    def compose(self) -> ComposeResult:
        yield SearchPage(id="search", **self._page_kwargs)


async def _settle(app: App, pilot) -> None:
    """Wait for every worker, the cancelled ones included."""
    for worker in list(app.workers):
        try:
            await asyncio.wait_for(worker.wait(), 5)
        except (WorkerCancelled, WorkerFailed):
            pass
    await pilot.pause()


def _title(app: App, selector: str) -> str:
    return str(app.query_one(selector, Label).render())


def _panel_titles(panel: SearchResultPanel) -> list[str]:
    return [item["title"] if "title" in item else item.get("artist") for item in panel._items]


def _video_ids(app: App) -> list[str]:
    return [t["video_id"] for t in app.query_one("#songs-table", TrackTable).tracks]


async def _searched(app: _Host, pilot) -> SearchPage:
    page = app.query_one(SearchPage)
    page._start_search("artist")
    await _settle(app, pilot)
    return page


def _select(page: SearchPage, item: dict[str, Any], panel_id: str) -> None:
    page.on_search_result_panel_item_selected(SearchResultPanel.ItemSelected(item, panel_id))


async def test_music_search_skips_playlists_and_fills_three_panels() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        await _searched(app, pilot)
        filters = sorted(c.kwargs["filter"] for c in app.ytmusic.search.await_args_list)
        assert filters == ["albums", "artists", "songs"]
        assert not app.query("#playlists-panel")
        assert _video_ids(app) == ["s1", "s2"]
        assert _title(app, "#albums-panel .panel-title") == "Albums"
        assert _title(app, "#songs-title") == "Songs"


async def test_selecting_an_artist_fills_albums_and_songs_in_place() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        _select(page, SEARCH_ARTISTS[0], "artists-panel")
        await _settle(app, pilot)

        albums = app.query_one("#albums-panel", SearchResultPanel)
        # Full discography (see-all list replaces the preview) plus singles.
        assert _panel_titles(albums) == ["First", "Second", "Single One"]
        assert albums._format_parts(albums._items[2]) == ("Single One · Single", "")
        assert albums._format_parts(albums._items[0]) == ("First", "2001")
        assert _title(app, "#albums-panel .panel-title") == "Albums · Artist"

        # The preview was replaced by the full songs list.
        assert _video_ids(app) == ["full1", "full2", "full3"]
        assert _title(app, "#songs-title") == "Songs · Top songs: Artist"

        # Artists still shows the search results; nothing navigated away.
        artists = app.query_one("#artists-panel", SearchResultPanel)
        assert _panel_titles(artists) == ["Artist", "Other"]
        assert _title(app, "#artists-panel .panel-title") == "Artists"
        app.navigate_to.assert_not_awaited()


async def test_selecting_an_album_fills_songs_and_leaves_albums() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        _select(page, SEARCH_ALBUMS[0], "albums-panel")
        await _settle(app, pilot)

        assert _video_ids(app) == ["t1", "t2"]
        assert _title(app, "#songs-title") == "Songs · First"
        albums = app.query_one("#albums-panel", SearchResultPanel)
        assert _panel_titles(albums) == ["Found Album"]
        assert _title(app, "#albums-panel .panel-title") == "Albums"
        app.navigate_to.assert_not_awaited()

        # Playing from the track list queues it under the album's id.
        table = app.query_one("#songs-table", TrackTable)
        await page.on_track_table_track_selected(TrackTable.TrackSelected(table.tracks[1], 1))
        kwargs = app._replace_queue_and_play.await_args.kwargs
        assert kwargs["entity_id"] == "MPREfound"
        assert kwargs["start_index"] == 1


async def test_an_album_picked_while_artist_songs_load_wins() -> None:
    app = _Host()
    app.playlist_gate.clear()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        _select(page, SEARCH_ARTISTS[0], "artists-panel")
        await asyncio.wait_for(app.playlist_started.wait(), 5)
        artist_worker = next(w for w in app.workers if w.name == "artist-detail")

        _select(page, {"title": "First", "browseId": "MPREa1"}, "albums-panel")
        await pilot.pause()
        app.playlist_gate.set()  # had the artist fetch survived, it lands now
        await _settle(app, pilot)

        assert artist_worker.state == WorkerState.CANCELLED
        assert _video_ids(app) == ["t1", "t2"]
        assert _title(app, "#songs-title") == "Songs · First"
        # The artist's discography stays in Albums.
        assert _title(app, "#albums-panel .panel-title") == "Albums · Artist"


async def test_a_new_search_resets_the_drilldown_and_cancels_it() -> None:
    app = _Host()
    app.playlist_gate.clear()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        _select(page, SEARCH_ARTISTS[0], "artists-panel")
        await asyncio.wait_for(app.playlist_started.wait(), 5)
        artist_worker = next(w for w in app.workers if w.name == "artist-detail")

        page._start_search("artist")
        await pilot.pause()
        app.playlist_gate.set()
        await _settle(app, pilot)

        assert artist_worker.state == WorkerState.CANCELLED
        assert _video_ids(app) == ["s1", "s2"]
        assert _title(app, "#songs-title") == "Songs"
        assert _title(app, "#albums-panel .panel-title") == "Albums"
        albums = app.query_one("#albums-panel", SearchResultPanel)
        assert _panel_titles(albums) == ["Found Album"]
        assert "detail_state" not in page.get_nav_state()


async def test_nav_state_restores_the_drilldown() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        _select(page, SEARCH_ARTISTS[0], "artists-panel")
        await _settle(app, pilot)
        _select(page, {"title": "First", "browseId": "MPREa1"}, "albums-panel")
        await _settle(app, pilot)
        state = page.get_nav_state()

    assert state["detail_state"]["songs_entity_id"] == "MPREa1"
    restored = _Host(**state)
    async with restored.run_test() as pilot:
        await pilot.pause()
        assert _title(restored, "#albums-panel .panel-title") == "Albums · Artist"
        assert _title(restored, "#songs-title") == "Songs · First"
        assert _video_ids(restored) == ["t1", "t2"]
        artists = restored.query_one("#artists-panel", SearchResultPanel)
        assert _panel_titles(artists) == ["Artist", "Other"]
        restored.ytmusic.get_artist.assert_not_awaited()
        restored.ytmusic.get_album.assert_not_awaited()


async def test_pre_change_nav_state_with_playlists_still_restores() -> None:
    legacy = {
        "last_query": "artist",
        "search_results": {
            "songs": list(SEARCH_SONGS),
            "albums": list(SEARCH_ALBUMS),
            "artists": list(SEARCH_ARTISTS),
            "playlists": [{"title": "Old playlist", "playlistId": "PL"}],
        },
    }
    app = _Host(**legacy)
    async with app.run_test() as pilot:
        await pilot.pause()
        page = app.query_one(SearchPage)
        assert set(page._search_results) == {"songs", "albums", "artists"}
        assert _video_ids(app) == ["s1", "s2"]


async def test_artist_and_album_names_are_not_parsed_as_markup() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        page._show_albums([], "[b]Bracket[/b] Band")
        page._show_songs([], "[red]x[/red]", None)
        await pilot.pause()
        assert _title(app, "#albums-panel .panel-title") == "Albums · [b]Bracket[/b] Band"
        assert _title(app, "#songs-title") == "Songs · [red]x[/red]"


async def test_rtl_names_are_isolated_from_the_surrounding_text() -> None:
    from ytm_player.utils.bidi import FSI, PDI

    app = _Host()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        page._show_albums([{"category": "artist_album", "title": "عمر", "year": "2001"}], "فيروز")
        page._show_songs([], "فيروز", None)
        await pilot.pause()
        assert _title(app, "#albums-panel .panel-title") == f"Albums · {FSI}فيروز{PDI}"
        assert _title(app, "#songs-title") == f"Songs · {FSI}فيروز{PDI}"
        albums = app.query_one("#albums-panel", SearchResultPanel)
        assert albums._format_parts(albums._items[0]) == (f"{FSI}عمر{PDI}", "2001")


class _PanelHost(App[None]):
    def compose(self) -> ComposeResult:
        yield SearchResultPanel("Albums", id="albums-panel")


LONG_TITLE = "Kiss Me, Kate (1987 Royal Shakespeare Company Cast Recording) " * 2


async def test_album_rows_put_the_year_in_its_own_right_aligned_column() -> None:
    """The title takes the free width and ends in "…"; the year stays whole."""
    for width in (60, 120):
        app = _PanelHost()
        async with app.run_test(size=(width, 10)) as pilot:
            panel = app.query_one(SearchResultPanel)
            panel.load_items([{"category": "artist_album", "title": LONG_TITLE, "year": "2021"}])
            await pilot.pause()

            title = panel.query_one(".result-title", Label)
            year = panel.query_one(".result-meta", Label)
            assert str(year.render()) == "2021"
            # Right-aligned: the year ends at the right edge of the row.
            row = panel.query_one(".result-row")
            assert year.region.right == row.region.right
            # The title fills everything left of the year, scaling with the window.
            assert title.region.width == row.region.width - year.region.width
            assert title.region.width > width // 3
            line = "".join(s.text for s in title.render_lines(title.region.reset_offset))
            assert line.rstrip().endswith("…")


async def test_focused_entity_names_the_highlighted_album_only_while_focused() -> None:
    app = _Host()
    async with app.run_test() as pilot:
        page = await _searched(app, pilot)
        assert page.focused_entity() is None

        albums = app.query_one("#albums-panel", SearchResultPanel)
        album_list = albums.query_one(ListView)
        album_list.focus()
        await pilot.pause()
        # Focused, but no row highlighted yet: an empty item, not None, so
        # the queue keys warn instead of falling back to the playing track.
        assert page.focused_entity() == ({}, "album")

        album_list.index = 0
        await pilot.pause()
        assert page.focused_entity() == (SEARCH_ALBUMS[0], "album")

        artist_list = app.query_one("#artists-panel", SearchResultPanel).query_one(ListView)
        artist_list.focus()
        artist_list.index = 0
        await pilot.pause()
        assert page.focused_entity() == (SEARCH_ARTISTS[0], "artist")

        app.query_one("#songs-table").focus()
        await pilot.pause()
        assert page.focused_entity() is None
