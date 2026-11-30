"""Playlist management mixin for YTMPlayerApp: create, edit, delete, recount.

The Library's Playlists tab lists the playlists (from ``library_cache``) and
shows the open one in a ``PlaylistView``. Changes made here update the cached
list in place and then the tab, so the list never needs a full refetch for
a rename or a new track.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from ytm_player.app._base import YTMHostBase
from ytm_player.ui.popups.actions import ActionsPopup
from ytm_player.utils.formatting import copy_to_clipboard, strip_vl_prefix

logger = logging.getLogger(__name__)


def playlist_ids(playlist_id: str) -> set[str]:
    """Every spelling of *playlist_id*: with and without the ``VL`` prefix."""
    raw = strip_vl_prefix(playlist_id)
    return {playlist_id, raw, f"VL{raw}"}


class PlaylistsMixin(YTMHostBase):
    """Playlist actions shared by the Playlists tab, popups and track actions."""

    # ── Finding the open playlist and the Library page ──────────────

    def _library_page(self) -> Any:
        """The mounted Library page, or None."""
        from ytm_player.ui.pages.library import LibraryPage

        pages = list(self.query(LibraryPage))
        return pages[0] if pages else None

    def _open_playlist_view(self) -> Any:
        """The mounted PlaylistView, or None. At most one is mounted."""
        from ytm_player.ui.pages.playlist import PlaylistView

        views = list(self.query(PlaylistView))
        return views[0] if views else None

    def _playlist_showing(self, playlist_id: str) -> Any:
        """The PlaylistView when it shows *playlist_id* (any spelling), else None."""
        view = self._open_playlist_view()
        if view is None or not view.active_playlist_id:
            return None
        return view if view.active_playlist_id in playlist_ids(playlist_id) else None

    def _playlist_of_track(self, track: dict) -> str | None:
        """The open playlist's id when *track* is one of its rows, else None.

        A playlist row carries a ``setVideoId`` unique to that playlist, so
        this tells a song shown in the playlist from the same song in an
        album or the queue.
        """
        set_video_id = track.get("setVideoId")
        view = self._open_playlist_view()
        if not set_video_id or view is None or not view.active_playlist_id:
            return None
        from ytm_player.ui.widgets.track_table import TrackTable

        table = view.query_one(TrackTable)
        if any(t.get("setVideoId") == set_video_id for t in table.tracks):
            return view.active_playlist_id
        return None

    # ── The cached playlist list ─────────────────────────────────────

    async def _update_library_playlists(
        self, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
    ) -> None:
        """Apply *change* to the cached playlist list and show the result."""
        await self.library_cache.apply("playlists", change)
        page = self._library_page()
        if page is not None:
            page.reload_list("playlists")

    async def _refresh_library_playlists(self) -> None:
        """Fetch the playlist list again (e.g. a playlist was added elsewhere)."""
        if self.ytmusic is None:
            return
        await self.library_cache.refresh("playlists", self.ytmusic.get_all_library_playlists)
        page = self._library_page()
        if page is not None:
            page.reload_list("playlists")

    async def _change_playlist_count(self, playlist_id: str, delta: int) -> None:
        """Add *delta* to a cached playlist's track count."""
        ids = playlist_ids(playlist_id)

        def change(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            for item in items:
                if item.get("playlistId") in ids and isinstance(item.get("count"), int):
                    item["count"] = max(0, item["count"] + delta)
            return items

        await self._update_library_playlists(change)

    # ── Menu ─────────────────────────────────────────────────────────

    def _open_playlist_context_menu(self, item: dict) -> None:
        """Push ActionsPopup for a playlist row and carry out the choice."""

        def _handle_action(action_id: str | None) -> None:
            if action_id is None:
                return
            if action_id in ("play_all", "shuffle_play"):
                self.run_worker(
                    self._play_entity_and_navigate(
                        action_id, item, "playlist", remember_playlist=True
                    )
                )
            elif action_id == "edit":
                self._prompt_edit_playlist(item)
            elif action_id == "delete":
                from ytm_player.ui.popups.confirm_popup import ConfirmPopup

                title = item.get("title", "this playlist")

                def _on_confirm(confirmed: bool | None) -> None:
                    # ``None`` means the popup was dismissed without an
                    # explicit choice — treat as "don't delete".
                    if confirmed:
                        self.run_worker(self._delete_playlist(item))

                self.push_screen(
                    ConfirmPopup(f"Are you sure you want to delete '{title}'?"),
                    _on_confirm,
                )
            elif action_id == "copy_link":
                self._copy_playlist_link(item)
            else:
                self.run_worker(self._dispatch_entity_action(action_id, item, "playlist"))

        self.push_screen(ActionsPopup(item, item_type="playlist"), _handle_action)

    def _copy_playlist_link(self, item: dict) -> None:
        pid = item.get("playlistId") or item.get("browseId", "")
        if not pid:
            self.notify("No link available", severity="warning", timeout=2)
            return
        link = f"https://music.youtube.com/playlist?list={strip_vl_prefix(pid)}"
        if copy_to_clipboard(link):
            self.notify("Link copied", timeout=2)
        else:
            self.notify(link, timeout=5, markup=False)

    # ── Create ───────────────────────────────────────────────────────

    def _prompt_create_playlist(self) -> None:
        """Show the create-playlist popup (name, description, privacy)."""
        from ytm_player.ui.popups.create_playlist_popup import CreatePlaylistPopup

        def _on_result(result: tuple[str, str, str] | None) -> None:
            if result:
                name, description, privacy = result
                self.run_worker(self._create_playlist(name, description, privacy))

        self.push_screen(CreatePlaylistPopup(), _on_result)

    async def _create_playlist(
        self, name: str, description: str = "", privacy: str = "PRIVATE"
    ) -> None:
        """Create a new playlist and add it to the top of the cached list."""
        if not self.ytmusic:
            return
        try:
            status, playlist_id = await self.ytmusic.create_playlist(
                name, description, privacy=privacy
            )
            if status == "success" and playlist_id:
                self.notify(f"Created '{name}'", timeout=2, markup=False)
                new = {"playlistId": playlist_id, "title": name, "count": 0}
                await self._update_library_playlists(lambda items: [new, *items])
            else:
                from ytm_player.services.ytmusic import mutation_failure_suffix

                suffix = mutation_failure_suffix(status)
                self.notify(f"Failed to create playlist - {suffix}", severity="error", timeout=4)
        except Exception:
            logger.exception("Failed to create playlist %r", name)
            self.notify("Failed to create playlist", severity="error", timeout=3)

    # ── Edit ─────────────────────────────────────────────────────────

    def _prompt_edit_playlist(self, item: dict) -> None:
        """Fetch playlist detail then show the edit popup pre-filled."""
        self.run_worker(self._fetch_playlist_meta_for_edit(item))

    async def _fetch_playlist_meta_for_edit(self, item: dict) -> None:
        """Fetch description/privacy from the API, then open the edit popup."""
        current_name = item.get("title", "")
        current_description = ""
        current_privacy = "PRIVATE"

        playlist_id = item.get("playlistId") or item.get("browseId", "")
        if playlist_id and self.ytmusic:
            try:
                data = await self.ytmusic.get_playlist(strip_vl_prefix(playlist_id), limit=1)
                current_description = data.get("description") or ""
                current_privacy = data.get("privacy", "PRIVATE")
            except Exception:
                logger.exception("Failed to fetch playlist detail for edit popup")
                self.notify("Failed to load playlist details", severity="error", timeout=3)
                return

        self._open_edit_popup(item, current_name, current_description, current_privacy)

    def _open_edit_popup(self, item: dict, name: str, description: str, privacy: str) -> None:
        """Push the edit popup pre-filled with the given metadata."""
        from ytm_player.ui.popups.create_playlist_popup import CreatePlaylistPopup

        def _on_result(result: tuple[str, str, str] | None) -> None:
            if result:
                new_name, new_description, new_privacy = result
                self.run_worker(self._edit_playlist(item, new_name, new_description, new_privacy))

        self.push_screen(
            CreatePlaylistPopup(
                initial_name=name,
                initial_description=description,
                initial_privacy=privacy,
                edit_mode=True,
            ),
            _on_result,
        )

    async def _edit_playlist(self, item: dict, name: str, description: str, privacy: str) -> None:
        """Call the API to edit playlist metadata, then update the UI if successful."""
        if not self.ytmusic:
            return
        playlist_id = item.get("playlistId") or item.get("browseId", "")
        if not playlist_id:
            self.notify("Cannot determine playlist ID", severity="error", timeout=3)
            return
        raw_id = strip_vl_prefix(playlist_id)
        try:
            result = await self.ytmusic.edit_playlist(
                raw_id, title=name, description=description, privacy_status=privacy
            )
            if result != "success":
                from ytm_player.services.ytmusic import mutation_failure_suffix

                suffix = mutation_failure_suffix(result)
                self.notify(f"Failed to edit playlist - {suffix}", severity="error", timeout=4)
                return
            self.notify(f"Updated '{name}'", timeout=2, markup=False)
            await self._apply_playlist_edit_to_ui(playlist_id, name, description, privacy)
        except Exception:
            logger.exception("Failed to edit playlist %r", playlist_id)
            self.notify("Failed to edit playlist", severity="error", timeout=3)

    async def _apply_playlist_edit_to_ui(
        self, playlist_id: str, name: str, description: str, privacy: str
    ) -> None:
        """Rename the playlist in the list and refresh the open view's header."""
        ids = playlist_ids(playlist_id)

        def rename(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            for stored in items:
                if stored.get("playlistId") in ids:
                    stored["title"] = name
            return items

        try:
            await self._update_library_playlists(rename)
        except Exception:
            logger.exception("Failed to update the playlist list after edit")

        try:
            view = self._playlist_showing(playlist_id)
            if view is not None:
                await view.refresh_header(name, description, privacy)
        except Exception:
            logger.exception("Failed to refresh playlist header after edit")

    # ── Delete ───────────────────────────────────────────────────────

    async def _delete_playlist(self, item: dict) -> None:
        """Delete (or remove from the library) a playlist and update the UI."""
        if not self.ytmusic:
            return
        playlist_id = item.get("playlistId") or item.get("browseId", "")
        title = item.get("title", "playlist")
        if not playlist_id:
            self.notify("Cannot determine playlist ID", severity="error", timeout=3)
            return
        raw_id = strip_vl_prefix(playlist_id)
        from ytm_player.services.ytmusic import mutation_failure_suffix

        try:
            # Try delete first (owned playlists), fall back to remove from
            # library (subscribed playlists/albums).
            result = await self.ytmusic.delete_playlist(playlist_id)
            if result != "success":
                result = await self.ytmusic.remove_album_from_library(raw_id)
            if result != "success":
                suffix = mutation_failure_suffix(result)
                self.notify(f"Failed to remove playlist — {suffix}", severity="error", timeout=4)
                return
            self.notify(f"Removed '{title}'", timeout=2, markup=False)
            dead_ids = playlist_ids(playlist_id)
            await self._update_library_playlists(
                lambda items: [i for i in items if i.get("playlistId") not in dead_ids]
            )
            # Clear the last-played fallback first: the Playlists tab reopens
            # app._active_library_playlist_id when it has nothing open.
            if self._active_library_playlist_id in dead_ids:
                self._active_library_playlist_id = None
            # Let page switches already running finish first (#145), so
            # the checks below see the page that is really open and the
            # purge comes after them. Loop: another switch can start
            # before this worker resumes. Safe to wait: this is a worker.
            while not self._nav_idle.is_set():
                await self._nav_idle.wait()
            view = self._playlist_showing(playlist_id)
            if view is not None:
                view.show_empty()
            if (
                self._current_page == "context"
                and self._current_page_kwargs.get("context_type") == "playlist"
                and self._current_page_kwargs.get("context_id", "") in dead_ids
            ):
                await self.navigate_to("library", tab="playlists")
            # Purge AFTER the navigation above — navigate_to refreshes the
            # dying page's state into the nav cache, which would
            # re-introduce the dead playlist_id if we purged first.
            self._purge_playlist_nav_state(dead_ids)
        except Exception:
            logger.exception("Failed to remove playlist %r", playlist_id)
            self.notify("Failed to remove playlist", severity="error", timeout=3)
