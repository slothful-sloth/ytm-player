"""A titled, sortable list of artists or albums, backed by a DataTable.

The Library page shows lists of hundreds or thousands of artists and albums.
A ``DataTable`` renders only the rows on screen, so it fills in a fraction of
a second where a ``ListView`` of the same size (one widget per row) takes
several. The row text and sort rules here are shared with the Search page's
result panels, which stay ``ListView``-based because they hold a few dozen
results at most.
"""

from __future__ import annotations

import random
from typing import Any, ClassVar

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.widget import Widget
from textual.widgets import DataTable, Input, Label, Static

from ytm_player.utils.bidi import isolate_bidi
from ytm_player.utils.formatting import extract_artist

# ---------------------------------------------------------------------------
# Row text and sort order (shared with the Search page)
# ---------------------------------------------------------------------------


def entity_title(item: dict[str, Any]) -> str:
    """The name an item is listed and sorted by."""
    return str(item.get("title") or item.get("name") or item.get("artist") or "")


def entity_year(item: dict[str, Any]) -> int | None:
    year = str(item.get("year") or "")[:4]
    return int(year) if len(year) == 4 and year.isdigit() else None


def sort_entities(items: list[dict[str, Any]], mode: str, seed: int = 0) -> list[dict[str, Any]]:
    """Return *items* in *mode* order: default, alpha, date or shuffle.

    ``sorted`` is stable, so items with equal keys (same title, same year,
    or no year at all) keep their loaded order. A shuffle with the same
    *seed* gives the same order, so it survives navigating away and back.
    """
    if mode == "alpha":
        return sorted(items, key=lambda i: entity_title(i).casefold())
    if mode == "date":

        def by_year(item: dict[str, Any]) -> tuple[bool, int]:
            year = entity_year(item)
            return (year is None, -(year or 0))

        return sorted(items, key=by_year)
    out = list(items)
    if mode == "shuffle":
        random.Random(seed).shuffle(out)
    return out


def release_title(item: dict[str, Any]) -> str:
    """An album's title, with its release type after it unless it's an Album."""
    # isolate_bidi: an RTL title must not reorder the suffix added after it.
    title = isolate_bidi(entity_title(item) or "Unknown")
    release_type = item.get("type", "")
    if release_type and release_type != "Album":
        title += f" · {release_type}"
    return title


def format_entity_parts(item: dict[str, Any]) -> tuple[str, str]:
    """Split a result item into (title, detail) for a two-column row.

    The title takes the free width and is cut with "…" when it doesn't
    fit, so nothing is truncated here; the detail (year, subscriber count)
    sits right-aligned after it.
    """
    result_type = item.get("resultType", item.get("category", ""))
    title = isolate_bidi(entity_title(item) or "Unknown")
    detail = ""

    if result_type in ("album", "albums"):
        artist = extract_artist(item)
        if artist:
            title += f" - {artist}"
        detail = str(item.get("year") or "")

    elif result_type in ("artist", "artists"):
        detail = str(item.get("subscribers") or "")

    elif result_type in ("artist_album", "library_album"):
        # An artist's own discography, or a saved album: show the release
        # type (Single / EP) after the title; the artist has its own column.
        title = release_title(item)
        detail = str(item.get("year") or "")

    return title, detail


# ---------------------------------------------------------------------------
# The table
# ---------------------------------------------------------------------------

_COLUMN_LABELS = {"title": "Title", "artist": "Artist", "year": "Year", "count": "Tracks"}


def item_key(item: dict[str, Any]) -> str:
    """The id a row is found by: an album's or artist's browseId, a playlist's id."""
    return str(item.get("browseId") or item.get("playlistId") or "")


def _count_text(item: dict[str, Any]) -> str:
    count = item.get("count")
    return "" if count is None else str(count)


def _cell(item: dict[str, Any], column: str) -> Text:
    if column == "count":
        return Text(_count_text(item), justify="right", no_wrap=True)
    if column == "artist":
        return Text(isolate_bidi(extract_artist(item)), no_wrap=True, overflow="ellipsis")
    if column == "year":
        return Text(str(item.get("year") or ""), justify="right", no_wrap=True)
    category = item.get("category", "")
    if category in ("artist_album", "library_album"):
        title = release_title(item)
    else:
        title = isolate_bidi(entity_title(item) or "Unknown")
    return Text(title, no_wrap=True, overflow="ellipsis")


