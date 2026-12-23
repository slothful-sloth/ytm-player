"""The user's saved artists, albums and playlists, cached for the Library page.

Fetching a whole library takes one request per page of results, which is
slow for a large collection. The Library page shows the cached copy at once
and refreshes it in the background, at most once per app session.

Artists' releases and top songs are cached in memory only, for the most
recently opened artists, so going Back or reselecting an artist needs no
request.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

KINDS = ("artists", "albums", "playlists")
_SCHEMA_VERSION = 1
_MAX_ARTISTS = 50

Fetch = Callable[[], Awaitable[list[dict[str, Any]] | None]]


@dataclass
class ArtistDetail:
    """What the Library shows for one artist.

    *songs* starts as the short preview that comes with the artist.
    *songs_id* is the playlist holding the full list, and becomes None once
    *songs* is that list (or when there is none to fetch).
    """

    name: str
    releases: list[dict[str, Any]] = field(default_factory=list)
    songs: list[dict[str, Any]] = field(default_factory=list)
    songs_id: str | None = None


def artist_id(raw: Any) -> str:
    """An artist channel id, without the ``MPLA`` prefix library pages may add."""
    text = str(raw or "")
    return text[4:] if text.startswith("MPLA") else text


def _slim_artist(item: dict[str, Any]) -> dict[str, Any] | None:
    browse_id = artist_id(item.get("browseId"))
    name = item.get("artist") or item.get("name")
    if not browse_id or not name:
        return None
    return {"browseId": browse_id, "artist": str(name), "category": "library_artist"}


def _slim_album(item: dict[str, Any]) -> dict[str, Any] | None:
    browse_id = item.get("browseId")
    title = item.get("title")
    if not browse_id or not title:
        return None
    artists = [
        {"name": a.get("name", ""), "id": a.get("id")}
        for a in item.get("artists") or []
        if isinstance(a, dict)
    ]
    return {
        "browseId": browse_id,
        "playlistId": item.get("playlistId"),
        "title": str(title),
        "type": item.get("type") or "",
        "artists": artists,
        "year": item.get("year") or "",
        "category": "library_album",
    }


def _slim_playlist(item: dict[str, Any]) -> dict[str, Any] | None:
    playlist_id = item.get("playlistId") or item.get("browseId")
    title = item.get("title")
    # Liked Music ("LM") has a tab of its own.
    if not playlist_id or not title or playlist_id in ("LM", "VLLM"):
        return None
    count = item.get("count")
    return {
        "playlistId": str(playlist_id),
        "title": str(title),
        "count": count if isinstance(count, int) else _int_or_none(count),
        "category": "library_playlist",
    }


def _int_or_none(value: Any) -> int | None:
    text = str(value or "").replace(",", "").split(" ")[0]
    return int(text) if text.isdigit() else None


_SLIMMERS = {"artists": _slim_artist, "albums": _slim_album, "playlists": _slim_playlist}


def slim(kind: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only the fields the Library page shows, dropping unusable rows."""
    slimmer = _SLIMMERS[kind]
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            row = slimmer(item)
            if row is not None:
                out.append(row)
    return out


class LibraryCache:
    """Saved artists and albums, backed by a JSON file, plus opened artists."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lists: dict[str, list[dict[str, Any]]] = {}
        self._loaded_file = False
        self._fresh: set[str] = set()
        self._inflight: dict[str, asyncio.Task[list[dict[str, Any]] | None]] = {}
        self._artists: OrderedDict[str, ArtistDetail] = OrderedDict()

    # -- saved artists and albums -------------------------------------

    def cached(self, kind: str) -> list[dict[str, Any]] | None:
        """The last known list for *kind*, or None when there is none yet."""
        self._load_file()
        items = self._lists.get(kind)
        return list(items) if items is not None else None

    def is_fresh(self, kind: str) -> bool:
        """Whether *kind* was fetched during this app session."""
        return kind in self._fresh

    async def refresh(self, kind: str, fetch: Fetch) -> list[dict[str, Any]] | None:
        """Fetch *kind* again, store it and return it; None when the fetch fails.

        One fetch per kind runs at a time: a second caller waits for the one
        in flight. The fetch runs as its own task, so a caller that is
        cancelled (a page that closes) does not stop it, and the next visit
        finds the result in the cache.
        """
        task = self._inflight.get(kind)
        if task is None or task.done():
            task = asyncio.ensure_future(self._fetch_and_store(kind, fetch))
            self._inflight[kind] = task
        return await asyncio.shield(task)

    async def _fetch_and_store(self, kind: str, fetch: Fetch) -> list[dict[str, Any]] | None:
        result = await fetch()
        if result is None:
            return None
        items = slim(kind, result)
        self._load_file()
        self._lists[kind] = items
        self._fresh.add(kind)
        await asyncio.to_thread(self._save, {k: list(v) for k, v in self._lists.items()})
        return list(items)

    async def apply(
        self, kind: str, change: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
    ) -> list[dict[str, Any]] | None:
        """Change the cached *kind* list in place (a playlist created, renamed,
        removed or recounted) and save it, without fetching it again.

        Returns the new list, or None when there is no cached list to change.
        """
        self._load_file()
        current = self._lists.get(kind)
        if current is None:
            return None
        self._lists[kind] = slim(kind, change([dict(i) for i in current]))
        await asyncio.to_thread(self._save, {k: list(v) for k, v in self._lists.items()})
        return list(self._lists[kind])

    def _load_file(self) -> None:
        if self._loaded_file:
            return
        self._loaded_file = True
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema_version") != _SCHEMA_VERSION:
                return
            for kind in KINDS:
                items = data.get(kind)
                if isinstance(items, list):
                    self._lists[kind] = slim(kind, items)
        except Exception:
            # A damaged cache only costs a fetch: start empty and refetch.
            logger.exception("Failed to read the library cache at %s", self._path)

    def _save(self, lists: dict[str, list[dict[str, Any]]]) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(
                json.dumps({"schema_version": _SCHEMA_VERSION, **lists}), encoding="utf-8"
            )
            tmp.replace(self._path)
        except Exception:
            # The lists stay in memory for this session; only the disk copy is lost.
            logger.exception("Failed to save the library cache to %s", self._path)

    # -- opened artists ------------------------------------------------

    def artist(self, browse_id: str) -> ArtistDetail | None:
        """The cached detail itself, not a copy: the page completes its songs."""
        detail = self._artists.get(artist_id(browse_id))
        if detail is not None:
            self._artists.move_to_end(artist_id(browse_id))
        return detail

    def store_artist(self, browse_id: str, detail: ArtistDetail) -> None:
        key = artist_id(browse_id)
        self._artists[key] = detail
        self._artists.move_to_end(key)
        while len(self._artists) > _MAX_ARTISTS:
            self._artists.popitem(last=False)
