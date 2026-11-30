"""PlaylistsMixin: deleting, renaming, creating and recounting playlists.

The Library's Playlists tab shows the list (kept in ``library_cache``) and
the open playlist (a ``PlaylistView``). These tests drive the mixin with a
fake view and a real cache.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ytm_player.app._playlists import PlaylistsMixin
from ytm_player.services.library_cache import LibraryCache

ROADTRIP = {"playlistId": "PL123", "title": "Roadtrip"}


class FakeYTMusic:
    def __init__(self) -> None:
        self.edits: list[dict[str, Any]] = []

    async def delete_playlist(self, playlist_id: str) -> str:
        return "success"

    async def remove_album_from_library(self, playlist_id: str) -> str:
        raise AssertionError(
            "remove_album_from_library should not be called after successful delete"
        )

    async def get_playlist(self, playlist_id: str, limit: int) -> dict:
        raise TimeoutError("network timeout")

    async def create_playlist(self, name: str, description: str, privacy: str) -> tuple:
        return "success", "PLnew"

    async def edit_playlist(self, playlist_id: str, **kwargs: Any) -> str:
        self.edits.append({"playlist_id": playlist_id, **kwargs})
        return "success"


class FakeView:
    """Stands in for the PlaylistView on the Playlists tab."""

    def __init__(self, active: str | None) -> None:
        self.active_playlist_id = active
        self.emptied = False
        self.headers: list[tuple[str, str, str]] = []

    def show_empty(self) -> None:
        self.emptied = True
        self.active_playlist_id = None

    async def refresh_header(self, title: str, description: str, privacy: str) -> None:
        self.headers.append((title, description, privacy))


class FakeHost(PlaylistsMixin):
    def __init__(self, tmp_path, *, open_playlist: str | None = "VLPL123") -> None:
        self.ytmusic = FakeYTMusic()
        self.library_cache = LibraryCache(tmp_path / "library_cache.json")
        self.library_cache._loaded_file = True
        self.library_cache._lists["playlists"] = [
            {"playlistId": "PL123", "title": "Roadtrip", "count": 4},
            {"playlistId": "PLother", "title": "Other", "count": 2},
        ]
        self.view = FakeView(open_playlist)
        self._current_page = "library"
        self._current_page_kwargs: dict[str, Any] = {}
        self.notifications: list[str] = []
        self.navigation_calls: list[tuple[str, dict]] = []
        self.opened_edit_popups: list[tuple[dict, str, str, str]] = []
        self.purged: list[set[str]] = []
        self.call_order: list[str] = []
        self._active_library_playlist_id: str | None = None
        self._nav_idle = asyncio.Event()
        self._nav_idle.set()

    def notify(self, message: str, **kwargs: object) -> None:
        self.notifications.append(message)

    def _library_page(self) -> Any:
        return None

    def _open_playlist_view(self) -> Any:
        return self.view

    def _purge_playlist_nav_state(self, dead_ids: set[str]) -> None:
        self.purged.append(set(dead_ids))
        self.call_order.append("purge")

    async def navigate_to(self, page_name: str, **kwargs: object) -> None:
        self.navigation_calls.append((page_name, kwargs))
        self.call_order.append("navigate")

    def _open_edit_popup(self, item: dict, name: str, description: str, privacy: str) -> None:
        self.opened_edit_popups.append((item, name, description, privacy))

    def titles(self) -> list[str]:
        return [p["title"] for p in self.library_cache.cached("playlists") or []]


async def test_delete_empties_the_open_view_when_its_id_has_vl_prefix(tmp_path):
    host = FakeHost(tmp_path)

    await host._delete_playlist(dict(ROADTRIP))

    assert host.view.emptied
    assert host.titles() == ["Other"]
    assert host.navigation_calls == []


async def test_delete_purges_nav_state_with_all_id_forms(tmp_path):
    """T14: deleting a playlist must drop cached nav state under every id
    form (as-given, VL-stripped, VL-prefixed) or a later visit to the
    Playlists tab reopens the deleted playlist."""
    host = FakeHost(tmp_path)

    await host._delete_playlist(dict(ROADTRIP))

    assert host.purged == [{"PL123", "VLPL123"}]


async def test_delete_keeps_another_open_playlist(tmp_path):
    host = FakeHost(tmp_path, open_playlist="PLother")

    await host._delete_playlist(dict(ROADTRIP))

    assert not host.view.emptied
    assert host.purged == [{"PL123", "VLPL123"}]


async def test_delete_clears_last_played_fallback(tmp_path):
    """The Playlists tab reopens app._active_library_playlist_id when it has
    nothing open, so a dead id there would bring the playlist back."""
    host = FakeHost(tmp_path)
    host._active_library_playlist_id = "VLPL123"

    await host._delete_playlist(dict(ROADTRIP))

    assert host._active_library_playlist_id is None


async def test_delete_keeps_unrelated_last_played_fallback(tmp_path):
    host = FakeHost(tmp_path)
    host._active_library_playlist_id = "VLOTHER"

    await host._delete_playlist(dict(ROADTRIP))

    assert host._active_library_playlist_id == "VLOTHER"


async def test_delete_navigates_away_from_open_playlist_context_page(tmp_path):
    """A playlist opened from search/browse mounts as a context page —
    deleting it goes to the Library's Playlists tab, and the purge comes
    after that navigation (which refreshes the dying page's state)."""
    host = FakeHost(tmp_path, open_playlist=None)
    host._current_page = "context"
    host._current_page_kwargs = {"context_type": "playlist", "context_id": "VLPL123"}

    await host._delete_playlist(dict(ROADTRIP))

    assert host.navigation_calls == [("library", {"tab": "playlists"})]
    assert host.call_order == ["navigate", "purge"]


async def test_delete_ignores_unrelated_context_page(tmp_path):
    host = FakeHost(tmp_path, open_playlist=None)
    host._current_page = "context"
    host._current_page_kwargs = {"context_type": "playlist", "context_id": "VLOTHER"}

    await host._delete_playlist(dict(ROADTRIP))

    assert host.navigation_calls == []


async def test_fetch_playlist_meta_failure_notifies_without_opening_edit_popup(tmp_path):
    host = FakeHost(tmp_path)

    await host._fetch_playlist_meta_for_edit(dict(ROADTRIP))

    assert host.notifications == ["Failed to load playlist details"]
    assert host.opened_edit_popups == []


async def test_create_puts_the_new_playlist_first(tmp_path):
    host = FakeHost(tmp_path)

    await host._create_playlist("Fresh", "", "PRIVATE")

    cached = host.library_cache.cached("playlists") or []
    assert cached[0]["playlistId"] == "PLnew"
    assert cached[0]["count"] == 0
    assert host.titles() == ["Fresh", "Roadtrip", "Other"]


async def test_edit_renames_in_the_list_and_refreshes_the_open_header(tmp_path):
    host = FakeHost(tmp_path)

    await host._edit_playlist(dict(ROADTRIP), "Road Trip 2026", "Summer", "PUBLIC")

    assert host.titles() == ["Road Trip 2026", "Other"]
    assert host.view.headers == [("Road Trip 2026", "Summer", "PUBLIC")]
    assert host.ytmusic.edits[0]["playlist_id"] == "PL123"


async def test_counts_follow_added_and_removed_tracks(tmp_path):
    host = FakeHost(tmp_path)

    await host._change_playlist_count("VLPL123", +3)
    await host._change_playlist_count("PL123", -1)

    cached = {p["playlistId"]: p["count"] for p in host.library_cache.cached("playlists") or []}
    assert cached == {"PL123": 6, "PLother": 2}


class _TableView(FakeView):
    """A view whose track table holds *rows*, for _playlist_of_track."""

    def __init__(self, active: str | None, rows: list[dict[str, Any]]) -> None:
        super().__init__(active)
        self._rows = rows

    def query_one(self, *_args: Any) -> Any:
        return type("T", (), {"tracks": self._rows})()


async def test_a_row_of_the_open_playlist_offers_remove_from_playlist(tmp_path):
    host = FakeHost(tmp_path)
    host.view = _TableView("PL123", [{"video_id": "a", "setVideoId": "ROW-A"}])

    assert host._playlist_of_track({"video_id": "a", "setVideoId": "ROW-A"}) == "PL123"
    # The same song from an album or the queue has no row of this playlist.
    assert host._playlist_of_track({"video_id": "a"}) is None
    assert host._playlist_of_track({"video_id": "a", "setVideoId": "OTHER"}) is None


async def test_no_open_playlist_means_no_remove_from_playlist(tmp_path):
    host = FakeHost(tmp_path, open_playlist=None)
    host.view = _TableView(None, [{"video_id": "a", "setVideoId": "ROW-A"}])

    assert host._playlist_of_track({"video_id": "a", "setVideoId": "ROW-A"}) is None
