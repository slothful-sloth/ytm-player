"""The Library page: Artists and Albums tabs over two panels."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from textual.app import App, ComposeResult

from ytm_player.services.library_cache import LibraryCache
from ytm_player.ui.pages.library import (
    ALBUMS,
    ARTISTS,
    PLAYLISTS,
    RELEASES,
    LibraryPage,
)
from ytm_player.ui.pages.playlist import PlaylistView
from ytm_player.ui.widgets.entity_panel import EntityPanel
from ytm_player.ui.widgets.track_table import TrackTable

ARTIST_NAMES = [f"Artist {c}" for c in "QWERTYUIOPASDFGH"]


class _FakeYTMusic:
    def __init__(self) -> None:
        self.artist_calls: list[str] = []
        self.release_artists = asyncio.Event()
        self.release_artists.set()
        self.album_calls: list[str] = []
        self.playlist_calls: list[str] = []
        self.artists = [{"browseId": f"MPLAUC{i}", "artist": n} for i, n in enumerate(ARTIST_NAMES)]
        self.albums = [
            {
                "browseId": f"MPREb_saved{i}",
                "title": f"Saved {i}",
                "type": "Album",
                "artists": [{"name": f"Artist {i}", "id": f"UC{i}"}],
                "year": str(1990 + i),
            }
            for i in range(5)
        ]

    async def get_library_song_artists(self) -> list[dict[str, Any]]:
        await self.release_artists.wait()
        return list(self.artists)

    async def get_all_library_albums(self) -> list[dict[str, Any]]:
        return list(self.albums)

    async def get_artist(self, browse_id: str) -> dict[str, Any]:
        self.artist_calls.append(browse_id)
        return {
            "name": f"Name of {browse_id}",
            "albums": {
                "results": [
                    {"browseId": f"MPREb_{browse_id}_b", "title": "Beta", "year": "2001"},
                    {"browseId": f"MPREb_{browse_id}_a", "title": "Alpha", "year": "1999"},
                ]
            },
            "singles": {
                "results": [
                    {"browseId": f"MPREb_{browse_id}_s", "title": "Single", "type": "Single"}
                ]
            },
        }

    playlists = [
        {"playlistId": "PLzeta", "title": "Zeta mix", "count": "12"},
        {"playlistId": "PLalpha", "title": "Alpha tunes", "count": 3},
        {"playlistId": "LM", "title": "Liked Music", "count": 900},
    ]

    async def get_all_library_playlists(self) -> list[dict[str, Any]]:
        return [dict(p) for p in self.playlists]

    async def get_playlist(self, playlist_id: str, **kwargs: Any) -> dict[str, Any]:
        self.playlist_calls.append(playlist_id)
        return {
            "title": f"Playlist {playlist_id}",
            "author": {"name": "Me"},
            "privacy": "PRIVATE",
            "trackCount": 2,
            "tracks": [
                {
                    "videoId": f"p{n}",
                    "setVideoId": f"S{n}",
                    "title": f"Song {n}",
                    "artists": [{"name": "Someone", "id": "UCx"}],
                    "duration_seconds": 200 + n,
                }
                for n in range(2)
            ],
        }

    async def get_album(self, browse_id: str) -> dict[str, Any]:
        self.album_calls.append(browse_id)
        return {
            "title": f"Album {browse_id}",
            "tracks": [
                {
                    "videoId": f"v{n}",
                    "title": f"Track {n}",
                    "artists": [{"name": "Someone", "id": "UCx"}],
                    "duration_seconds": 100 + n,
                }
                for n in range(3)
            ],
        }


class _Host(App):
    def __init__(self, tmp_path, page_kwargs: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.ytmusic = _FakeYTMusic()
        self.library_cache = LibraryCache(tmp_path / "library_cache.json")
        self.navigations: list[tuple[str, dict[str, Any]]] = []
        self._page_kwargs = page_kwargs or {}
        # What PlaylistView and the Playlists tab read from the app.
        self._active_library_playlist_id: str | None = None
        self.shuffle_prefs = SimpleNamespace(get=lambda _pid: None)
        self.player = None
        self.queue = SimpleNamespace(current_track=None)
        self.created = 0
        self.menus: list[dict[str, Any]] = []

    def _prompt_create_playlist(self) -> None:
        self.created += 1

    def _open_playlist_context_menu(self, item: dict[str, Any]) -> None:
        self.menus.append(item)

    def get_css_variables(self) -> dict[str, str]:
        variables = super().get_css_variables()
        variables["selected-item"] = "#3a3a3a"
        return variables

    def compose(self) -> ComposeResult:
        yield LibraryPage(id="page-library", **self._page_kwargs)

    async def navigate_to(self, page_name: str, **kwargs: Any) -> None:
        self.navigations.append((page_name, kwargs))


async def settle(pilot, times: int = 5) -> None:
    for _ in range(times):
        await pilot.pause()


def _titles(panel: EntityPanel) -> list[str]:
    return [str(item.get("artist") or item.get("title")) for item in panel.shown_items]


async def test_artists_load_shuffled_and_sort_a_to_z(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        panel = app.query_one(f"#{ARTISTS}", EntityPanel)
        assert sorted(_titles(panel)) == sorted(ARTIST_NAMES)
        assert panel.sort_mode == "shuffle"
        # The MPLA prefix library pages add is gone from the ids.
        assert all(not i["browseId"].startswith("MPLA") for i in panel.shown_items)

        await pilot.click(f"#{ARTISTS}-sort-alpha")
        await settle(pilot)
        assert _titles(panel) == sorted(ARTIST_NAMES)


async def test_shuffle_order_survives_navigation(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        order = _titles(app.query_one(f"#{ARTISTS}", EntityPanel))
        state = app.query_one(LibraryPage).get_nav_state()

    again = _Host(tmp_path, page_kwargs=state)
    async with again.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        assert _titles(again.query_one(f"#{ARTISTS}", EntityPanel)) == order


async def test_enter_on_an_artist_loads_the_discography_at_once(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        artists = app.query_one(f"#{ARTISTS}", EntityPanel)
        first = artists.highlighted_item()
        assert first is not None
        await pilot.press("enter")
        await settle(pilot)

        assert app.ytmusic.artist_calls == [first["browseId"]]
        releases = app.query_one(f"#{RELEASES}", EntityPanel)
        assert _titles(releases) == ["Alpha", "Beta", "Single"]  # A–Z by default
        assert releases.table.has_focus


async def test_cursor_rest_loads_after_half_a_second(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        await pilot.pause(0.7)  # let the first row's own rest timer fire
        app.ytmusic.artist_calls.clear()

        await pilot.press("down")
        await pilot.pause(0.3)
        assert app.ytmusic.artist_calls == []

        await pilot.pause(0.4)
        artists = app.query_one(f"#{ARTISTS}", EntityPanel)
        highlighted = artists.highlighted_item()
        assert highlighted is not None
        assert app.ytmusic.artist_calls == [highlighted["browseId"]]


async def test_opening_an_album_is_a_navigation_step_back_restores(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        await pilot.press("enter")  # artist -> releases panel (focused)
        await settle(pilot)
        await pilot.press("enter")  # open the highlighted release
        await settle(pilot)
        level_one = app.query_one(LibraryPage).get_nav_state()

    assert len(app.navigations) == 1
    page_name, kwargs = app.navigations[0]
    assert page_name == "library"
    assert kwargs["level"] == 2
    assert kwargs["album"]["title"] == "Alpha"

    # Level 2 builds from those kwargs: the album's songs load, and the
    # discography comes from the state, not a new request.
    level_two = _Host(tmp_path, page_kwargs=kwargs)
    async with level_two.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        assert level_two.ytmusic.artist_calls == []
        assert level_two.ytmusic.album_calls == [kwargs["album"]["browseId"]]
        songs = level_two.query_one("#lib-songs", TrackTable)
        assert songs.row_count == 3
        assert songs.has_focus
        assert level_two.query_one(f"#{ARTISTS}").display is False

    # Back rebuilds level 1 from its saved state, again without requests.
    back = _Host(tmp_path, page_kwargs=level_one)
    async with back.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        assert back.ytmusic.artist_calls == []
        assert _titles(back.query_one(f"#{RELEASES}", EntityPanel)) == ["Alpha", "Beta", "Single"]
        assert back.query_one(f"#{RELEASES}", EntityPanel).table.has_focus


async def test_albums_tab_lists_saved_albums_and_loads_songs(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        await pilot.click("#lib-tab-albums")
        await settle(pilot)
        albums = app.query_one(f"#{ALBUMS}", EntityPanel)
        assert sorted(_titles(albums)) == [f"Saved {i}" for i in range(5)]
        assert app.query_one(f"#{ARTISTS}").display is False

        await pilot.press("enter")
        await settle(pilot)
        highlighted = albums.highlighted_item()
        assert highlighted is not None
        assert app.ytmusic.album_calls == [highlighted["browseId"]]
        assert app.query_one("#lib-songs", TrackTable).row_count == 3
        assert app.navigations == []  # a tab switch is not a navigation step


async def test_liked_and_recent_tabs_open_their_pages(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        await pilot.click("#lib-tab-liked")
        await pilot.click("#lib-tab-recent")
        await settle(pilot)
        assert [name for name, _ in app.navigations] == ["liked_songs", "recently_played"]


async def test_cached_list_shows_at_once_then_refreshes(tmp_path):
    seeded = LibraryCache(tmp_path / "library_cache.json")
    seeded._lists["artists"] = [
        {"browseId": "UCold", "artist": "Old Artist", "category": "library_artist"}
    ]
    seeded._loaded_file = True
    seeded._save(dict(seeded._lists))

    app = _Host(tmp_path)
    app.ytmusic.release_artists.clear()  # hold the refresh back
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        panel = app.query_one(f"#{ARTISTS}", EntityPanel)
        assert _titles(panel) == ["Old Artist"]
        assert not app.library_cache.is_fresh("artists")

        app.ytmusic.release_artists.set()
        await settle(pilot)
        assert sorted(_titles(panel)) == sorted(ARTIST_NAMES)
        assert app.library_cache.is_fresh("artists")


async def test_focused_entity_names_the_highlighted_album(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        page = app.query_one(LibraryPage)
        artist = page.focused_entity()
        assert artist is not None and artist[1] == "artist"

        await pilot.press("enter")
        await settle(pilot)
        entity = page.focused_entity()
        assert entity is not None
        item, item_type = entity
        assert item_type == "album"
        assert item["title"] == "Alpha"


async def test_years_stay_whole_when_a_long_list_brings_a_scrollbar(tmp_path):
    """The first list that scrolls must not lose a column of cells to the
    scrollbar: Title is fitted to the width before the scrollbar appears."""
    app = _Host(tmp_path)

    async def many_releases(browse_id: str) -> dict[str, Any]:
        results = [
            {"browseId": f"MPREb_{n}", "title": f"Release number {n:02d} " * 4, "year": "2024"}
            for n in range(40)
        ]
        return {"name": "Long", "albums": {"results": results}}

    app.ytmusic.get_artist = many_releases  # type: ignore[method-assign]
    async with app.run_test(size=(120, 24)) as pilot:
        await settle(pilot)
        await pilot.press("enter")
        await settle(pilot)

        table = app.query_one(f"#{RELEASES}", EntityPanel).table
        assert table.show_vertical_scrollbar
        lines = [
            s.text for s in app.screen._compositor.render_strips() if "Release number" in s.text
        ]
        assert lines
        assert all("2024" in line for line in lines), lines


# ── Playlists tab ────────────────────────────────────────────────────


async def _open_playlists_tab(app: _Host, pilot) -> EntityPanel:
    await settle(pilot)
    await pilot.click("#lib-tab-playlists")
    await settle(pilot)
    return app.query_one(f"#{PLAYLISTS}", EntityPanel)


async def test_playlists_tab_lists_a_to_z_with_counts_and_toggles_to_recent(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        panel = await _open_playlists_tab(app, pilot)
        # Liked Music has a tab of its own, so it isn't listed.
        assert _titles(panel) == ["Alpha tunes", "Zeta mix"]
        assert [str(panel.table.get_row_at(i)[1]) for i in range(2)] == ["3", "12"]

        await pilot.click(f"#{PLAYLISTS}-sort-default")
        await settle(pilot)
        assert _titles(panel) == ["Zeta mix", "Alpha tunes"]  # YouTube Music's order


async def test_enter_on_a_playlist_opens_it_and_moves_the_keyboard(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await _open_playlists_tab(app, pilot)
        await pilot.press("enter")
        await settle(pilot)

        view = app.query_one(PlaylistView)
        assert app.ytmusic.playlist_calls == ["PLalpha"]
        assert view.active_playlist_id == "PLalpha"
        table = view.query_one(TrackTable)
        assert table.row_count == 2
        assert table.has_focus


async def test_cursor_rest_opens_a_playlist_without_moving_the_keyboard(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        panel = await _open_playlists_tab(app, pilot)
        await pilot.press("down")
        await pilot.pause(0.7)
        await settle(pilot)

        assert app.ytmusic.playlist_calls[-1] == "PLzeta"
        assert panel.table.has_focus


async def test_the_tab_reopens_the_last_played_playlist(tmp_path):
    app = _Host(tmp_path)
    app._active_library_playlist_id = "PLzeta"
    async with app.run_test(size=(120, 30)) as pilot:
        panel = await _open_playlists_tab(app, pilot)
        assert app.ytmusic.playlist_calls == ["PLzeta"]
        highlighted = panel.highlighted_item()
        assert highlighted is not None and highlighted["playlistId"] == "PLzeta"


async def test_new_button_and_right_click_use_the_app_playlist_actions(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        panel = await _open_playlists_tab(app, pilot)
        await pilot.click(f"#{PLAYLISTS}-action-new")
        await settle(pilot)
        assert app.created == 1

        panel.post_message(EntityPanel.ItemRightClicked(panel.shown_items[0], PLAYLISTS))
        await settle(pilot)
        assert [m["playlistId"] for m in app.menus] == ["PLalpha"]


async def test_navigation_state_reopens_the_open_playlist(tmp_path):
    app = _Host(tmp_path)
    async with app.run_test(size=(120, 30)) as pilot:
        await _open_playlists_tab(app, pilot)
        await pilot.press("down", "enter")
        await settle(pilot)
        state = app.query_one(LibraryPage).get_nav_state()

    assert state["tab"] == "playlists"
    assert state["playlist_id"] == "PLzeta"

    again = _Host(tmp_path, page_kwargs=state)
    async with again.run_test(size=(120, 30)) as pilot:
        await settle(pilot)
        assert again.query_one(PlaylistView).active_playlist_id == "PLzeta"


async def test_library_menu_on_another_page_returns_to_the_library_tab(tmp_path):
    """Liked Songs and Recent show the same menu; it navigates back."""
    from ytm_player.ui.widgets.library_tabs import LibraryTabs

    class _MenuHost(_Host):
        def compose(self) -> ComposeResult:
            yield LibraryTabs("liked")

    app = _MenuHost(tmp_path)
    app._page_state_cache = {"library": {"tab": "artists", "seeds": {ARTISTS: 7}}}  # type: ignore[attr-defined]
    async with app.run_test(size=(120, 10)) as pilot:
        await pilot.click("#lib-tab-playlists")
        await pilot.click("#lib-tab-recent")
        await settle(pilot)

    assert app.navigations == [
        ("library", {"tab": "playlists", "seeds": {ARTISTS: 7}, "level": 1}),
        ("recently_played", {}),
    ]
