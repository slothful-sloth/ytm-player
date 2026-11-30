"""Search page — query YouTube Music and display categorized results."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, ClassVar, cast

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.events import Click
from textual.message import Message
from textual.reactive import reactive
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Input, Label, ListItem, ListView, Static

from ytm_player.config.keymap import Action
from ytm_player.config.settings import get_settings
from ytm_player.ui.pages.context import expand_artist_discography, load_full_artist_songs
from ytm_player.ui.theme import get_theme
from ytm_player.ui.widgets.track_table import TrackTable
from ytm_player.utils.bidi import isolate_bidi
from ytm_player.utils.formatting import (
    copy_to_clipboard,
    extract_artist,
    normalize_tracks,
)

if TYPE_CHECKING:
    from ytm_player.app._base import YTMHostBase

logger = logging.getLogger(__name__)

# Result panel id -> the item type ActionsPopup and the entity actions expect.
_PANEL_ITEM_TYPES: dict[str, str] = {
    "albums-panel": "album",
    "artists-panel": "artist",
}


# ---------------------------------------------------------------------------
# Search result panel (for Albums, Artists)
# ---------------------------------------------------------------------------


class SearchResultPanel(Widget):
    """A single panel within the search results area.

    Displays a titled list of items. Each item stores its underlying data dict
    so callers can act on selection.

    A ``sortable`` panel shows a toggle on its title line that re-sorts the
    list alphabetically or by year (newest first). The mode persists across
    ``load_items`` calls, so it stays in effect for later results.
    """

    DEFAULT_CSS = """
    SearchResultPanel {
        height: 1fr;
        width: 1fr;
        border: solid $secondary;
        padding: 0 1;
    }

    SearchResultPanel .panel-title {
        text-style: bold;
        color: $text;
        padding: 0 0 1 0;
    }

    SearchResultPanel .panel-header {
        height: auto;
        padding: 0 0 1 0;
    }

    SearchResultPanel .panel-header .panel-title {
        width: 1fr;
        padding: 0;
    }

    SearchResultPanel .sort-toggle {
        width: auto;
        height: 1;
        padding: 0 1;
        color: $primary;
    }

    SearchResultPanel .sort-toggle:hover {
        background: $primary 30%;
    }

    SearchResultPanel ListView {
        height: 1fr;
        width: 1fr;
    }

    /* Each row: a title that takes the free width and ends in "…" when it
       doesn't fit, then a right-aligned detail (year, subscribers). */
    SearchResultPanel .result-row {
        height: 1;
        width: 1fr;
    }

    SearchResultPanel .result-title {
        width: 1fr;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }

    SearchResultPanel .result-meta {
        width: auto;
        padding: 0 0 0 1;
        text-align: right;
        color: $text-muted;
    }

    SearchResultPanel .panel-empty {
        color: $text-muted;
        content-align: center middle;
        height: 1fr;
    }

    SearchResultPanel .panel-count {
        color: $text-muted;
        dock: bottom;
        height: 1;
        padding: 0 0 0 0;
    }
    """

    class ItemSelected(Message):
        """Emitted when an item in this panel is activated."""

        def __init__(self, item_data: dict[str, Any], panel_id: str) -> None:
            super().__init__()
            self.item_data = item_data
            self.panel_id = panel_id

    class ItemRightClicked(Message):
        """Emitted when an item in this panel is right-clicked."""

        def __init__(self, item_data: dict[str, Any], panel_id: str) -> None:
            super().__init__()
            self.item_data = item_data
            self.panel_id = panel_id

    # "default" keeps the order the items were loaded in (YouTube's).
    SORT_MODES: ClassVar[tuple[str, ...]] = ("default", "alpha", "date")

    def __init__(
        self,
        title: str,
        *,
        sortable: bool = False,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._title = title
        self._sortable = sortable
        self.sort_mode = "default"
        # As loaded (source order) and as displayed (sorted). Selection
        # and right-click index into ``_items``: the rows the user sees.
        self._source_items: list[dict[str, Any]] = []
        self._items: list[dict[str, Any]] = []
        self._right_click_pending = False

    def compose(self) -> ComposeResult:
        if self._sortable:
            with Horizontal(classes="panel-header"):
                yield Label(self._title, classes="panel-title", markup=False)
                yield Static(self._sort_label(), classes="sort-toggle", markup=False)
        else:
            yield Label(self._title, classes="panel-title", markup=False)
        yield ListView(id=f"{self.id}-list")
        yield Static("", classes="panel-count")

    def _sort_label(self) -> str:
        """The toggle names the sort a click will apply."""
        return "Sort by date" if self.sort_mode == "alpha" else "Sort alphabetical"

    def set_sort_mode(self, mode: str) -> None:
        """Re-sort the current items with *mode* and update the toggle."""
        if mode not in self.SORT_MODES:
            return
        self.sort_mode = mode
        if self._sortable:
            self.query_one(".sort-toggle", Static).update(self._sort_label())
        self.load_items(self._source_items)

    @staticmethod
    def _item_title(item: dict[str, Any]) -> str:
        return str(item.get("title") or item.get("name") or item.get("artist") or "")

    @staticmethod
    def _item_year(item: dict[str, Any]) -> int | None:
        year = str(item.get("year") or "")[:4]
        return int(year) if len(year) == 4 and year.isdigit() else None

    def _sorted(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return *items* in the current sort order.

        ``sorted`` is stable, so items with equal keys (same title, same
        year, or no year at all) keep their loaded order.
        """
        if self.sort_mode == "alpha":
            return sorted(items, key=lambda i: self._item_title(i).casefold())
        if self.sort_mode == "date":

            def by_year(item: dict[str, Any]) -> tuple[bool, int]:
                year = self._item_year(item)
                return (year is None, -(year or 0))

            return sorted(items, key=by_year)
        return list(items)

    def set_suffix(self, suffix: str) -> None:
        """Show what the panel holds after its title, e.g. "Albums · Name"."""
        # isolate_bidi: an RTL artist/album name must not reorder the title.
        text = f"{self._title} \u00b7 {isolate_bidi(suffix)}" if suffix else self._title
        self.query_one(".panel-title", Label).update(text)

    def load_items(self, items: list[dict[str, Any]]) -> None:
        """Replace panel contents with *items*, shown in the current sort order."""
        self._source_items = list(items)
        self._items = self._sorted(self._source_items)
        list_view = self.query_one(ListView)
        list_view.clear()

        if not items:
            count_label = self.query_one(".panel-count", Static)
            count_label.update("No results")
            return

        for item in self._items:
            title, meta = self._format_parts(item)
            row = Horizontal(
                Label(title, classes="result-title", markup=False),
                Label(meta, classes="result-meta", markup=False),
                classes="result-row",
            )
            list_view.append(ListItem(row))

        count_label = self.query_one(".panel-count", Static)
        count_label.update(f"{len(self._items)} result{'s' if len(self._items) != 1 else ''}")

    @staticmethod
    def _format_parts(item: dict[str, Any]) -> tuple[str, str]:
        """Split a result item into (title, detail) for the two row columns.

        The title column takes the free width and is cut with "\u2026" by CSS
        when it doesn't fit, so nothing is truncated here; the detail
        (year, subscriber count) sits right-aligned after it.
        """
        result_type = item.get("resultType", item.get("category", ""))
        # isolate_bidi: an RTL title must not reorder the suffix added after it.
        title = isolate_bidi(
            str(item.get("title") or item.get("name") or item.get("artist") or "Unknown")
        )
        detail = ""

        if result_type in ("album", "albums"):
            artist = extract_artist(item)
            if artist:
                title += f" - {artist}"
            detail = str(item.get("year") or "")

        elif result_type in ("artist", "artists"):
            detail = str(item.get("subscribers") or "")

        elif result_type == "artist_album":
            # An artist's own discography: the artist is already known, so
            # show the release type (Single / EP) after the title instead.
            release_type = item.get("type", "")
            if release_type and release_type != "Album":
                title += f" \u00b7 {release_type}"
            detail = str(item.get("year") or "")

        return title, detail

    def highlighted_item(self) -> dict[str, Any] | None:
        """The item under the list cursor, or None when nothing is highlighted."""
        idx = self.query_one(ListView).index
        if idx is not None and 0 <= idx < len(self._items):
            return self._items[idx]
        return None

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Forward item activation to parent."""
        if self._right_click_pending:
            self._right_click_pending = False
            return
        idx = event.list_view.index
        if idx is not None and 0 <= idx < len(self._items):
            panel_id = self.id or ""
            self.post_message(self.ItemSelected(self._items[idx], panel_id))

    def _find_clicked_item_index(self, event: Click) -> int | None:
        """Walk up from the click target to find the ListItem index, or None."""
        node = event.widget
        while node is not None and not isinstance(node, ListItem):
            if node is self:
                break
            node = node.parent
        if not isinstance(node, ListItem):
            return None
        list_view = self.query_one(ListView)
        try:
            return list(list_view.children).index(node)
        except ValueError:
            return None

    def on_click(self, event: Click) -> None:
        """Toggle the sort on a click of the sort toggle; emit ItemRightClicked."""
        if event.button == 1 and self._sortable and event.widget is not None:
            if event.widget.has_class("sort-toggle"):
                event.stop()
                self.set_sort_mode("date" if self.sort_mode == "alpha" else "alpha")
                return
        if event.button == 3:
            event.stop()
            idx = self._find_clicked_item_index(event)
            if idx is not None and 0 <= idx < len(self._items):
                # Arm the suppress flag only when the right-click hit a real
                # item: that click also fires a phantom ListView.Selected
                # which on_list_view_selected must swallow. A right-click on
                # empty space fires no Selected, so a lingering flag would
                # eat the next legitimate selection instead.
                self._right_click_pending = True
                self.post_message(self.ItemRightClicked(self._items[idx], self.id or ""))


# ---------------------------------------------------------------------------
# Suggestion overlay
# ---------------------------------------------------------------------------


class SuggestionList(Widget):
    """A dropdown-style overlay showing search suggestions below the input."""

    DEFAULT_CSS = """
    SuggestionList {
        layer: overlay;
        height: auto;
        max-height: 10;
        width: 1fr;
        display: none;
        background: $surface;
        border: solid $secondary;
        padding: 0 1;
    }

    SuggestionList.visible {
        display: block;
    }

    SuggestionList ListView {
        height: auto;
        max-height: 8;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._suggestions: list[str] = []

    def compose(self) -> ComposeResult:
        yield ListView(id="suggestion-list")

    def show_suggestions(self, suggestions: list[str]) -> None:
        """Populate and display suggestions."""
        self._suggestions = list(suggestions)
        list_view = self.query_one(ListView)
        list_view.clear()

        if not suggestions:
            self.remove_class("visible")
            return

        for text in suggestions:
            list_view.append(ListItem(Label(text, markup=False)))
        self.add_class("visible")

    def hide(self) -> None:
        self.remove_class("visible")

    @property
    def suggestions(self) -> list[str]:
        return list(self._suggestions)


# ---------------------------------------------------------------------------
# Main search page
# ---------------------------------------------------------------------------


class SearchPage(Widget):
    """Full search page with input, suggestions, and categorized result panels.

    Layout:
        - Search input with mode toggle at the top
        - Suggestion dropdown when input is focused and non-empty
        - Left column: Artists panel above a taller Albums panel
        - Right column: Songs panel (TrackTable) at full height

    Selecting an item drills down in place rather than navigating away:
    an artist fills Albums with its discography and Songs with its top
    songs; an album fills Songs with its track list. Artists always keeps
    the search results. Running a search restores plain results everywhere.
    """

    DEFAULT_CSS = """
    SearchPage {
        height: 1fr;
        width: 1fr;
    }

    #search-header {
        height: 3;
        padding: 0 1;
        align: center middle;
    }

    #search-input {
        width: 1fr;
        margin: 0 1 0 0;
    }

    #search-mode {
        width: auto;
        min-width: 12;
        content-align: center middle;
        border: solid $secondary;
        padding: 0 1;
    }

    #search-mode:hover {
        background: $primary 30%;
        border: solid $primary;
    }

    #search-results {
        height: 1fr;
    }

    #search-left {
        width: 1fr;
        height: 1fr;
    }

    #songs-panel {
        width: 1fr;
        height: 1fr;
        border: solid $secondary;
        padding: 0 1;
    }

    #artists-panel {
        height: 2fr;
    }

    #albums-panel {
        height: 3fr;
    }

    #suggestion-overlay {
        dock: top;
        margin: 3 1 0 1;
    }

    .loading-indicator {
        width: 1fr;
        height: 1;
        content-align: center middle;
        color: $text-muted;
    }

    #recent-searches {
        height: auto;
        max-height: 12;
        width: 1fr;
        padding: 0 1;
    }

    #recent-searches .panel-title {
        text-style: bold;
        color: $text-muted;
        padding: 0 0 1 0;
    }

    #songs-panel:focus-within {
        border: solid $accent;
    }

    #albums-panel:focus-within {
        border: solid $accent;
    }

    #artists-panel:focus-within {
        border: solid $accent;
    }
    """

    search_mode: reactive[str] = reactive("music")
    is_loading: reactive[bool] = reactive(False)

    # A search supersedes the previous search; a suggestions or recent-searches
    # fetch supersedes the previous one of those (they fill the same overlay).
    # Separate groups: typing while a search runs must not cancel the search.
    # Drill-down fetches (artist / album selected) share one group so the
    # latest selection always wins: an artist's background full-songs fetch
    # must not land on top of an album track list picked after it.
    SEARCH_GROUP: ClassVar[str] = "search"
    SUGGEST_GROUP: ClassVar[str] = "search-suggest"
    DETAIL_GROUP: ClassVar[str] = "search-detail"

    # Filters to pass to ytmusicapi for music-only mode.
    _MUSIC_FILTERS: dict[str, str] = {
        "songs": "songs",
        "albums": "albums",
        "artists": "artists",
    }

    @staticmethod
    def _empty_results() -> dict[str, list[dict[str, Any]]]:
        return {"songs": [], "albums": [], "artists": []}

    def __init__(
        self,
        *,
        last_query: str | None = None,
        search_mode: str | None = None,
        search_results: dict[str, list[dict[str, Any]]] | None = None,
        detail_state: dict[str, Any] | None = None,
        albums_sort: str | None = None,
        cursor_row: int | None = None,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._debounce_timer: Timer | None = None
        self._last_query: str = ""
        self._search_results: dict[str, list[dict[str, Any]]] = self._empty_results()
        # Drill-down views. ``None`` means the panel shows search results.
        self._albums_view: list[dict[str, Any]] | None = None
        self._albums_suffix: str = ""
        self._songs_view: list[dict[str, Any]] | None = None
        self._songs_suffix: str = ""
        self._songs_entity_id: str | None = None
        # State restoration from navigation.
        self._restore_query = last_query
        self._restore_mode = search_mode
        self._restore_results = search_results
        self._restore_detail = detail_state
        self._restore_albums_sort = albums_sort
        self._restore_cursor_row = cursor_row
        self._restoring = False

    def compose(self) -> ComposeResult:
        mode_color = get_theme().primary
        with Vertical():
            with Horizontal(id="search-header"):
                yield Input(
                    placeholder="Search YouTube Music...",
                    id="search-input",
                )
                yield Static(f"[{mode_color}]▶[/{mode_color}] Music", id="search-mode")
            yield SuggestionList(id="suggestion-overlay")
            yield Static("", id="loading-msg", classes="loading-indicator")
            with Horizontal(id="search-results"):
                with Vertical(id="search-left"):
                    yield SearchResultPanel("Artists", id="artists-panel")
                    yield SearchResultPanel("Albums", id="albums-panel", sortable=True)
                with Vertical(id="songs-panel"):
                    yield Label("Songs", id="songs-title", classes="panel-title", markup=False)
                    yield TrackTable(
                        show_album=True,
                        show_index=True,
                        id="songs-table",
                    )

    def on_mount(self) -> None:
        if self._restore_mode:
            self.search_mode = self._restore_mode
        else:
            settings = get_settings()
            self.search_mode = settings.search.default_mode

        # Update mode label to match.
        mode_label = self.query_one("#search-mode", Static)
        mode_color = get_theme().primary
        display = (
            f"[{mode_color}]▶[/{mode_color}] Music"
            if self.search_mode == "music"
            else f"[{mode_color}]▶[/{mode_color}] All"
        )
        mode_label.update(display)

        # Restore the Albums sort first, so restored results load sorted.
        if self._restore_albums_sort:
            albums_panel = self.query_one("#albums-panel", SearchResultPanel)
            albums_panel.set_sort_mode(self._restore_albums_sort)
            self._restore_albums_sort = None

        # Restore previous search results if navigating back.
        has_restored = bool(self._restore_results and any(self._restore_results.values()))
        if has_restored:
            self._restoring = True
            # Older cached state may still carry a "playlists" key; keep
            # only the categories this page shows.
            restored = self._restore_results or {}
            self._search_results = {
                key: list(restored.get(key, [])) for key in self._empty_results()
            }
            self._last_query = self._restore_query or ""
            search_input = self.query_one("#search-input", Input)
            search_input.value = self._last_query
            self._populate_results(self._search_results)
            if self._restore_detail:
                self._apply_detail_state(self._restore_detail)
            # Restore cursor position in songs table.
            if self._restore_cursor_row is not None:
                try:
                    table = self.query_one("#songs-table", TrackTable)
                    if self._restore_cursor_row < table.row_count:
                        table.move_cursor(row=self._restore_cursor_row)
                except Exception:
                    pass
        self._restore_results = None
        self._restore_detail = None
        self._restore_cursor_row = None

        # Auto-focus the search input ONLY on fresh entry. If we restored
        # results from the page-state cache, leave focus on whatever the
        # user might want to interact with (results table) so navigation
        # back doesn't steal focus.
        if not has_restored:
            try:
                search_input = self.query_one("#search-input", Input)
                search_input.focus()
            except Exception:
                logger.debug("Failed to focus search input on fresh entry", exc_info=True)

    def on_unmount(self) -> None:
        """Clean up timers and release data references."""
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
            self._debounce_timer = None
        # Release potentially large search result data.
        self._search_results = self._empty_results()
        self._albums_view = None
        self._songs_view = None

    def get_nav_state(self) -> dict[str, Any]:
        """Return state to preserve when navigating away."""
        state: dict[str, Any] = {}
        if self._last_query:
            state["last_query"] = self._last_query
        if self.search_mode != "music":
            state["search_mode"] = self.search_mode
        if any(self._search_results.values()):
            state["search_results"] = self._search_results
        try:
            albums_panel = self.query_one("#albums-panel", SearchResultPanel)
            if albums_panel.sort_mode != "default":
                state["albums_sort"] = albums_panel.sort_mode
        except NoMatches:
            pass  # not composed yet
        table: TrackTable | None = None
        try:
            table = self.query_one("#songs-table", TrackTable)
            if table.cursor_row is not None:
                state["cursor_row"] = table.cursor_row
        except Exception:
            pass
        if self._albums_view is not None or self._songs_view is not None:
            songs_view = self._songs_view
            # An artist's full songs list may still have been growing in
            # the background; the table holds the latest contents.
            if songs_view is not None and table is not None:
                songs_view = list(table.tracks)
            state["detail_state"] = {
                "albums_view": self._albums_view,
                "albums_suffix": self._albums_suffix,
                "songs_view": songs_view,
                "songs_suffix": self._songs_suffix,
                "songs_entity_id": self._songs_entity_id,
            }
        return state

    def _apply_detail_state(self, detail: dict[str, Any]) -> None:
        """Re-show the drill-down views saved by ``get_nav_state``."""
        albums = detail.get("albums_view")
        if albums is not None:
            self._show_albums(albums, detail.get("albums_suffix", ""))
        songs = detail.get("songs_view")
        if songs is not None:
            self._show_songs(songs, detail.get("songs_suffix", ""), detail.get("songs_entity_id"))

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def on_input_changed(self, event: Input.Changed) -> None:
        """Debounce input changes to fetch suggestions."""
        if event.input.id != "search-input":
            return

        # Suppress suggestions triggered by restoring saved input value.
        if self._restoring:
            self._restoring = False
            return

        query = event.value.strip()

        # The displayed results are tied to ``_last_query``. Once the user
        # types something different, those rows are stale — clear them so
        # that pressing Escape (which focuses the songs-table when it has
        # rows) doesn't strand the user on results from a previous query.
        # Skip clearing while a search is in flight — the worker will
        # populate fresh results when it finishes, and resetting _last_query
        # mid-flight causes the "press Enter twice" bug.
        if query != self._last_query and any(self._search_results.values()) and not self.is_loading:
            self._clear_stale_results()

        if not query:
            self._hide_suggestions()
            self._show_recent_searches()
            return

        # Don't fetch suggestions while a search is already in flight —
        # the overlay would cover incoming results.
        if self.is_loading:
            return

        # Cancel any pending debounce.
        if self._debounce_timer is not None:
            self._debounce_timer.stop()

        settings = get_settings()
        if settings.search.predictive:
            self._debounce_timer = self.set_timer(0.3, lambda: self._fetch_suggestions(query))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Execute search when Enter is pressed."""
        if event.input.id != "search-input":
            return

        query = event.value.strip()
        if not query:
            return

        # Cancel any pending suggestion debounce so it doesn't re-show
        # the overlay after we hide it.
        if self._debounce_timer is not None:
            self._debounce_timer.stop()
            self._debounce_timer = None
        self._hide_suggestions()
        self._last_query = query
        self._start_search(query)

    def on_key(self, event: object) -> None:
        """Handle Escape on the search input: hide suggestions + defocus."""
        from textual.events import Key

        if not isinstance(event, Key):
            return
        if event.key != "escape":
            return

        # Only act when the search input is focused OR the suggestions
        # dropdown is visible. Otherwise let Escape bubble normally.
        focused = self.app.focused
        input_focused = focused is not None and getattr(focused, "id", None) == "search-input"

        suggestions_visible = False
        try:
            overlay = self.query_one("#suggestion-overlay", SuggestionList)
            suggestions_visible = overlay.has_class("visible")
        except Exception:
            pass

        if not (input_focused or suggestions_visible):
            return

        event.stop()
        event.prevent_default()
        if suggestions_visible:
            self._hide_suggestions()
        # Move focus to the songs results table if it has rows; otherwise
        # blur entirely so vim-style nav keys reach the app.
        try:
            songs_table = self.query_one("#songs-table", TrackTable)
            if songs_table.row_count > 0:
                songs_table.focus()
            else:
                self.app.set_focus(None)
        except Exception:
            try:
                self.app.set_focus(None)
            except Exception:
                logger.debug("Failed to clear focus on Escape", exc_info=True)

    # ------------------------------------------------------------------
    # Suggestions
    # ------------------------------------------------------------------

    def _fetch_suggestions(self, query: str) -> None:
        """Kick off an async worker to fetch suggestions."""
        self.run_worker(
            self._load_suggestions(query),
            name="suggestions",
            group=self.SUGGEST_GROUP,
            exclusive=True,
        )

    async def _load_suggestions(self, query: str) -> None:
        """Fetch predictive suggestions from the API."""
        try:
            ytmusic = cast("YTMHostBase", self.app).ytmusic
            assert ytmusic is not None
            suggestions = await ytmusic.get_search_suggestions(query)
            # Don't show suggestions if a search was submitted while we
            # were fetching — the overlay would cover the incoming results.
            if self.is_loading:
                return
            overlay = self.query_one("#suggestion-overlay", SuggestionList)
            overlay.show_suggestions(suggestions)
        except Exception:
            logger.exception("Failed to load suggestions for %r", query)

    def _hide_suggestions(self) -> None:
        try:
            overlay = self.query_one("#suggestion-overlay", SuggestionList)
            overlay.hide()
        except Exception:
            logger.debug("Failed to hide search suggestions", exc_info=True)

    def _show_recent_searches(self) -> None:
        """Display recent search history when input is empty."""
        self.run_worker(
            self._load_recent_searches(), name="recent", group=self.SUGGEST_GROUP, exclusive=True
        )

    async def _load_recent_searches(self) -> None:
        """Load and display recent searches from history."""
        try:
            history = cast("YTMHostBase", self.app).history
            assert history is not None
            entries = await history.get_search_history(limit=10)
            if entries:
                suggestions = [entry["query"] for entry in entries]
                overlay = self.query_one("#suggestion-overlay", SuggestionList)
                overlay.show_suggestions(suggestions)
        except Exception:
            logger.debug("Could not load recent searches", exc_info=True)

    # ------------------------------------------------------------------
    # Suggestion selection
    # ------------------------------------------------------------------

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Handle suggestion item click — populate input and search."""
        list_view = event.list_view
        if list_view.id == "suggestion-list":
            overlay = self.query_one("#suggestion-overlay", SuggestionList)
            idx = list_view.index
            if idx is not None and 0 <= idx < len(overlay.suggestions):
                query = overlay.suggestions[idx]
                # Cancel pending debounce and suppress the on_input_changed
                # that fires from setting the input value programmatically.
                if self._debounce_timer is not None:
                    self._debounce_timer.stop()
                    self._debounce_timer = None
                search_input = self.query_one("#search-input", Input)
                # Setting .value only fires on_input_changed when the value
                # actually changes. If the picked suggestion equals the current
                # text, no Changed event arrives to reset _restoring — so only
                # arm it when the value will change, else it leaks and swallows
                # the user's next real keystroke.
                if search_input.value != query:
                    self._restoring = True
                    search_input.value = query
                else:
                    self._restoring = False
                self._hide_suggestions()
                self._last_query = query
                self._start_search(query)

    # ------------------------------------------------------------------
    # Search execution
    # ------------------------------------------------------------------

    def _start_search(self, query: str) -> None:
        """Run the search as this page's worker.

        A suggestions fetch still in flight is cancelled: landing after a
        fast search, it would cover the results with the overlay. So is a
        drill-down fetch: the new results would otherwise be overwritten by
        the artist or album it was loading.
        """
        self.workers.cancel_group(self, self.SUGGEST_GROUP)
        self.workers.cancel_group(self, self.DETAIL_GROUP)
        self.run_worker(
            self._execute_search(query), name="search", group=self.SEARCH_GROUP, exclusive=True
        )

    async def _execute_search(self, query: str) -> None:
        """Run the search and populate all result panels."""
        self.is_loading = True
        self._update_loading("Searching...")

        try:
            if self.search_mode == "music":
                results = await self._search_music(query)
            else:
                results = await self._search_all(query)

            self._search_results = results
            self._last_query = query
            self._populate_results(results)

            # Log the search to history.
            total_count = sum(len(v) for v in results.values())
            try:
                history = cast("YTMHostBase", self.app).history
                assert history is not None
                await history.log_search(
                    query=query,
                    filter_mode=self.search_mode,
                    result_count=total_count,
                )
            except Exception:
                logger.debug("Failed to log search to history", exc_info=True)

            self._update_loading("")
        except asyncio.CancelledError:
            # Worker was cancelled (exclusive collision, navigation away,
            # focus-change side effect, etc). Clear the loading indicator
            # so the UI doesn't lie about an in-flight search, then re-raise
            # so the worker tears down properly.
            logger.debug("search: worker cancelled for query=%r", query)
            self._update_loading("")
            raise
        except Exception:
            logger.exception("Search failed for query=%r", query)
            self._update_loading("Search failed. Try again.")
        finally:
            self.is_loading = False

    async def _search_music(self, query: str) -> dict[str, list[dict[str, Any]]]:
        """Execute filtered searches for each category (music-only mode)."""
        results = self._empty_results()

        ytmusic = cast("YTMHostBase", self.app).ytmusic
        assert ytmusic is not None
        # Run the per-category searches concurrently.
        tasks = {
            category: ytmusic.search(query, filter=api_filter, limit=10)
            for category, api_filter in self._MUSIC_FILTERS.items()
        }

        gathered = await asyncio.gather(*tasks.values(), return_exceptions=True)

        for category, result in zip(tasks.keys(), gathered):
            if isinstance(result, Exception):
                logger.error("Search for %s failed: %s", category, result)
            elif isinstance(result, list):
                results[category] = result

        return results

    async def _search_all(self, query: str) -> dict[str, list[dict[str, Any]]]:
        """Execute a single unfiltered search and categorize results."""
        results = self._empty_results()

        ytmusic = cast("YTMHostBase", self.app).ytmusic
        assert ytmusic is not None
        raw = await ytmusic.search(query, filter=None, limit=40)

        for item in raw:
            result_type = item.get("resultType", "")
            if result_type == "song" or result_type == "video":
                results["songs"].append(item)
            elif result_type == "album":
                results["albums"].append(item)
            elif result_type == "artist":
                results["artists"].append(item)

        return results

    # ------------------------------------------------------------------
    # Populate UI
    # ------------------------------------------------------------------

    def _populate_results(self, results: dict[str, list[dict[str, Any]]]) -> None:
        """Push search results into every panel, dropping any drill-down."""
        artists_panel = self.query_one("#artists-panel", SearchResultPanel)
        artists_panel.load_items(results.get("artists", []))

        self._show_albums(results.get("albums", []), "")
        self._albums_view = None

        self._show_songs(normalize_tracks(results.get("songs", [])), "", None)
        self._songs_view = None

    def _show_albums(self, albums: list[dict[str, Any]], suffix: str) -> None:
        """Fill the Albums panel and record it as a drill-down view."""
        self._albums_view = albums
        self._albums_suffix = suffix
        panel = self.query_one("#albums-panel", SearchResultPanel)
        panel.load_items(albums)
        panel.set_suffix(suffix)

    def _show_songs(self, tracks: list[dict[str, Any]], suffix: str, entity_id: str | None) -> None:
        """Fill the Songs table (normalized *tracks*) and record the view."""
        self._songs_view = tracks
        self._songs_suffix = suffix
        self._songs_entity_id = entity_id
        self.query_one("#songs-table", TrackTable).load_tracks(tracks)
        title = f"Songs \u00b7 {isolate_bidi(suffix)}" if suffix else "Songs"
        self.query_one("#songs-title", Label).update(title)

    def _clear_stale_results(self) -> None:
        """Empty all result panels.

        Called when the user types a query that no longer matches what's
        on screen, so a follow-up Escape doesn't focus the songs-table on
        results from a previous search.
        """
        self.workers.cancel_group(self, self.DETAIL_GROUP)
        self._update_loading("")
        self._search_results = self._empty_results()
        self._last_query = ""
        try:
            self._populate_results(self._search_results)
        except Exception:
            logger.debug("Failed to clear stale search results", exc_info=True)

    def _update_loading(self, text: str) -> None:
        try:
            label = self.query_one("#loading-msg", Static)
            label.update(text)
        except Exception:
            logger.debug("Failed to update search loading indicator", exc_info=True)

    # ------------------------------------------------------------------
    # Mode toggle
    # ------------------------------------------------------------------

    def on_click(self, event: Click) -> None:
        """Toggle search mode when the mode label is clicked."""
        widget = event.widget
        if widget is None:
            return
        # Match the #search-mode Static or any child of it.
        try:
            if (
                widget.id == "search-mode"
                or self.query_one("#search-mode", Static) in widget.ancestors
            ):
                event.stop()
                self._toggle_search_mode()
        except Exception:
            pass

    def _toggle_search_mode(self) -> None:
        """Switch between music-only and all-results mode."""
        if self.search_mode == "music":
            self.search_mode = "all"
        else:
            self.search_mode = "music"

        # Update the mode indicator.
        mode_label = self.query_one("#search-mode", Static)
        mode_color = get_theme().primary
        display = (
            f"[{mode_color}]▶[/{mode_color}] Music"
            if self.search_mode == "music"
            else f"[{mode_color}]▶[/{mode_color}] All"
        )
        mode_label.update(display)

        # Re-run the last search with the new mode if we have a query.
        if self._last_query:
            self._start_search(self._last_query)

    # ------------------------------------------------------------------
    # Track and item selection handlers
    # ------------------------------------------------------------------

    async def on_track_table_track_selected(self, event: TrackTable.TrackSelected) -> None:
        """Play the selected song and populate the queue with search results."""
        event.stop()
        table = self.query_one("#songs-table", TrackTable)
        host = cast("YTMHostBase", self.app)
        await host._replace_queue_and_play(
            table.tracks,
            entity_id=self._songs_entity_id,
            start_index=event.index,
            autoplay=False,
        )
        await host.play_track(event.track)

    def on_search_result_panel_item_selected(self, event: SearchResultPanel.ItemSelected) -> None:
        """Drill down in place: an artist fills Albums + Songs, an album fills Songs."""
        event.stop()
        item = event.item_data
        host = cast("YTMHostBase", self.app)

        if event.panel_id == "artists-panel":
            browse_id = item.get("browseId") or item.get("artist_id")
            name = item.get("artist") or item.get("title") or item.get("name") or "Unknown artist"
            if not browse_id:
                host.notify("No ID available for this artist.", severity="warning", timeout=2)
                return
            self.run_worker(
                self._load_artist(browse_id, name),
                name="artist-detail",
                group=self.DETAIL_GROUP,
                exclusive=True,
            )

        elif event.panel_id == "albums-panel":
            browse_id = item.get("browseId") or item.get("album_id")
            title = item.get("title") or "Unknown album"
            if not browse_id:
                host.notify("No ID available for this album.", severity="warning", timeout=2)
                return
            self.run_worker(
                self._load_album(browse_id, title),
                name="album-detail",
                group=self.DETAIL_GROUP,
                exclusive=True,
            )

    async def _load_artist(self, browse_id: str, name: str) -> None:
        """Fill Albums with the artist's discography and Songs with their songs.

        Shows the ~5-song preview straight away, then swaps in the artist's
        full songs list. That second fetch runs inside this worker so that a
        later selection (which cancels the DETAIL_GROUP) also cancels it.
        """
        self._update_loading(f"Loading {name}\u2026")
        try:
            ytmusic = cast("YTMHostBase", self.app).ytmusic
            assert ytmusic is not None
            data = await ytmusic.get_artist(browse_id)
            if not data:
                self._update_loading("Couldn't load this artist.")
                return
            await expand_artist_discography(ytmusic, data)
            name = data.get("name") or name

            releases: list[dict[str, Any]] = []
            for key in ("albums", "singles"):
                section = data.get(key)
                if isinstance(section, dict):
                    releases.extend(
                        {**release, "category": "artist_album"}
                        for release in section.get("results", [])
                        if isinstance(release, dict)
                    )
            self._show_albums(releases, name)

            songs_section = data.get("songs")
            if not isinstance(songs_section, dict):
                songs_section = {}
            self._show_songs(
                normalize_tracks(songs_section.get("results", [])),
                f"Top songs: {name}",
                browse_id,
            )
            self._update_loading("")

            songs_browse_id = songs_section.get("browseId")
            if songs_browse_id:
                table = self.query_one("#songs-table", TrackTable)
                await load_full_artist_songs(ytmusic, songs_browse_id, table)
                self._songs_view = list(table.tracks)
        except asyncio.CancelledError:
            # A newer selection or search took over; it owns the loading line.
            raise
        except Exception:
            logger.exception("Failed to load artist %s in search", browse_id)
            self._update_loading("Couldn't load this artist.")

    async def _load_album(self, browse_id: str, title: str) -> None:
        """Fill Songs with the album's track list; Albums is left as it is."""
        self._update_loading(f"Loading {title}\u2026")
        try:
            ytmusic = cast("YTMHostBase", self.app).ytmusic
            assert ytmusic is not None
            data = await ytmusic.get_album(browse_id)
            if not data:
                self._update_loading("Couldn't load this album.")
                return
            title = data.get("title") or title
            self._show_songs(normalize_tracks(data.get("tracks", [])), title, browse_id)
            self._update_loading("")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to load album %s in search", browse_id)
            self._update_loading("Couldn't load this album.")

    def focused_entity(self) -> tuple[dict[str, Any], str] | None:
        """The highlighted album or artist when its panel has focus.

        Lets the app-level Add to Queue / Play Next keys act on an album
        row the way they act on a song row. Returns ``(item, item_type)``,
        with an empty item when the panel has focus but no row is
        highlighted yet, or None when focus is anywhere else (e.g. the
        Songs table).
        """
        node = self.app.focused
        while node is not None and node is not self:
            if isinstance(node, SearchResultPanel):
                item_type = _PANEL_ITEM_TYPES.get(node.id or "")
                if item_type is None:
                    return None
                return node.highlighted_item() or {}, item_type
            node = node.parent
        return None

    def on_search_result_panel_item_right_clicked(
        self, event: SearchResultPanel.ItemRightClicked
    ) -> None:
        """Open context menu for right-clicked album/artist."""
        from ytm_player.ui.popups.actions import ActionsPopup

        item = event.item_data
        panel_id = event.panel_id
        host = cast("YTMHostBase", self.app)

        item_type = _PANEL_ITEM_TYPES.get(panel_id, "track")

        def _handle_action(action_id: str | None) -> None:
            if action_id is None:
                return

            if action_id in ("play_all", "shuffle_play"):
                host.run_worker(host._play_entity_and_navigate(action_id, item, item_type))
                return

            if action_id == "toggle_subscribe":
                browse_id = item.get("browseId") or item.get("artist_id") or ""
                if not browse_id:
                    host.notify("No ID available for this item.", severity="warning", timeout=2)
                else:
                    host.run_worker(host._toggle_artist_subscribe_simple(browse_id))
                return

            if action_id == "copy_link":
                browse_id = (
                    item.get("browseId")
                    or item.get("album_id")
                    or item.get("playlistId")
                    or item.get("artist_id")
                    or ""
                )
                if browse_id:
                    link = f"https://music.youtube.com/browse/{browse_id}"
                    if copy_to_clipboard(link):
                        host.notify("Link copied", timeout=2)
                    else:
                        host.notify(link, timeout=5, markup=False)
                return

            host.run_worker(host._dispatch_entity_action(action_id, item, item_type))

        host.push_screen(ActionsPopup(item, item_type=item_type, source="search"), _handle_action)

    # ------------------------------------------------------------------
    # Vim-style action handler
    # ------------------------------------------------------------------

    async def handle_action(self, action: Action, count: int = 1) -> None:
        """Process vim-style navigation actions dispatched from the app."""
        match action:
            case (
                Action.MOVE_DOWN
                | Action.MOVE_UP
                | Action.PAGE_DOWN
                | Action.PAGE_UP
                | Action.GO_TOP
                | Action.GO_BOTTOM
                | Action.SELECT
                | Action.MARK_TOGGLE
                | Action.MARK_RANGE
                | Action.MARK_CLEAR
            ):
                # Delegate to whichever focusable child has focus.
                focused = self.app.focused
                if focused is not None:
                    # If focused widget is or lives inside a TrackTable, delegate.
                    track_table = focused if isinstance(focused, TrackTable) else None
                    if track_table is None:
                        try:
                            track_table = focused.query_one(TrackTable)
                        except Exception:
                            logger.debug(
                                "Failed to find TrackTable for focused widget", exc_info=True
                            )
                    if track_table is not None:
                        await track_table.handle_action(action, count)
                        return

                    # For ListViews in result panels, handle basic navigation.
                    if isinstance(focused, ListView):
                        if action == Action.MOVE_DOWN:
                            focused.action_cursor_down()
                        elif action == Action.MOVE_UP:
                            focused.action_cursor_up()
                        elif action == Action.SELECT:
                            focused.action_select_cursor()

            case Action.TOGGLE_SEARCH_MODE:
                self._toggle_search_mode()

            case Action.FILTER:
                # Focus the search input.
                search_input = self.query_one("#search-input", Input)
                search_input.focus()

            case Action.SEARCH:
                search_input = self.query_one("#search-input", Input)
                search_input.focus()
