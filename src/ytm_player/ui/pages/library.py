"""Library page: browse saved artists, albums and playlists side by side.

A menu at the top (``LibraryTabs``) switches between the Library's
sections. Artists, Albums and Playlists are tabs of this page; Liked Songs
and Recent are pages of their own that show the same menu.

Artists tab:    Artists | Albums for the highlighted artist, above Songs
Albums tab:     Saved albums | Songs of the highlighted album
Playlists tab:  Playlists | The highlighted playlist (PlaylistView)

On the Artists tab, Songs holds the artist's top songs until an album is
opened. Moving the cursor loads the next panel once it has rested for
``REST_DELAY`` seconds; Enter or a click loads it at once. Nothing here is a
navigation step: Back leaves the page.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, ClassVar, cast

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import DataTable, Label

from ytm_player.config.keymap import Action
from ytm_player.services.library_cache import ArtistDetail, artist_id
from ytm_player.ui.pages.context import (
    artist_releases,
    expand_artist_discography,
    load_full_artist_songs,
)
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
# The right-hand column that holds RELEASES above SONGS.
DETAIL_COLUMN = "lib-detail"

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


# The panels each tab shows, its own list first.
_LAYOUTS: dict[str, tuple[str, ...]] = {
    "artists": (ARTISTS, RELEASES, SONGS),
    "albums": (ALBUMS, SONGS),
    "playlists": (PLAYLISTS, PLAYLIST_VIEW),
}


@dataclass
class SongsView:
    """What the Songs panel holds for one tab.

    *album* is None while it shows the artist's top songs (Artists tab), and
    *tracks* is None until they have loaded.
    """

    album: dict[str, Any] | None = None
    tracks: list[dict[str, Any]] | None = None
    row: int | None = None


class LibraryPage(Widget):
    """Browser for the user's saved artists, albums and playlists."""

    DEFAULT_CSS = """
    LibraryPage {
        height: 1fr;
        width: 1fr;
    }
    #library-body {
        height: 1fr;
    }
    #lib-detail {
        width: 1fr;
        height: 1fr;
    }
    /* Albums over Songs, 60/40. On the Albums tab Songs is alone in the
       column and fills it. */
    #lib-releases {
        height: 3fr;
    }
    #lib-songs-panel {
        width: 1fr;
        height: 2fr;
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

    # Detail fetches (an artist, an album) share a group, so the latest selection wins.
    DETAIL_GROUP: ClassVar[str] = "library-detail"
    LIST_GROUP: ClassVar[str] = "library-lists"
    REST_DELAY: ClassVar[float] = 0.5

    def __init__(
        self,
        *,
        tab: str = "artists",
        artist: dict[str, Any] | None = None,
        sorts: dict[str, str] | None = None,
        seeds: dict[str, int] | None = None,
        cursor: dict[str, str] | None = None,
        releases: list[dict[str, Any]] | None = None,
        songs: dict[str, SongsView] | None = None,
        focus: str | None = None,
        playlist_id: str | None = None,
        playlist_row: int | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._tab = tab if tab in LIBRARY_PAGE_TABS else "artists"
        # The artist whose releases are shown or loading; *releases* is None
        # until they arrive.
        self._artist = artist
        self._releases = releases
        # The Artists and Albums tabs share the Songs panel, not its contents.
        self._songs = {
            key: replace((songs or {}).get(key) or SongsView()) for key in ("artists", "albums")
        }
        # The release the page itself put the cursor on; see
        # on_entity_panel_item_highlighted.
        self._placed_release: str | None = None
        self._sorts = dict(sorts or {})
        self._seeds = dict(seeds or {})
        self._cursor = dict(cursor or {})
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
                id=ALBUMS,
                columns=("title", "artist", "year"),
                show_header=True,
                sort_options=("shuffle", "alpha"),
                sort_mode=self._sorts.get(ALBUMS, "shuffle"),
                seed=self._seeds.get(ALBUMS),
                nouns=("album", "albums"),
            )
            with Vertical(id=DETAIL_COLUMN):
                yield EntityPanel(
                    "Albums",
                    id=RELEASES,
                    columns=("title", "year"),
                    sort_options=("alpha", "date"),
                    sort_mode=self._sorts.get(RELEASES, "alpha"),
                    nouns=("release", "releases"),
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
        self._render_songs()
        self._resume_detail()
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
        shown = _LAYOUTS[self._tab]
        for panel_id in _ALL_PANELS:
            self.query_one(f"#{panel_id}").display = panel_id in shown
        self.query_one(f"#{DETAIL_COLUMN}").display = SONGS in shown
        self.query_one(LibraryTabs).set_active(self._tab)

    def _focus_initial(self) -> None:
        shown = _LAYOUTS[self._tab]
        target = self._restore_focus if self._restore_focus in shown else shown[0]
        self._restore_focus = None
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
        # A load for the tab being left must not land in this one's panels;
        # _resume_detail picks it up again on return.
        self.workers.cancel_group(self, self.DETAIL_GROUP)
        self._save_songs_row()
        self._tab = key
        self._apply_layout()
        self._render_songs()
        self._resume_detail()
        self._ensure_list_loaded()
        if key == "playlists":
            self._enter_playlists()
        self._focus_panel(_LAYOUTS[self._tab][0])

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
        panel_id, item = event.panel_id, event.item_data
        current = self._panel(panel_id).highlighted_item()
        if current is None or item_key(current) != item_key(item):
            return  # the cursor has moved on; its own event follows
        if panel_id == RELEASES:
            # Filling or sorting the list puts the cursor on a row by itself.
            # That must not replace the top songs with an album nobody chose.
            if item_key(item) == self._placed_release:
                return
            self._placed_release = None
        self._cancel_rest_timer()
        self._rest_timer = self.set_timer(
            self.REST_DELAY, lambda: self._open(panel_id, item, explicit=False)
        )

    def on_entity_panel_item_selected(self, event: EntityPanel.ItemSelected) -> None:
        event.stop()
        self._cancel_rest_timer()
        self._open(event.panel_id, event.item_data, explicit=True)

    def on_entity_panel_sort_changed(self, event: EntityPanel.SortChanged) -> None:
        event.stop()
        if event.panel_id == RELEASES:
            # A new order keeps the cursor on the open album, and Songs as it is.
            self._cancel_rest_timer()
            album = self._songs["artists"].album
            self._place_release_cursor(item_key(album) if album else None)

    def _cancel_rest_timer(self) -> None:
        if self._rest_timer is not None:
            self._rest_timer.stop()
            self._rest_timer = None

    def _open(self, panel_id: str, item: dict[str, Any], *, explicit: bool) -> None:
        """Fill the panel next to *panel_id* with *item*'s contents.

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
            name = str(item.get("artist") or item.get("title") or "Unknown artist")
            current = self._artist is not None and item_key(self._artist) == artist_id(browse_id)
            # Choosing the open artist again leaves an album for the top songs.
            if not current or (explicit and self._songs["artists"].album is not None):
                self._open_artist(artist_id(browse_id), name)
            if explicit:
                self._focus_panel(RELEASES)
            return

        # An album, in the Albums tab or among an artist's releases.
        album = self._songs[self._tab].album
        if album is None or item_key(album) != browse_id:
            self._open_album(browse_id, str(item.get("title") or "Unknown album"))
        if explicit:
            self._focus_panel(SONGS)

    # ------------------------------------------------------------------
    # Loading an artist or an album
    # ------------------------------------------------------------------

    # What was chosen is recorded before its fetch starts, so the panels
    # always belong to the latest choice, and choosing it again while it
    # loads does not fetch it twice. A failed fetch clears it: Enter retries.

    def _start_detail(self, work: Any) -> None:
        self.run_worker(work, name="library-detail", group=self.DETAIL_GROUP, exclusive=True)

    def _open_artist(self, browse_id: str, name: str) -> None:
        """Show *browse_id*'s releases and top songs."""
        if self._artist is None or item_key(self._artist) != browse_id:
            self._releases = None
        self._artist = {"browseId": browse_id, "artist": name}
        self._songs["artists"] = SongsView()
        self._render_songs()
        self._start_detail(self._load_artist(browse_id, name))

    def _open_album(self, browse_id: str, title: str) -> None:
        """Show *browse_id*'s songs in the current tab."""
        album = {"browseId": browse_id, "title": title}
        self._songs[self._tab] = SongsView(album=album)
        self._render_songs()
        self._start_detail(self._load_album(album))

    def _resume_detail(self) -> None:
        """Start again whatever this tab was still loading when it was left."""
        songs = self._songs.get(self._tab)
        if songs is None:
            return
        if songs.album is not None:
            if songs.tracks is None:
                self._start_detail(self._load_album(songs.album))
            return
        if self._tab != "artists" or self._artist is None:
            return
        browse_id = item_key(self._artist)
        detail = cast("YTMHostBase", self.app).library_cache.artist(browse_id)
        songs_incomplete = detail is not None and detail.songs_id is not None
        if self._releases is None or songs.tracks is None or songs_incomplete:
            self._start_detail(self._load_artist(browse_id, str(self._artist.get("artist") or "")))

    async def _load_artist(self, browse_id: str, name: str) -> None:
        """Fill Albums with the full discography and Songs with the top songs.

        The short preview of songs shows first, then the full list replaces
        it. Both run in this worker, so a later choice cancels both.
        """
        host = cast("YTMHostBase", self.app)
        panel = self._panel(RELEASES)
        try:
            ytmusic = host.ytmusic
            detail = host.library_cache.artist(browse_id)
            if detail is None:
                if self._releases is None:
                    panel.set_suffix(name)
                    panel.show_message(f"Loading {name}…")
                assert ytmusic is not None
                data = await ytmusic.get_artist(browse_id)
                if not data:
                    self._artist_failed()
                    return
                await expand_artist_discography(ytmusic, data)
                section = data.get("songs")
                if not isinstance(section, dict):
                    section = {}
                detail = ArtistDetail(
                    name=str(data.get("name") or name),
                    releases=artist_releases(data),
                    songs=normalize_tracks(section.get("results") or []),
                    songs_id=section.get("browseId"),
                )
                host.library_cache.store_artist(browse_id, detail)
            self._artist = {"browseId": browse_id, "artist": detail.name}
            if self._releases is None:
                self._show_releases(detail.releases)
            songs = self._songs["artists"]
            songs.tracks = list(detail.songs)
            self._render_songs()

            if detail.songs_id and ytmusic is not None:
                table = self._songs_table()
                if await load_full_artist_songs(ytmusic, detail.songs_id, table):
                    detail.songs = table.tracks
                    detail.songs_id = None
                    songs.tracks = table.tracks
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to load artist %s in the library", browse_id)
            self._artist_failed()

    def _artist_failed(self) -> None:
        self._artist = None
        self._releases = None
        self._songs["artists"] = SongsView()
        self._panel(RELEASES).show_message("Couldn't load this artist.")
        self._render_songs()

    def _show_releases(self, releases: list[dict[str, Any]]) -> None:
        self._releases = list(releases)
        panel = self._panel(RELEASES)
        if self._artist:
            panel.set_suffix(str(self._artist.get("artist") or ""))
        if releases:
            panel.load_items(releases)
        else:
            panel.show_message("No albums found for this artist.")
        # The saved cursor is for the first list shown after a rebuild only.
        self._place_release_cursor(self._cursor.pop(RELEASES, None))

    def _place_release_cursor(self, key: str | None) -> None:
        """Put the Albums cursor on *key* (if listed) without opening the row."""
        panel = self._panel(RELEASES)
        panel.move_cursor_to(key)
        current = panel.highlighted_item()
        self._placed_release = item_key(current) if current else None

    async def _load_album(self, album: dict[str, Any]) -> None:
        """Fill the Songs panel with *album*'s track list."""
        host = cast("YTMHostBase", self.app)
        songs = self._songs[self._tab]
        try:
            ytmusic = host.ytmusic
            assert ytmusic is not None
            data = await ytmusic.get_album(album["browseId"])
            if not data:
                self._album_failed(songs)
                return
            songs.album = {**album, "title": data.get("title") or album["title"]}
            songs.tracks = normalize_tracks(data.get("tracks", []))
            self._render_songs()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to load album %s in the library", album.get("browseId"))
            self._album_failed(songs)

    def _album_failed(self, songs: SongsView) -> None:
        songs.album = None
        songs.tracks = None
        self._render_songs()
        self.query_one("#lib-songs-title", Label).update("Songs · Couldn't load this album.")

    def _render_songs(self) -> None:
        """Show the current tab's songs: an album, top songs, or nothing yet."""
        songs = self._songs.get(self._tab)
        if songs is None:
            return
        title = "Songs"
        if songs.album is not None:
            title = f"Songs · {isolate_bidi(str(songs.album.get('title') or ''))}"
            if songs.tracks is None:
                title += " — loading…"
        elif songs.tracks is not None and self._tab == "artists" and self._artist:
            title = f"Songs · Top songs: {isolate_bidi(str(self._artist.get('artist') or ''))}"
        self.query_one("#lib-songs-title", Label).update(title)
        table = self._songs_table()
        table.load_tracks(songs.tracks or [])
        if songs.row is not None and 0 <= songs.row < table.row_count:
            table.move_cursor(row=songs.row)

    def _save_songs_row(self) -> None:
        """Remember the Songs cursor for the current tab."""
        songs = self._songs.get(self._tab)
        table = self._songs_table()
        if songs is not None and songs.tracks is not None and table.row_count:
            songs.row = table.cursor_row

    # ------------------------------------------------------------------
    # Songs
    # ------------------------------------------------------------------

    async def on_track_table_track_selected(self, event: TrackTable.TrackSelected) -> None:
        """Play the album, or the artist's top songs, from the selected song."""
        event.stop()
        songs = self._songs.get(self._tab)
        source = (songs.album if songs else None) or self._artist
        host = cast("YTMHostBase", self.app)
        await host._replace_queue_and_play(
            self._songs_table().tracks,
            entity_id=(source or {}).get("browseId"),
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
            "artist": self._artist,
            "sorts": sorts,
            "seeds": seeds,
            "cursor": cursor,
            "releases": self._releases,
        }
        try:
            self._save_songs_row()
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
        state["songs"] = {key: replace(songs) for key, songs in self._songs.items()}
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
                panel = self._panel(_LAYOUTS[self._tab][0])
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
