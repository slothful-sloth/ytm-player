"""Tests for the app-level Add-to-Queue / Play-Next keyboard handlers.

These live in TrackActionsMixin and back the ``Z``/``C-z`` and ``X``/``C-x``
keys on every page (one shared path, no per-page copies).
"""

from __future__ import annotations

from unittest.mock import MagicMock

from ytm_player.app._track_actions import TrackActionsMixin


class TestResolveActionTrack:
    def test_prefers_focused_track(self):
        host = MagicMock()
        focused = {"video_id": "f1", "title": "Focused"}
        host._get_focused_track = MagicMock(return_value=focused)
        assert TrackActionsMixin._resolve_action_track(host) is focused

    def test_falls_back_to_playing_track(self):
        host = MagicMock()
        host._get_focused_track = MagicMock(return_value=None)
        playing = {"video_id": "p1", "title": "Playing"}
        host.player = MagicMock()
        host.player.current_track = playing
        assert TrackActionsMixin._resolve_action_track(host) is playing

    def test_none_when_nothing_focused_or_playing(self):
        host = MagicMock()
        host._get_focused_track = MagicMock(return_value=None)
        host.player = None
        assert TrackActionsMixin._resolve_action_track(host) is None


class TestEnqueueHelpers:
    def test_enqueue_track_adds_refreshes_notifies(self):
        host = MagicMock()
        track = {"video_id": "v1", "title": "Song"}
        TrackActionsMixin._enqueue_track(host, track)
        host.queue.add.assert_called_once_with(track)
        host._refresh_queue_page.assert_called_once()
        assert "Song" in host.notify.call_args[0][0]

    def test_play_track_next_inserts_refreshes_notifies(self):
        host = MagicMock()
        track = {"video_id": "v1", "title": "Song"}
        TrackActionsMixin._play_track_next(host, track)
        host.queue.add_next.assert_called_once_with(track)
        host._refresh_queue_page.assert_called_once()
        msg = host.notify.call_args[0][0]
        assert "Song" in msg and "next" in msg.lower()

    def test_missing_title_falls_back(self):
        host = MagicMock()
        TrackActionsMixin._enqueue_track(host, {"video_id": "v1"})
        assert "track" in host.notify.call_args[0][0]


def _host() -> MagicMock:
    """A host whose current page has no focused album or artist row."""
    host = MagicMock()
    host._enqueue_focused_entity = MagicMock(return_value=False)
    return host


class TestAddFocusedToQueue:
    def test_enqueues_resolved_track(self):
        host = _host()
        track = {"video_id": "v1", "title": "Song"}
        host._resolve_action_track = MagicMock(return_value=track)
        TrackActionsMixin._add_focused_to_queue(host)
        host._enqueue_track.assert_called_once_with(track)

    def test_warns_and_noops_without_track(self):
        host = _host()
        host._resolve_action_track = MagicMock(return_value=None)
        TrackActionsMixin._add_focused_to_queue(host)
        host._enqueue_track.assert_not_called()
        host.notify.assert_called_once()
        assert host.notify.call_args.kwargs.get("severity") == "warning"


class TestPlayFocusedNext:
    def test_plays_resolved_track_next(self):
        host = _host()
        track = {"video_id": "v1", "title": "Song"}
        host._resolve_action_track = MagicMock(return_value=track)
        TrackActionsMixin._play_focused_next(host)
        host._play_track_next.assert_called_once_with(track)

    def test_warns_and_noops_without_track(self):
        host = _host()
        host._resolve_action_track = MagicMock(return_value=None)
        TrackActionsMixin._play_focused_next(host)
        host._play_track_next.assert_not_called()
        host.notify.assert_called_once()
        assert host.notify.call_args.kwargs.get("severity") == "warning"


class TestFocusedEntity:
    """Z / X on a focused album row (Search page panels) queue the album."""

    def test_page_without_focused_entity_returns_none(self):
        host = MagicMock()
        host._get_current_page = MagicMock(return_value=object())
        assert TrackActionsMixin._focused_entity(host) is None

    def test_asks_the_page(self):
        host = MagicMock()
        album = {"browseId": "MPREa", "title": "Album"}
        page = MagicMock()
        page.focused_entity = MagicMock(return_value=(album, "album"))
        host._get_current_page = MagicMock(return_value=page)
        assert TrackActionsMixin._focused_entity(host) == (album, "album")

    def test_nothing_focused_falls_through(self):
        host = MagicMock()
        host._focused_entity = MagicMock(return_value=None)
        assert TrackActionsMixin._enqueue_focused_entity(host, "add_to_queue") is False
        host.run_worker.assert_not_called()

    def test_album_dispatches_like_the_right_click_menu(self):
        host = MagicMock()
        album = {"browseId": "MPREa", "title": "Album"}
        host._focused_entity = MagicMock(return_value=(album, "album"))
        assert TrackActionsMixin._enqueue_focused_entity(host, "play_next") is True
        host._dispatch_entity_action.assert_called_once_with("play_next", album, "album")
        host.run_worker.assert_called_once()

    def test_no_highlighted_row_warns_instead_of_queueing_the_playing_track(self):
        host = MagicMock()
        host._focused_entity = MagicMock(return_value=({}, "album"))
        assert TrackActionsMixin._enqueue_focused_entity(host, "add_to_queue") is True
        host._dispatch_entity_action.assert_not_called()
        assert host.notify.call_args.kwargs.get("severity") == "warning"

    def test_artist_warns_instead_of_queueing_the_playing_track(self):
        host = MagicMock()
        host._focused_entity = MagicMock(return_value=({"browseId": "UC1"}, "artist"))
        assert TrackActionsMixin._enqueue_focused_entity(host, "add_to_queue") is True
        host._dispatch_entity_action.assert_not_called()
        assert host.notify.call_args.kwargs.get("severity") == "warning"

    def test_add_key_stops_at_a_focused_album(self):
        host = MagicMock()
        host._enqueue_focused_entity = MagicMock(return_value=True)
        TrackActionsMixin._add_focused_to_queue(host)
        host._enqueue_focused_entity.assert_called_once_with("add_to_queue")
        host._resolve_action_track.assert_not_called()
        host._enqueue_track.assert_not_called()

    def test_play_next_key_stops_at_a_focused_album(self):
        host = MagicMock()
        host._enqueue_focused_entity = MagicMock(return_value=True)
        TrackActionsMixin._play_focused_next(host)
        host._enqueue_focused_entity.assert_called_once_with("play_next")
        host._play_track_next.assert_not_called()
