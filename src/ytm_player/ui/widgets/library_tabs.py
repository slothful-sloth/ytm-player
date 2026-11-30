"""The Library's section menu, shown on every page that is part of the Library.

Artists, Albums and Playlists are tabs of the Library page itself; Liked
Songs and Recent are pages of their own that show the same menu, so all six
read as one set of tabs.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from textual.app import ComposeResult
from textual.events import Click
from textual.widget import Widget
from textual.widgets import Static

if TYPE_CHECKING:
    from ytm_player.app._base import YTMHostBase

# (key, label), in menu order.
TABS: tuple[tuple[str, str], ...] = (
    ("artists", "Artists"),
    ("albums", "Albums"),
    ("playlists", "Playlists"),
    ("subs", "Subs"),
    ("liked", "Liked Songs"),
    ("recent", "Recent"),
)

# Tabs that are sections of the Library page.
LIBRARY_PAGE_TABS: tuple[str, ...] = ("artists", "albums", "playlists")

# Tabs that are pages of their own.
TAB_PAGES: dict[str, str] = {"liked": "liked_songs", "recent": "recently_played"}


class LibraryTabs(Widget):
    """A one-line row of section names; *active* is highlighted."""

    DEFAULT_CSS = """
    LibraryTabs {
        layout: horizontal;
        height: 1;
        padding: 0 1;
        margin: 0 0 1 0;
    }
    LibraryTabs .lib-tab {
        width: auto;
        height: 1;
        padding: 0 1;
        margin: 0 1 0 0;
        color: $text-muted;
    }
    LibraryTabs .lib-tab:hover {
        background: $accent 30%;
        color: $text;
    }
    LibraryTabs .lib-tab.active {
        color: $primary;
        text-style: bold underline;
    }
    LibraryTabs .lib-tab.unavailable {
        text-style: dim;
    }
    """

    def __init__(self, active: str, *, id: str | None = "library-tabs") -> None:
        super().__init__(id=id)
        self._active = active

    def compose(self) -> ComposeResult:
        for key, label in TABS:
            classes = "lib-tab unavailable" if key == "subs" else "lib-tab"
            if key == self._active:
                classes += " active"
            yield Static(label, id=f"lib-tab-{key}", classes=classes, markup=False)

    def set_active(self, key: str) -> None:
        self._active = key
        for tab_key, _label in TABS:
            self.query_one(f"#lib-tab-{tab_key}").set_class(tab_key == key, "active")

    def on_click(self, event: Click) -> None:
        widget = event.widget
        if widget is None or not widget.has_class("lib-tab"):
            return
        event.stop()
        self.select((widget.id or "").removeprefix("lib-tab-"))

    def select(self, key: str) -> None:
        """Open the section *key*: in place on the Library page, else by navigating."""
        host = cast("YTMHostBase", self.app)
        if key == "subs":
            host.notify("Subscriptions aren't in the Library yet.", timeout=2)
            return
        if key == self._active:
            return
        if key in LIBRARY_PAGE_TABS:
            page = self._library_page()
            if page is not None:
                page.select_tab(key)
                return
            # From Liked Songs or Recent: back to the Library as it was left,
            # on the chosen tab.
            state: dict[str, Any] = dict(host._page_state_cache.get("library", {}))
            state["tab"] = key
            state["level"] = 1 if key != "artists" else state.get("level", 1)
            # call_later: the swap removes this page, which must not wait
            # inside its own handler for that to finish.
            host.call_later(host.navigate_to, "library", **state)
            return
        if key in TAB_PAGES:
            host.call_later(host.navigate_to, TAB_PAGES[key])

    def _library_page(self) -> Any:
        node = self.parent
        while node is not None:
            if hasattr(node, "select_tab"):
                return node
            node = node.parent
        return None
