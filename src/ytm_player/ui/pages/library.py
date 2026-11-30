"""Library page: browse saved artists, albums and playlists in two panels.

A menu at the top (``LibraryTabs``) switches between the Library's
sections. Artists, Albums and Playlists are tabs of this page; Liked Songs
and Recent are pages of their own that show the same menu. Subs is not
built yet.

Artists tab, level 1:  Artists | Albums for the highlighted artist
Artists tab, level 2:  Albums for that artist | Songs of the opened album
Albums tab:            Saved albums | Songs of the highlighted album
Playlists tab:         Playlists | The highlighted playlist (PlaylistView)

Opening an album from level 1 is a navigation step, so Back returns to
level 1 with its lists, sort orders and cursors as they were. Moving the
cursor loads the next panel once it has rested for ``REST_DELAY`` seconds;
Enter or a click loads it at once.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, ClassVar, cast

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import DataTable, Label

from ytm_player.config.keymap import Action
from ytm_player.services.library_cache import artist_id
from ytm_player.ui.pages.context import artist_releases, expand_artist_discography
from ytm_player.ui.pages.playlist import PlaylistView
from ytm_player.ui.widgets.entity_panel import EntityPanel, EntityTable, item_key
from ytm_player.ui.widgets.library_tabs import LIBRARY_PAGE_TABS, LibraryTabs
from ytm_player.ui.widgets.track_table import TrackTable
from ytm_player.utils.bidi import isolate_bidi
from ytm_player.utils.formatting import normalize_tracks

if TYPE_CHECKING:
    from ytm_player.app._base import YTMHostBase

logger = logging.getLogger(__name__)

ARTISTS = "lib-artists"
RELEASES = "lib-releases"
ALBUMS = "lib-albums"
SONGS = "lib-songs-panel"
PLAYLISTS = "lib-playlists"
PLAYLIST_VIEW = "lib-playlist-view"

# Panel id -> the item type ActionsPopup and the entity actions expect.
_PANEL_ITEM_TYPES: dict[str, str] = {
    ARTISTS: "artist",
    RELEASES: "album",
    ALBUMS: "album",
    PLAYLISTS: "playlist",
}

# Each tab's own list (left panel) and the cache it is kept in.
_TAB_LISTS: dict[str, str] = {"artists": ARTISTS, "albums": ALBUMS, "playlists": PLAYLISTS}
_LIST_KINDS: dict[str, str] = {ARTISTS: "artists", ALBUMS: "albums", PLAYLISTS: "playlists"}
_EMPTY_TEXT: dict[str, str] = {
    "artists": "No artists in your library yet.",
    "albums": "No saved albums yet.",
    "playlists": "No playlists yet. Use + New to create one.",
}
_ALL_PANELS = (ARTISTS, RELEASES, ALBUMS, SONGS, PLAYLISTS, PLAYLIST_VIEW)


def _layout(tab: str, level: int) -> tuple[str, str]:
    """The two panels shown, left then right."""
    if tab == "albums":
        return ALBUMS, SONGS
    if tab == "playlists":
        return PLAYLISTS, PLAYLIST_VIEW
    return (RELEASES, SONGS) if level == 2 else (ARTISTS, RELEASES)


class LibraryPage(Widget):
    """Two-panel browser for the user's saved artists, albums and playlists."""

    DEFAULT_CSS = """
    LibraryPage {
        height: 1fr;
        width: 1fr;
    }
    #library-body {
        height: 1fr;
    }
    #lib-songs-panel {
        width: 1fr;
        height: 1fr;
        border: solid $secondary;
        padding: 0 1;
    }
    #lib-songs-panel:focus-within {
        border: solid $accent;
    }
    #lib-songs-title {
        text-style: bold;
        margin: 0 0 1 0;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    #lib-songs {
        height: 1fr;
    }
    #lib-playlist-view {
        border: solid $secondary;
    }
    #lib-playlist-view:focus-within {
        border: solid $accent;
    }
    /* Half the width the playlist header was made for: the title gives
       way (ending in "…") so Start Radio and the shuffle lock stay on
       screen. */
    #lib-playlist-view #content-header {
        padding: 0 0 1 1;
    }
    #lib-playlist-view .content-title {
        width: 1fr;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    #lib-playlist-view .content-title-spacer {
        display: none;
    }
    """

    # Right-panel fetches share a group, so the latest selection wins.
    DETAIL_GROUP: ClassVar[str] = "library-detail"
    LIST_GROUP: ClassVar[str] = "library-lists"
    REST_DELAY: ClassVar[float] = 0.5

    def __init__(
        self,
        *,
        tab: str = "artists",
        level: int = 1,
        artist: dict[str, Any] | None = None,
        album: dict[str, Any] | None = None,
        sorts: dict[str, str] | None = None,
        seeds: dict[str, int] | None = None,
        cursor: dict[str, str] | None = None,
        songs_row: int | None = None,
        releases: list[dict[str, Any]] | None = None,
        tracks: list[dict[str, Any]] | None = None,
        focus: str | None = None,
        playlist_id: str | None = None,
        playlist_row: int | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._tab = tab if tab in LIBRARY_PAGE_TABS else "artists"
        self._level = 2 if level == 2 and self._tab == "artists" else 1
        self._artist = artist
        self._album = album
        self._sorts = dict(sorts or {})
        self._seeds = dict(seeds or {})
        self._cursor = dict(cursor or {})
        self._songs_row = songs_row
        self._releases = releases
        self._tracks = tracks
        self._restore_focus = focus
        self._rest_timer: Timer | None = None
        self._loaded_kinds: set[str] = set()
        self._playlist_id = playlist_id
        self._playlist_row = playlist_row

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield LibraryTabs(self._tab)
        with Horizontal(id="library-body"):
            yield EntityPanel(
                "Artists",
                id=ARTISTS,
                sort_options=("shuffle", "alpha"),
                sort_mode=self._sorts.get(ARTISTS, "shuffle"),
                seed=self._seeds.get(ARTISTS),
                nouns=("artist", "artists"),
            )
            yield EntityPanel(
                "Albums",
                id=RELEASES,
                columns=("title", "year"),
                sort_options=("alpha", "date"),
                sort_mode=self._sorts.get(RELEASES, "alpha"),
                nouns=("release", "releases"),
            )
            yield EntityPanel(
                "Albums",
                id=ALBUMS,
                columns=("title", "artist", "year"),
                show_header=True,
                sort_options=("shuffle", "alpha"),
                sort_mode=self._sorts.get(ALBUMS, "shuffle"),
                seed=self._seeds.get(ALBUMS),
                nouns=("album", "albums"),
            )
            with Vertical(id=SONGS):
                yield Label("Songs", id="lib-songs-title", markup=False)
                yield TrackTable(show_album=False, show_index=True, id="lib-songs")
            yield EntityPanel(
                "Playlists",
                id=PLAYLISTS,
                columns=("title", "count"),
                sort_options=("alpha", "default"),
                sort_mode=self._sorts.get(PLAYLISTS, "alpha"),
                nouns=("playlist", "playlists"),
                actions=(("new", "+ New"),),
            )
            yield PlaylistView(id=PLAYLIST_VIEW)

    def on_mount(self) -> None:
        self._apply_layout()
        if self._releases is not None:
            self._show_releases(self._releases)
            self._panel(RELEASES).move_cursor_to(self._cursor.get(RELEASES))
        if self._tracks is not None:
            self._show_tracks(self._tracks)
            if self._songs_row is not None:
                table = self._songs_table()
                if 0 <= self._songs_row < table.row_count:
                    table.move_cursor(row=self._songs_row)
        elif self._level == 2 and self._album:
            # Opened from level 1: fetch the album's songs.
            self._start_detail(self._load_tracks(self._album))
        self._ensure_list_loaded()
        if self._tab == "playlists":
            self._enter_playlists()
        self._focus_initial()

    def on_unmount(self) -> None:
        self._cancel_rest_timer()

    def _panel(self, panel_id: str) -> EntityPanel:
        return self.query_one(f"#{panel_id}", EntityPanel)

    def _songs_table(self) -> TrackTable:
        return self.query_one("#lib-songs", TrackTable)

    @property
    def playlist_view(self) -> PlaylistView:
        return self.query_one(f"#{PLAYLIST_VIEW}", PlaylistView)

    def _apply_layout(self) -> None:
        shown = _layout(self._tab, self._level)
        for panel_id in _ALL_PANELS:
            self.query_one(f"#{panel_id}").display = panel_id in shown
        self.query_one(LibraryTabs).set_active(self._tab)

    def _focus_initial(self) -> None:
        left, right = _layout(self._tab, self._level)
        target = self._restore_focus if self._restore_focus in (left, right) else None
        self._restore_focus = None
        if target is None:
            target = right if self._level == 2 else left
        self._focus_panel(target)

    def _focus_panel(self, panel_id: str) -> None:
        if panel_id == SONGS:
            self._songs_table().focus()
        elif panel_id == PLAYLIST_VIEW:
            table = self.playlist_view.query_one(TrackTable)
            if table.display:
                table.focus()
        else:
            self._panel(panel_id).table.focus()

    # ------------------------------------------------------------------
    # Tabs
    # ------------------------------------------------------------------

    def select_tab(self, key: str) -> None:
        """Switch to the Artists, Albums or Playlists tab, in place."""
        if key not in LIBRARY_PAGE_TABS or key == self._tab:
            return
        self._cancel_rest_timer()
        self._tab = key
        self._apply_layout()
        self._ensure_list_loaded()
        if key == "playlists":
            self._enter_playlists()
        self._focus_panel(_layout(self._tab, self._level)[0])

    def _enter_playlists(self) -> None:
        """Show the playlist this tab had open, or else the last one played."""
        host = cast("YTMHostBase", self.app)
        target = self._playlist_id or host._active_library_playlist_id
        self._playlist_id = None
        if not target:
            return
        self._cursor[PLAYLISTS] = target
        self._panel(PLAYLISTS).move_cursor_to(target)
        view = self.playlist_view
        if view.active_playlist_id != target:
            row, self._playlist_row = self._playlist_row, None
            view.reload(target, focus=False, cursor_row=row)

    # ------------------------------------------------------------------
    # Saved artists and albums
    # ------------------------------------------------------------------

    def _ensure_list_loaded(self) -> None:
        """Fill the current tab's list from the cache, then refresh it."""
        panel_id = _TAB_LISTS[self._tab]
        kind = _LIST_KINDS[panel_id]
        if kind in self._loaded_kinds:
            return
        self._loaded_kinds.add(kind)
        host = cast("YTMHostBase", self.app)
        panel = self._panel(panel_id)
        cached = host.library_cache.cached(kind)
        if cached is not None:
            self._fill_list(panel_id, cached)
        else:
            panel.show_message("Loading your library…")
        if not host.library_cache.is_fresh(kind):
            # Not exclusive: each list is refreshed once per page, and the
            # lists' refreshes must not cancel each other.
            self.run_worker(
                self._refresh_list(panel_id), name=f"library-{kind}", group=self.LIST_GROUP
            )

    async def _refresh_list(self, panel_id: str) -> None:
        kind = _LIST_KINDS[panel_id]
        host = cast("YTMHostBase", self.app)
        ytmusic = host.ytmusic
        if ytmusic is None:
            return
        fetch = {
            "artists": ytmusic.get_library_song_artists,
            "albums": ytmusic.get_all_library_albums,
            "playlists": ytmusic.get_all_library_playlists,
        }[kind]
        items = await host.library_cache.refresh(kind, fetch)
        panel = self._panel(panel_id)
        if items is None:
            if not panel.items:
                panel.show_message("Couldn't load your library.")
            return
        current = panel.highlighted_item()
        if current is not None:
            self._cursor[panel_id] = item_key(current)
        self._fill_list(panel_id, items)

    def reload_list(self, kind: str) -> None:
        """Show the cached *kind* list again after the app changed it
        (a playlist created, renamed, removed or recounted)."""
        panel_id = next((p for p, k in _LIST_KINDS.items() if k == kind), None)
        if panel_id is None or kind not in self._loaded_kinds:
            return
        items = cast("YTMHostBase", self.app).library_cache.cached(kind)
        if items is None:
            return
        panel = self._panel(panel_id)
        current = panel.highlighted_item()
        if current is not None:
            self._cursor[panel_id] = item_key(current)
        self._fill_list(panel_id, items)

    def _fill_list(self, panel_id: str, items: list[dict[str, Any]]) -> None:
        panel = self._panel(panel_id)
        if not items:
            panel.show_message(_EMPTY_TEXT[_LIST_KINDS[panel_id]])
            return
        panel.load_items(items)
        panel.move_cursor_to(self._cursor.get(panel_id))

    # ------------------------------------------------------------------
    # Opening rows
    # ------------------------------------------------------------------

    def on_entity_panel_item_highlighted(self, event: EntityPanel.ItemHighlighted) -> None:
        event.stop()
        if event.panel_id == RELEASES and self._level == 1:
            return  # nothing to its right to fill
        self._cancel_rest_timer()
        panel_id, item = event.panel_id, event.item_data
        self._rest_timer = self.set_timer(
            self.REST_DELAY, lambda: self._open(panel_id, item, explicit=False)
        )

    def on_entity_panel_item_selected(self, event: EntityPanel.ItemSelected) -> None:
        event.stop()
        self._cancel_rest_timer()
        self._open(event.panel_id, event.item_data, explicit=True)

    def on_entity_panel_sort_changed(self, event: EntityPanel.SortChanged) -> None:
        event.stop()

    def _cancel_rest_timer(self) -> None:
        if self._rest_timer is not None:
            self._rest_timer.stop()
            self._rest_timer = None

    def _open(self, panel_id: str, item: dict[str, Any], *, explicit: bool) -> None:
        """Fill the panel to the right of *panel_id* with *item*'s contents.

        *explicit* is True for Enter or a click, which also moves the
        keyboard to that panel; the cursor-rest timer passes False.
        """
        self._rest_timer = None
        host = cast("YTMHostBase", self.app)
        browse_id = item_key(item)
        if not browse_id:
            host.notify("No ID available for this item.", severity="warning", timeout=2)
            return

        if panel_id == PLAYLISTS:
            view = self.playlist_view
            if view.active_playlist_id != browse_id:
                view.reload(browse_id, focus=explicit)
            elif explicit:
                self._focus_panel(PLAYLIST_VIEW)
            return

        if panel_id == ARTISTS:
            shown = self._artist is not None and self._artist.get("browseId") == artist_id(
                browse_id
            )
            if not (shown and self._releases is not None):
                name = str(item.get("artist") or item.get("title") or "Unknown artist")
                self._start_detail(self._load_releases(artist_id(browse_id), name))
            if explicit:
                self._focus_panel(RELEASES)
            return

        if panel_id == RELEASES and self._level == 1:
            if explicit:
                self._open_album_page(item)
            return

        # An album in the Albums tab, or another album at level 2.
        shown = self._album is not None and self._album.get("browseId") == browse_id
        if not (shown and self._tracks is not None):
            album = {"browseId": browse_id, "title": str(item.get("title") or "Unknown album")}
            self._start_detail(self._load_tracks(album))
        if explicit:
            self._focus_panel(SONGS)

    def _open_album_page(self, item: dict[str, Any]) -> None:
        """Level 1 -> level 2, as a navigation step Back can undo."""
        state = self.get_nav_state()
        state.update(
            level=2,
            album={"browseId": item.get("browseId"), "title": str(item.get("title") or "")},
            tracks=None,
            songs_row=None,
            focus=SONGS,
        )
        state["cursor"] = {**state.get("cursor", {}), RELEASES: item.get("browseId", "")}
        host = cast("YTMHostBase", self.app)
        host.call_later(host.navigate_to, "library", **state)

    def _start_detail(self, work: Any) -> None:
        self.run_worker(work, name="library-detail", group=self.DETAIL_GROUP, exclusive=True)

    async def _load_releases(self, browse_id: str, name: str) -> None:
        """Fill the Albums panel with *browse_id*'s full discography."""
        host = cast("YTMHostBase", self.app)
        panel = self._panel(RELEASES)
        panel.set_suffix(name)
        try:
            releases = host.library_cache.discography(browse_id)
            if releases is None:
                panel.show_message(f"Loading {name}…")
                ytmusic = host.ytmusic
                assert ytmusic is not None
                data = await ytmusic.get_artist(browse_id)
                if not data:
                    panel.show_message("Couldn't load this artist.")
                    return
                await expand_artist_discography(ytmusic, data)
                name = str(data.get("name") or name)
                releases = artist_releases(data)
                host.library_cache.store_discography(browse_id, releases)
            self._artist = {"browseId": browse_id, "artist": name}
            self._show_releases(releases)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to load artist %s in the library", browse_id)
            panel.show_message("Couldn't load this artist.")

    def _show_releases(self, releases: list[dict[str, Any]]) -> None:
        self._releases = list(releases)
        panel = self._panel(RELEASES)
        if self._artist:
            panel.set_suffix(str(self._artist.get("artist") or ""))
        if releases:
            panel.load_items(releases)
        else:
            panel.show_message("No albums found for this artist.")

    async def _load_tracks(self, album: dict[str, Any]) -> None:
        """Fill the Songs panel with *album*'s track list."""
        host = cast("YTMHostBase", self.app)
        title_label = self.query_one("#lib-songs-title", Label)
        title = str(album.get("title") or "")
        title_label.update(f"Songs · {isolate_bidi(title)} — loading…")
        try:
            ytmusic = host.ytmusic
            assert ytmusic is not None
            data = await ytmusic.get_album(album["browseId"])
            if not data:
                title_label.update("Songs · Couldn't load this album.")
                return
            self._album = {"browseId": album["browseId"], "title": data.get("title") or title}
            self._show_tracks(normalize_tracks(data.get("tracks", [])))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to load album %s in the library", album.get("browseId"))
            title_label.update("Songs · Couldn't load this album.")

    def _show_tracks(self, tracks: list[dict[str, Any]]) -> None:
        self._tracks = list(tracks)
        title = str((self._album or {}).get("title") or "")
        label = f"Songs · {isolate_bidi(title)}" if title else "Songs"
        self.query_one("#lib-songs-title", Label).update(label)
        self._songs_table().load_tracks(self._tracks)

    # ------------------------------------------------------------------
    # Songs
    # ------------------------------------------------------------------

    async def on_track_table_track_selected(self, event: TrackTable.TrackSelected) -> None:
        """Play the album from the selected song."""
        event.stop()
        host = cast("YTMHostBase", self.app)
        await host._replace_queue_and_play(
            self._songs_table().tracks,
            entity_id=(self._album or {}).get("browseId"),
            start_index=event.index,
            autoplay=False,
        )
        await host.play_track(event.track)

    # ------------------------------------------------------------------
    # Menus and app keys
    # ------------------------------------------------------------------

    def on_entity_panel_action_clicked(self, event: EntityPanel.ActionClicked) -> None:
        event.stop()
        if event.panel_id == PLAYLISTS and event.action == "new":
            cast("YTMHostBase", self.app)._prompt_create_playlist()

    def on_entity_panel_item_right_clicked(self, event: EntityPanel.ItemRightClicked) -> None:
        event.stop()
        from ytm_player.ui.popups.actions import open_entity_actions

        host = cast("YTMHostBase", self.app)
        item_type = _PANEL_ITEM_TYPES.get(event.panel_id, "album")
        item = event.item_data
        if item_type == "playlist":
            host._open_playlist_context_menu(item)
            return
        if item_type == "artist":
            item = {**item, "browseId": artist_id(item.get("browseId"))}
        open_entity_actions(host, item, item_type, source="library")

    def _focused_panel(self) -> EntityPanel | None:
        node = self.app.focused
        while node is not None and node is not self:
            if isinstance(node, EntityPanel):
                return node
            node = node.parent
        return None

    def focused_entity(self) -> tuple[dict[str, Any], str] | None:
        """The highlighted artist, album or playlist when a list has focus, else None.

        Lets the app-level Add to Queue / Play Next keys act on an album row
        the way they act on a song row.
        """
        panel = self._focused_panel()
        if panel is None:
            return None
        item_type = _PANEL_ITEM_TYPES.get(panel.id or "")
        if item_type is None:
            return None
        return panel.highlighted_item() or {}, item_type

    def get_nav_state(self) -> dict[str, Any]:
        """The page as it is now, to rebuild it on Back/Forward."""
        sorts: dict[str, str] = {}
        seeds: dict[str, int] = {}
        cursor: dict[str, str] = dict(self._cursor)
        for panel_id in (ARTISTS, RELEASES, ALBUMS, PLAYLISTS):
            try:
                panel = self._panel(panel_id)
            except Exception:
                continue
            sorts[panel_id] = panel.sort_mode
            seeds[panel_id] = panel.seed
            item = panel.highlighted_item()
            if item is not None:
                cursor[panel_id] = item_key(item)
        state: dict[str, Any] = {
            "tab": self._tab,
            "level": self._level,
            "artist": self._artist,
            "album": self._album,
            "sorts": sorts,
            "seeds": seeds,
            "cursor": cursor,
            "releases": self._releases,
            "tracks": self._tracks,
        }
        try:
            table = self._songs_table()
            if self._tracks is not None and table.row_count:
                state["songs_row"] = table.cursor_row
            view = self.playlist_view
            if view.active_playlist_id:
                # Top level: the app's playlist bookkeeping (delete, purge)
                # looks for "playlist_id" in navigation state.
                state["playlist_id"] = view.active_playlist_id
                view_table = view.query_one(TrackTable)
                if view_table.row_count:
                    state["playlist_row"] = view_table.cursor_row
        except Exception:
            pass
        focused = self._focused_panel()
        if focused is not None:
            state["focus"] = focused.id
        elif isinstance(self.app.focused, TrackTable):
            in_view = self.playlist_view in self.app.focused.ancestors
            state["focus"] = PLAYLIST_VIEW if in_view else SONGS
        return state

    async def handle_action(self, action: Action, count: int = 1) -> None:
        """Process vim-style navigation actions dispatched from the app."""
        focused = self.app.focused
        if isinstance(focused, TrackTable) and self.playlist_view in focused.ancestors:
            # The playlist's own table, filter included (PlaylistView hosts it).
            await focused.handle_action(action, count)
            return
        if action == Action.FILTER:
            panel = self._focused_panel()
            if panel is None:
                panel = self._panel(_layout(self._tab, self._level)[0])
            panel.show_filter()
            return
        if isinstance(focused, TrackTable):
            await focused.handle_action(action, count)
            return
        if isinstance(focused, EntityTable):
            _move_entity_cursor(focused, action, count)


def _move_entity_cursor(table: DataTable, action: Action, count: int) -> None:
    match action:
        case Action.MOVE_DOWN:
            for _ in range(max(1, count)):
                table.action_cursor_down()
        case Action.MOVE_UP:
            for _ in range(max(1, count)):
                table.action_cursor_up()
        case Action.PAGE_DOWN:
            table.action_page_down()
        case Action.PAGE_UP:
            table.action_page_up()
        case Action.GO_TOP:
            table.move_cursor(row=0)
        case Action.GO_BOTTOM:
            table.move_cursor(row=max(0, table.row_count - 1))
        case Action.SELECT:
            table.action_select_cursor()