class EntityTable(DataTable):
    """The rows of an ``EntityPanel``; one click or Enter opens a row."""

    DEFAULT_CSS = """
    /* scrollbar-gutter: stable keeps the vertical scrollbar's cells
       reserved even while it's hidden, so the columns fitted to the width
       still fit once a long list brings the scrollbar in. */
    EntityTable {
        height: 1fr;
        width: 1fr;
        scrollbar-size-horizontal: 0;
        scrollbar-gutter: stable;
    }
    EntityTable > .datatable--cursor {
        background: $selected-item;
    }
    """

    _YEAR_WIDTH = 4

    def __init__(
        self, columns: tuple[str, ...], *, show_header: bool = False, id: str | None = None
    ) -> None:
        super().__init__(cursor_type="row", show_header=show_header, zebra_stripes=False, id=id)
        self._column_keys = columns
        self._rows: list[dict[str, Any]] = []

    def on_mount(self) -> None:
        for key in self._column_keys:
            self.add_column(_COLUMN_LABELS[key], key=key, width=1)
        self._fit_columns()

    @property
    def rows_items(self) -> list[dict[str, Any]]:
        return self._rows

    def load(self, items: list[dict[str, Any]]) -> None:
        self._rows = list(items)
        self.clear()
        self.add_rows([tuple(_cell(item, key) for key in self._column_keys) for item in self._rows])
        self._fit_columns()
        # The width is only final once the layout has settled.
        self.call_after_refresh(self._fit_columns)

    def item_at(self, row: int | None) -> dict[str, Any] | None:
        if row is not None and 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def on_resize(self, event: events.Resize) -> None:
        self._fit_columns()

    def _fit_columns(self) -> None:
        """Title takes what Artist and Year leave; Artist gets up to a third."""
        if not self.columns:
            return
        width = self.scrollable_content_region.width or self.size.width
        if width <= 0:
            return
        pad = 2 * self.cell_padding
        available = width - pad * len(self.columns)
        widths: dict[str, int] = {}
        if "year" in self._column_keys:
            widths["year"] = self._YEAR_WIDTH
        if "count" in self._column_keys:
            widths["count"] = max(
                (len(_count_text(i)) for i in self._rows), default=len(_COLUMN_LABELS["count"])
            )
            if self.show_header:
                widths["count"] = max(widths["count"], len(_COLUMN_LABELS["count"]))
        if "artist" in self._column_keys:
            longest = max(
                (len(extract_artist(i)) for i in self._rows), default=len(_COLUMN_LABELS["artist"])
            )
            widths["artist"] = max(6, min(longest, available // 3))
        widths["title"] = max(8, available - sum(widths.values()))
        for column in self.columns.values():
            key = column.key.value
            if key in widths:
                column.width = widths[key]
                column.auto_width = False
        self._require_update_dimensions = True
        self.refresh()

    def on_click(self, event: events.Click) -> None:
        meta = event.style.meta
        row = meta.get("row") if meta else None
        if row is None or row < 0 or row >= len(self._rows):
            return
        event.stop()
        event.prevent_default()
        self.focus()
        self.move_cursor(row=row)
        panel = self._panel()
        if panel is None:
            return
        if event.button == 1:
            panel.post_message(EntityPanel.ItemSelected(self._rows[row], panel.id or ""))
        elif event.button == 3:
            panel.post_message(EntityPanel.ItemRightClicked(self._rows[row], panel.id or ""))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        item = self.item_at(event.cursor_row)
        panel = self._panel()
        if item is not None and panel is not None:
            panel.post_message(EntityPanel.ItemSelected(item, panel.id or ""))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        item = self.item_at(event.cursor_row)
        panel = self._panel()
        if item is not None and panel is not None and self.has_focus:
            panel.post_message(EntityPanel.ItemHighlighted(item, panel.id or ""))

    def _panel(self) -> EntityPanel | None:
        node = self.parent
        while node is not None and not isinstance(node, EntityPanel):
            node = node.parent
        return node


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------

# "default" keeps the order the items were loaded in; for playlists that is
# YouTube Music's own, most recently used or changed first.
SORT_LABELS = {"shuffle": "⤨ Shuffle", "alpha": "A–Z", "date": "Date", "default": "Recent"}


class EntityPanel(Widget):
    """A titled list of artists or albums with sort buttons and a filter.

    *sort_options* names the buttons on the title line, for example
    ``("shuffle", "alpha")``. Clicking the active Shuffle button shuffles
    again; the order is kept as a seed, so it survives navigation.
    """

    DEFAULT_CSS = """
    EntityPanel {
        height: 1fr;
        width: 1fr;
        border: solid $secondary;
        padding: 0 1;
    }
    EntityPanel:focus-within {
        border: solid $accent;
    }
    EntityPanel .panel-header {
        height: 1;
        margin: 0 0 1 0;
    }
    EntityPanel .panel-title {
        width: 1fr;
        text-style: bold;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    EntityPanel .panel-action {
        width: auto;
        height: 1;
        padding: 0 1;
        margin: 0 1 0 0;
        color: $primary;
    }
    EntityPanel .panel-action:hover {
        background: $primary 30%;
    }
    EntityPanel .sort-option {
        width: auto;
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    EntityPanel .sort-option:hover {
        background: $primary 30%;
    }
    EntityPanel .sort-option.active {
        color: $primary;
        text-style: bold;
    }
    EntityPanel .entity-filter {
        display: none;
        height: 3;
    }
    EntityPanel .entity-filter.visible {
        display: block;
    }
    EntityPanel .panel-count {
        height: 1;
        color: $text-muted;
    }
    """

    class ItemSelected(Message):
        """A row was opened (Enter or a click)."""

        def __init__(self, item_data: dict[str, Any], panel_id: str) -> None:
            super().__init__()
            self.item_data = item_data
            self.panel_id = panel_id

    class ItemHighlighted(Message):
        """The cursor moved onto a row while the list had focus."""

        def __init__(self, item_data: dict[str, Any], panel_id: str) -> None:
            super().__init__()
            self.item_data = item_data
            self.panel_id = panel_id

    class ItemRightClicked(Message):
        """A row was right-clicked."""

        def __init__(self, item_data: dict[str, Any], panel_id: str) -> None:
            super().__init__()
            self.item_data = item_data
            self.panel_id = panel_id

    class ActionClicked(Message):
        """A title-line button (one of *actions*) was clicked."""

        def __init__(self, panel_id: str, action: str) -> None:
            super().__init__()
            self.panel_id = panel_id
            self.action = action

    class SortChanged(Message):
        """The user picked a sort or shuffled again."""

        def __init__(self, panel_id: str) -> None:
            super().__init__()
            self.panel_id = panel_id

    SORT_MODES: ClassVar[tuple[str, ...]] = ("default", "alpha", "date", "shuffle")

    def __init__(
        self,
        title: str,
        *,
        columns: tuple[str, ...] = ("title",),
        sort_options: tuple[str, ...] = (),
        sort_mode: str = "default",
        seed: int | None = None,
        show_header: bool = False,
        nouns: tuple[str, str] = ("item", "items"),
        actions: tuple[tuple[str, str], ...] = (),
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes)
        self._title = title
        self._columns = columns
        self._sort_options = sort_options
        self.sort_mode = sort_mode if sort_mode in self.SORT_MODES else "default"
        self.seed = seed if seed is not None else random.randrange(2**31)
        self._show_header = show_header
        self._nouns = nouns
        self._actions = actions
        self._source_items: list[dict[str, Any]] = []
        self._filter = ""
        self._message = ""

    def compose(self) -> ComposeResult:
        with Horizontal(classes="panel-header"):
            yield Label(self._title, classes="panel-title", markup=False)
            for action, label in self._actions:
                yield Static(
                    label, classes="panel-action", id=f"{self.id}-action-{action}", markup=False
                )
            for option in self._sort_options:
                yield Static(
                    SORT_LABELS[option],
                    classes="sort-option",
                    id=f"{self.id}-sort-{option}",
                    markup=False,
                )
        yield EntityTable(self._columns, show_header=self._show_header, id=f"{self.id}-table")
        yield Input(placeholder="Filter…", classes="entity-filter")
        yield Static("", classes="panel-count", markup=False)

    def on_mount(self) -> None:
        self._mark_active_sort()

    # -- contents ------------------------------------------------------

    @property
    def table(self) -> EntityTable:
        return self.query_one(EntityTable)

    @property
    def items(self) -> list[dict[str, Any]]:
        """The items as loaded, before sorting and filtering."""
        return list(self._source_items)

    @property
    def shown_items(self) -> list[dict[str, Any]]:
        return self.table.rows_items

    def load_items(self, items: list[dict[str, Any]]) -> None:
        """Replace the list with *items*, in the current sort and filter."""
        self._source_items = list(items)
        self._message = ""
        self._render_rows()

    def show_message(self, text: str) -> None:
        """Empty the list and show *text* (loading, error) on the count line."""
        self._source_items = []
        self._message = text
        self._render_rows()

    def _render_rows(self) -> None:
        rows = sort_entities(self._source_items, self.sort_mode, self.seed)
        if self._filter:
            needle = self._filter.casefold()
            rows = [
                i
                for i in rows
                if needle in entity_title(i).casefold() or needle in extract_artist(i).casefold()
            ]
        self.table.load(rows)
        self._update_count(len(rows))

    def _update_count(self, shown: int) -> None:
        label = self.query_one(".panel-count", Static)
        if self._message:
            label.update(self._message)
            return
        total = len(self._source_items)
        noun = self._nouns[0] if total == 1 else self._nouns[1]
        label.update(f"{shown} of {total} {noun}" if self._filter else f"{total} {noun}")

    def set_suffix(self, suffix: str) -> None:
        """Show what the panel holds after its title, e.g. "Albums · Name"."""
        # isolate_bidi: an RTL artist/album name must not reorder the title.
        text = f"{self._title} · {isolate_bidi(suffix)}" if suffix else self._title
        self.query_one(".panel-title", Label).update(text)

    # -- cursor ----------------------------------------------------------

    def highlighted_item(self) -> dict[str, Any] | None:
        """The item under the cursor, or None when the list is empty."""
        table = self.table
        if table.row_count == 0:
            return None
        return table.item_at(table.cursor_row)

    @property
    def cursor_row(self) -> int:
        return self.table.cursor_row

    def move_cursor(self, row: int) -> None:
        table = self.table
        if 0 <= row < table.row_count:
            table.move_cursor(row=row, animate=False)

    def move_cursor_to(self, key: str | None) -> bool:
        """Put the cursor on the row whose ``item_key`` is *key*."""
        if not key:
            return False
        for row, item in enumerate(self.shown_items):
            if item_key(item) == key:
                self.move_cursor(row)
                return True
        return False

    # -- sorting -----------------------------------------------------------

    def set_sort_mode(self, mode: str, *, reshuffle: bool = False) -> None:
        if mode not in self.SORT_MODES:
            return
        if mode == "shuffle" and reshuffle:
            self.seed = random.randrange(2**31)
        self.sort_mode = mode
        self._mark_active_sort()
        self._render_rows()

    def _mark_active_sort(self) -> None:
        for option in self._sort_options:
            button = self.query_one(f"#{self.id}-sort-{option}", Static)
            button.set_class(option == self.sort_mode, "active")

    def on_click(self, event: events.Click) -> None:
        widget = event.widget
        if event.button != 1 or widget is None:
            return
        if widget.has_class("panel-action"):
            event.stop()
            action = (widget.id or "").rsplit("-action-", 1)[-1]
            self.post_message(self.ActionClicked(self.id or "", action))
            return
        if not widget.has_class("sort-option"):
            return
        event.stop()
        option = (widget.id or "").rsplit("-sort-", 1)[-1]
        self.set_sort_mode(option, reshuffle=option == "shuffle" and self.sort_mode == "shuffle")
        self.post_message(self.SortChanged(self.id or ""))

    # -- filter --------------------------------------------------------------

    def show_filter(self) -> None:
        box = self.query_one(".entity-filter", Input)
        box.add_class("visible")
        box.focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._filter = event.value.strip()
        self._render_rows()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter hands the keyboard back to the list; an empty filter closes."""
        event.stop()
        if not event.value.strip():
            event.input.remove_class("visible")
        self.table.focus()
