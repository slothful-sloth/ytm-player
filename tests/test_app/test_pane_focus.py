"""Tests for keyboard pane-focus traversal (Ctrl+w h / l / w).

Originally issue #107 (the keyboard could not focus the Playlists sidebar);
that sidebar is gone, and the panes are now the main content and the lyrics
sidebar. Three layers are exercised:

1. KeyMap — the ``C-w`` prefixed sequences resolve to the focus actions.
2. SidebarMixin — the pane-focus state machine (which pane becomes active,
   cycle order).
3. KeyHandlingMixin — scrolling actions are routed to the lyrics pane when
   it has focus instead of always the current page.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from ytm_player.app._keys import KeyHandlingMixin
from ytm_player.app._sidebar import PANE_CONTENT, PANE_LYRICS, SidebarMixin
from ytm_player.config.keymap import Action, KeyMap, MatchResult

# ── Layer 1: KeyMap default bindings ────────────────────────────────


class TestPaneFocusBindings:
    def _km(self) -> KeyMap:
        km = KeyMap()
        km._load_defaults()
        return km

    def test_ctrl_w_h_focuses_pane_left(self):
        result, action = self._km().match(("C-w", "h"))
        assert result == MatchResult.EXACT
        assert action == Action.FOCUS_PANE_LEFT

    def test_ctrl_w_l_focuses_pane_right(self):
        result, action = self._km().match(("C-w", "l"))
        assert result == MatchResult.EXACT
        assert action == Action.FOCUS_PANE_RIGHT

    def test_ctrl_w_w_cycles_panes(self):
        result, action = self._km().match(("C-w", "w"))
        assert result == MatchResult.EXACT
        assert action == Action.FOCUS_PANE_CYCLE

    def test_ctrl_w_alone_is_pending(self):
        """Ctrl+w must wait for the direction key, not resolve immediately."""
        result, action = self._km().match(("C-w",))
        assert result == MatchResult.PENDING
        assert action is None

    def test_bare_l_still_opens_the_library(self):
        """The Ctrl+w prefix must not shadow the standalone Library key."""
        result, action = self._km().match(("l",))
        assert result == MatchResult.EXACT
        assert action == Action.LIBRARY


# ── Layer 2: SidebarMixin pane-focus state machine ──────────────────


def _make_sidebar_host(
    *, active_pane: str = PANE_CONTENT, lyrics_open: bool = False
) -> tuple[SidebarMixin, SimpleNamespace]:
    """Build a SidebarMixin with the state the pane helpers read, and the
    widget-touching collaborators stubbed out. Returns ``(host, mocks)``
    where ``mocks`` exposes the stubbed collaborators for assertions."""
    host = SidebarMixin()
    host._current_page = "library"
    host._lyrics_sidebar_open = lyrics_open
    host._active_pane = active_pane
    # Pane is decided by focus, which these tests stand in for with
    # _active_pane (nothing is focused, so _current_pane falls back to it).
    host.focused = None  # type: ignore[attr-defined]
    scroll = MagicMock()
    query_one = MagicMock(return_value=scroll)
    focus_content = MagicMock()
    host.query_one = query_one
    host._focus_content_widget = focus_content
    return host, SimpleNamespace(scroll=scroll, query_one=query_one, focus_content=focus_content)


class TestVisiblePanes:
    def test_content_and_lyrics(self):
        host, _ = _make_sidebar_host(lyrics_open=True)
        assert host._visible_panes() == [PANE_CONTENT, PANE_LYRICS]

    def test_content_only(self):
        host, _ = _make_sidebar_host(lyrics_open=False)
        assert host._visible_panes() == [PANE_CONTENT]


class TestFocusPaneLeft:
    def test_from_lyrics_steps_to_content(self):
        host, mocks = _make_sidebar_host(active_pane=PANE_LYRICS, lyrics_open=True)
        host._focus_pane_left()
        assert host._active_pane == PANE_CONTENT
        mocks.focus_content.assert_called_once()

    def test_from_content_stays(self):
        host, mocks = _make_sidebar_host(active_pane=PANE_CONTENT, lyrics_open=True)
        host._focus_pane_left()
        assert host._active_pane == PANE_CONTENT
        mocks.focus_content.assert_not_called()


class TestFocusPaneRight:
    def test_from_content_enters_lyrics_when_open(self):
        host, mocks = _make_sidebar_host(active_pane=PANE_CONTENT, lyrics_open=True)
        host._focus_pane_right()
        assert host._active_pane == PANE_LYRICS
        mocks.scroll.focus.assert_called_once()

    def test_from_content_stays_when_lyrics_closed(self):
        host, _ = _make_sidebar_host(active_pane=PANE_CONTENT, lyrics_open=False)
        host._focus_pane_right()
        assert host._active_pane == PANE_CONTENT

    def test_from_lyrics_stays(self):
        host, _ = _make_sidebar_host(active_pane=PANE_LYRICS, lyrics_open=True)
        host._focus_pane_right()
        assert host._active_pane == PANE_LYRICS


class TestCyclePane:
    def test_cycle_content_to_lyrics_and_back(self):
        host, _ = _make_sidebar_host(active_pane=PANE_CONTENT, lyrics_open=True)
        host._cycle_pane()
        assert host._active_pane == PANE_LYRICS
        host._cycle_pane()
        assert host._active_pane == PANE_CONTENT

    def test_cycle_with_only_content_is_noop(self):
        host, _ = _make_sidebar_host(active_pane=PANE_CONTENT, lyrics_open=False)
        host._cycle_pane()
        assert host._active_pane == PANE_CONTENT


class TestLyricsFocusGuard:
    def test_focus_lyrics_when_closed_is_noop(self):
        host, _ = _make_sidebar_host(active_pane=PANE_CONTENT, lyrics_open=False)
        host._focus_pane(PANE_LYRICS)
        # Lyrics pane is hidden — focus must not move there.
        assert host._active_pane == PANE_CONTENT


# ── Layer 3: KeyHandlingMixin action routing ────────────────────────


def _make_key_host(active_pane: str) -> tuple[KeyHandlingMixin, SimpleNamespace]:
    host = KeyHandlingMixin()
    host._active_pane = active_pane
    # Routing derives the pane from the focused widget via _current_pane()
    # (defined on SidebarMixin). A bare KeyHandlingMixin doesn't have it, so
    # stub it to the pane under test.
    host._current_pane = MagicMock(return_value=active_pane)
    lyrics = MagicMock()
    lyrics.handle_action = AsyncMock()
    page = MagicMock()
    page.handle_action = AsyncMock()

    def _query_one(selector, *args, **kwargs):
        if "#lyrics-sidebar" in selector:
            return lyrics
        raise Exception(f"unexpected query: {selector}")

    host.query_one = MagicMock(side_effect=_query_one)
    host._get_current_page = MagicMock(return_value=page)
    return host, SimpleNamespace(lyrics=lyrics, page=page)


class TestRouteNavigationAction:
    async def test_lyrics_pane_receives_scroll(self):
        host, mocks = _make_key_host("lyrics")
        await host._route_navigation_action(Action.MOVE_DOWN, 2)
        mocks.lyrics.handle_action.assert_awaited_once_with(Action.MOVE_DOWN, 2)
        mocks.page.handle_action.assert_not_called()

    async def test_lyrics_pane_select_falls_through(self):
        """The lyrics pane has no select — SELECT reaches the page."""
        host, mocks = _make_key_host("lyrics")
        await host._route_navigation_action(Action.SELECT, 1)
        mocks.lyrics.handle_action.assert_not_called()
        mocks.page.handle_action.assert_called_once_with(Action.SELECT, 1)

    async def test_content_pane_routes_to_page(self):
        host, mocks = _make_key_host("content")
        await host._route_navigation_action(Action.MOVE_DOWN, 1)
        mocks.page.handle_action.assert_called_once_with(Action.MOVE_DOWN, 1)

    async def test_content_pane_routes_filter_to_page(self):
        host, mocks = _make_key_host("content")
        await host._route_navigation_action(Action.FILTER, 1)
        mocks.page.handle_action.assert_called_once_with(Action.FILTER, 1)

    async def test_reorder_routes_to_page_with_count(self):
        """Queue reorder (J/K) falls through to the page, carrying its count."""
        host, mocks = _make_key_host("content")
        await host._route_navigation_action(Action.REORDER_DOWN, 3)
        mocks.page.handle_action.assert_called_once_with(Action.REORDER_DOWN, 3)


# ── Unified section navigation: default bindings ────────────────────


class TestSectionNavBindings:
    """Tab/Shift+Tab section traversal + the new J/K queue-reorder chords."""

    def _km(self) -> KeyMap:
        km = KeyMap()
        km._load_defaults()
        return km

    def test_tab_focuses_next_section(self):
        result, action = self._km().match(("tab",))
        assert result == MatchResult.EXACT
        assert action == Action.FOCUS_NEXT

    def test_shift_tab_focuses_prev_section(self):
        result, action = self._km().match(("S-tab",))
        assert result == MatchResult.EXACT
        assert action == Action.FOCUS_PREV

    def test_capital_j_reorders_down(self):
        result, action = self._km().match(("J",))
        assert result == MatchResult.EXACT
        assert action == Action.REORDER_DOWN

    def test_capital_k_reorders_up(self):
        result, action = self._km().match(("K",))
        assert result == MatchResult.EXACT
        assert action == Action.REORDER_UP

    def test_lowercase_j_still_moves_down(self):
        """Reorder uses capital J/K — lowercase j must still move the cursor."""
        result, action = self._km().match(("j",))
        assert result == MatchResult.EXACT
        assert action == Action.MOVE_DOWN

    def test_lowercase_k_still_moves_up(self):
        result, action = self._km().match(("k",))
        assert result == MatchResult.EXACT
        assert action == Action.MOVE_UP


# ── _current_pane(): pane derived from the focused widget ───────────


def _node(node_id: str | None, parent: object | None = None) -> SimpleNamespace:
    """A minimal stand-in for a Textual widget in a parent chain."""
    return SimpleNamespace(id=node_id, parent=parent)


class TestCurrentPane:
    def _host(self, focused: object, active_pane: str = PANE_CONTENT) -> SidebarMixin:
        host = SidebarMixin()
        host._active_pane = active_pane
        host.focused = focused  # type: ignore[attr-defined]
        return host

    def test_focus_under_lyrics_sidebar(self):
        widget = _node("ls-scroll", _node("lyrics-sidebar"))
        assert self._host(widget)._current_pane() == PANE_LYRICS

    def test_focus_under_main_content(self):
        widget = _node("library-tracks", _node("main-content"))
        assert self._host(widget)._current_pane() == PANE_CONTENT

    def test_focus_is_the_pane_container_itself(self):
        """The focused widget may itself be the pane container."""
        assert self._host(_node("lyrics-sidebar"))._current_pane() == PANE_LYRICS

    def test_focused_but_unknown_chain_defaults_to_content(self):
        """A focused widget under no known pane → content, NOT the _active_pane
        fallback (which only applies when nothing is focused)."""
        widget = _node("stray", _node("also-stray"))
        host = self._host(widget, active_pane=PANE_LYRICS)
        assert host._current_pane() == PANE_CONTENT

    def test_no_focus_falls_back_to_active_pane(self):
        host = self._host(None, active_pane=PANE_LYRICS)
        assert host._current_pane() == PANE_LYRICS

    def test_missing_focused_attr_falls_back_to_active_pane(self):
        """Defensive: if ``self.focused`` can't be read, use the cached hint."""
        host = SidebarMixin()
        host._active_pane = PANE_LYRICS
        # No ``focused`` attribute set at all.
        assert host._current_pane() == PANE_LYRICS
