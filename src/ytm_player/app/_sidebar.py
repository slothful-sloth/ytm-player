"""Lyrics sidebar, album art toggle and pane focus mixin for YTMPlayerApp."""

from __future__ import annotations

import logging

from ytm_player.app._base import YTMHostBase
from ytm_player.ui.header_bar import HeaderBar
from ytm_player.ui.sidebars.lyrics_sidebar import LyricsSidebar

logger = logging.getLogger(__name__)

# Pane identifiers for keyboard focus traversal (Ctrl+w h / l / w).
# Layout left-to-right: [content | lyrics].
PANE_CONTENT = "content"
PANE_LYRICS = "lyrics"


class SidebarMixin(YTMHostBase):
    """The lyrics sidebar, the album art toggle and Ctrl+w pane focus."""

    # ── Sidebar toggling ────────────────────────────────────────────

    def _toggle_lyrics_sidebar(self) -> None:
        """Toggle the lyrics sidebar globally."""
        self._lyrics_sidebar_open = not self._lyrics_sidebar_open
        self._apply_lyrics_sidebar(self._lyrics_sidebar_open)

    def _apply_lyrics_sidebar(self, visible: bool) -> None:
        """Set lyrics sidebar visibility and update header bar state."""
        # Capture focus-in-pane before hiding it: the hide itself can clear focus.
        focus_was_in_pane = not visible and self._current_pane() == PANE_LYRICS
        try:
            ls = self.query_one("#lyrics-sidebar", LyricsSidebar)
            if visible:
                ls.remove_class("hidden")
                ls.activate()
            else:
                ls.add_class("hidden")
        except Exception:
            logger.debug("Failed to apply lyrics sidebar visibility", exc_info=True)
        # Toggle the screen-level "lyrics-open" class so app CSS rules
        # (e.g. ToastRack offset) can react to lyrics being visible.
        try:
            screen = self.screen
            if visible:
                screen.add_class("lyrics-open")
            else:
                screen.remove_class("lyrics-open")
        except Exception:
            logger.debug("Failed to toggle lyrics-open class on screen", exc_info=True)
        try:
            header = self.query_one("#app-header", HeaderBar)
            header.set_lyrics_state(visible)
        except Exception:
            pass
        # If the lyrics pane was hidden while focused, fall back to content.
        if focus_was_in_pane:
            self._active_pane = PANE_CONTENT
            self._focus_content_widget()

    def _toggle_album_art(self) -> None:
        """Toggle album art visibility in the playback bar."""
        try:
            from ytm_player.ui.widgets.album_art import AlbumArt

            art = self.query_one("#pb-art", AlbumArt)
            art.display = not art.display
        except Exception:
            logger.debug("Failed to toggle album art visibility", exc_info=True)

    # ── Pane focus traversal (Ctrl+w h / l / w) ──────────────────────
    #
    # The app intercepts every keystroke in ``on_key`` and prevents the
    # default binding resolution, so Textual's native Tab focus chain never
    # reaches the lyrics sidebar. These helpers give the keyboard an
    # explicit, vim-window-style way to move focus between the main content
    # and the lyrics sidebar, and set ``_active_pane`` so movement keys
    # route to the focused pane (see
    # ``KeyHandlingMixin._route_navigation_action``).

    def _visible_panes(self) -> list[str]:
        """Visible panes in left-to-right order. Content is always present."""
        panes: list[str] = [PANE_CONTENT]
        if self._lyrics_sidebar_open:
            panes.append(PANE_LYRICS)
        return panes

    def _focus_content_widget(self) -> None:
        """Move Textual focus to the first focusable widget in the content
        pane, releasing the lyrics sidebar if it holds it."""
        from textual.containers import Container

        try:
            container = self.query_one("#main-content", Container)
        except Exception:
            return
        target = None
        try:
            for widget in container.query("*"):
                if getattr(widget, "can_focus", False) and getattr(widget, "display", True):
                    target = widget
                    break
        except Exception:
            target = None
        try:
            if target is not None:
                target.focus()
            else:
                # No focusable content widget — at least blur the sidebar.
                self.screen.set_focus(None)
        except Exception:
            logger.debug("Failed to focus content pane", exc_info=True)

    def _current_pane(self) -> str:
        """Return the pane the actually-focused widget lives in.

        Focus is the single source of truth, so this stays correct however
        focus moved — ``Tab``/``Shift+Tab`` (Textual's native chain), the
        ``Ctrl+w`` helpers, or a mouse click. Walks the focused widget's
        parent chain looking for a known pane container (``#lyrics-sidebar``
        / ``#main-content``). Falls back to the cached
        ``_active_pane`` hint (which itself defaults to content) when nothing
        is focused or focus can't be resolved.
        """
        try:
            focused = self.focused
        except Exception:
            return getattr(self, "_active_pane", PANE_CONTENT)
        if focused is None:
            return getattr(self, "_active_pane", PANE_CONTENT)
        node = focused
        while node is not None:
            node_id = getattr(node, "id", None)
            if node_id == "lyrics-sidebar":
                return PANE_LYRICS
            if node_id == "main-content":
                return PANE_CONTENT
            node = getattr(node, "parent", None)
        return PANE_CONTENT

    def _focus_pane(self, pane: str) -> None:
        """Move keyboard focus to *pane*, updating ``_active_pane`` and the
        focused widget so the move is visibly indicated."""
        if pane == PANE_LYRICS:
            # Lyrics are only focusable when the pane is visible.
            if not self._lyrics_sidebar_open:
                return
            self._active_pane = PANE_LYRICS
            try:
                self.query_one("#ls-scroll").focus()
            except Exception:
                logger.debug("Failed to focus lyrics pane", exc_info=True)
        else:
            self._active_pane = PANE_CONTENT
            self._focus_content_widget()

    def _focus_pane_left(self) -> None:
        """Ctrl+w h — move focus left: lyrics → content."""
        if self._current_pane() == PANE_LYRICS:
            self._focus_pane(PANE_CONTENT)

    def _focus_pane_right(self) -> None:
        """Ctrl+w l — move focus right: content → lyrics, when lyrics are shown."""
        if self._current_pane() == PANE_CONTENT and self._lyrics_sidebar_open:
            self._focus_pane(PANE_LYRICS)

    def _cycle_pane(self) -> None:
        """Ctrl+w w — cycle focus through the visible panes, wrapping."""
        panes = self._visible_panes()
        current = self._current_pane()
        current = current if current in panes else PANE_CONTENT
        idx = panes.index(current)
        self._focus_pane(panes[(idx + 1) % len(panes)])

    # ── Header bar message handlers ──────────────────────────────────

    def on_header_bar_toggle_lyrics_sidebar(self, message: HeaderBar.ToggleLyricsSidebar) -> None:
        self._toggle_lyrics_sidebar()

    async def on_header_bar_back_requested(self, message: HeaderBar.BackRequested) -> None:
        """Header back-button click → pop the nav stack."""
        await self.navigate_to("back")

    async def on_header_bar_forward_requested(self, message: HeaderBar.ForwardRequested) -> None:
        """Header forward-button click → pop the forward stack."""
        await self.navigate_to("forward")
