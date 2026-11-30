"""Top header bar with sidebar toggle buttons."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.events import Click
from textual.message import Message
from textual.reactive import reactive
from textual.widget import Widget
from textual.widgets import Static


class HeaderBar(Widget):
    """Top bar with Back/Forward buttons and the lyrics sidebar toggle."""

    class ToggleLyricsSidebar(Message):
        """Emitted when the lyrics sidebar toggle is clicked."""

    class BackRequested(Message):
        """Emitted when the back button is clicked."""

    class ForwardRequested(Message):
        """Emitted when the forward button is clicked."""

    DEFAULT_CSS = """
    HeaderBar {
        dock: top;
        height: 1;
        background: $playback-bar-bg;
    }
    HeaderBar #header-inner {
        height: 1;
        width: 1fr;
    }
    HeaderBar #header-spacer {
        width: 1fr;
        height: 1;
    }
    HeaderBar .hb-toggle {
        height: 1;
        width: auto;
        padding: 0 1;
        color: $text-muted;
    }
    HeaderBar .hb-toggle:hover {
        background: $accent 30%;
    }
    HeaderBar .hb-toggle.active {
        color: $primary;
        text-style: bold;
    }
    HeaderBar .hb-toggle.dimmed {
        text-style: dim;
    }
    HeaderBar #back-btn {
        display: none;
    }
    HeaderBar #back-btn.visible {
        display: block;
    }
    HeaderBar #forward-btn {
        display: none;
    }
    HeaderBar #forward-btn.visible {
        display: block;
    }
    """

    is_lyrics_on: reactive[bool] = reactive(False)
    is_lyrics_dimmed: reactive[bool] = reactive(False)

    def compose(self) -> ComposeResult:
        with Horizontal(id="header-inner"):
            yield Static("\u2190 Back", id="back-btn", classes="hb-toggle")
            yield Static("Forward \u2192", id="forward-btn", classes="hb-toggle")
            yield Static(id="header-spacer")
            yield Static("\u266b Lyrics", id="toggle-lyrics", classes="hb-toggle")

    def on_click(self, event: Click) -> None:
        """Route clicks on toggle buttons to the correct message."""
        target = event.widget
        if target is None:
            return
        if target.id == "toggle-lyrics":
            event.stop()
            self.post_message(self.ToggleLyricsSidebar())
        elif target.id == "back-btn":
            event.stop()
            self.post_message(self.BackRequested())
        elif target.id == "forward-btn":
            event.stop()
            self.post_message(self.ForwardRequested())

    # ── State updates ────────────────────────────────────────────────

    def set_lyrics_state(self, is_open: bool) -> None:
        self.is_lyrics_on = is_open
        self._apply_lyrics_classes()

    def set_lyrics_dimmed(self, dimmed: bool) -> None:
        self.is_lyrics_dimmed = dimmed
        self._apply_lyrics_classes()

    def _apply_lyrics_classes(self) -> None:
        try:
            btn = self.query_one("#toggle-lyrics", Static)
            btn.remove_class("active", "dimmed")
            if self.is_lyrics_dimmed:
                btn.add_class("dimmed")
            elif self.is_lyrics_on:
                btn.add_class("active")
        except Exception:
            pass

    def set_back_visible(self, visible: bool) -> None:
        """Show/hide the back button. Called when the nav stack changes."""
        try:
            btn = self.query_one("#back-btn", Static)
            if visible:
                btn.add_class("visible")
            else:
                btn.remove_class("visible")
        except Exception:
            pass

    def set_forward_visible(self, visible: bool) -> None:
        """Show/hide the forward button. Called when the forward stack changes."""
        try:
            btn = self.query_one("#forward-btn", Static)
            if visible:
                btn.add_class("visible")
            else:
                btn.remove_class("visible")
        except Exception:
            pass
