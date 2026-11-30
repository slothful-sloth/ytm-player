"""The Queue page's Clear queue button: asks first, then empties the queue."""

from __future__ import annotations

from typing import Any

from textual.app import App, ComposeResult
from textual.widgets import Static

from ytm_player.services.queue import QueueManager
from ytm_player.ui.pages.queue import QueuePage
from ytm_player.ui.popups.confirm_popup import ConfirmPopup


class _FakePlayer:
    current_track: dict | None = None

    def on(self, *_args: Any) -> None: ...

    def off(self, *_args: Any) -> None: ...


class _Host(App):
    def __init__(self, queue: QueueManager) -> None:
        super().__init__()
        self.queue = queue
        self.player = _FakePlayer()
        self.notes: list[str] = []

    def get_css_variables(self) -> dict[str, str]:
        variables = super().get_css_variables()
        variables["selected-item"] = "#3a3a3a"
        return variables

    def compose(self) -> ComposeResult:
        yield QueuePage()

    def notify(self, message: str, *args: Any, **kwargs: Any) -> None:  # type: ignore[override]
        self.notes.append(message)


def _track(video_id: str) -> dict:
    return {"video_id": video_id, "title": f"Song {video_id}", "artist": "A", "duration": 120}


def _queue(count: int) -> QueueManager:
    queue = QueueManager()
    queue.add_multiple([_track(f"t{i}") for i in range(count)])
    if count:
        queue.jump_to(0)
    return queue


async def test_clear_asks_then_empties_the_queue():
    app = _Host(_queue(3))
    async with app.run_test(size=(100, 20)) as pilot:
        await pilot.pause()
        assert "Clear queue" in str(app.query_one("#queue-clear-btn", Static).render())

        await pilot.click("#queue-clear-btn")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmPopup)
        assert app.queue.length == 3

        await pilot.press("y")
        await pilot.pause()
        assert app.queue.length == 0
        assert app.query_one("#queue-empty").display
        assert app.notes == ["Queue cleared"]


async def test_declining_keeps_the_queue():
    app = _Host(_queue(2))
    async with app.run_test(size=(100, 20)) as pilot:
        await pilot.pause()
        await pilot.click("#queue-clear-btn")
        await pilot.pause()
        await pilot.press("n")
        await pilot.pause()
        assert app.queue.length == 2


async def test_an_empty_queue_says_so_without_asking():
    app = _Host(_queue(0))
    async with app.run_test(size=(100, 20)) as pilot:
        await pilot.pause()
        await pilot.click("#queue-clear-btn")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmPopup)
        assert app.notes == ["The queue is already empty."]
