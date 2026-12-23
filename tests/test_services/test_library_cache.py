"""LibraryCache: saved artists and albums on disk, discographies in memory."""

from __future__ import annotations

import asyncio
import json

from ytm_player.services.library_cache import ArtistDetail, LibraryCache, artist_id

ARTISTS = [
    {"browseId": "MPLAUCone", "artist": "One", "subscribers": "12", "thumbnails": [{"url": "x"}]},
    {"browseId": "UCtwo", "artist": "Two"},
    {"browseId": None, "artist": "No id"},
]


def _fetcher(result, calls: list[int] | None = None):
    async def fetch():
        if calls is not None:
            calls.append(1)
        return result

    return fetch


async def test_refresh_stores_slim_rows_and_writes_the_file(tmp_path):
    path = tmp_path / "library_cache.json"
    cache = LibraryCache(path)
    assert cache.cached("artists") is None

    items = await cache.refresh("artists", _fetcher(ARTISTS))

    assert items == [
        {"browseId": "UCone", "artist": "One", "category": "library_artist"},
        {"browseId": "UCtwo", "artist": "Two", "category": "library_artist"},
    ]
    assert cache.is_fresh("artists")
    assert json.loads(path.read_text(encoding="utf-8"))["artists"] == items
    assert not path.with_suffix(".json.tmp").exists()


async def test_a_new_session_reads_the_file_but_is_not_fresh(tmp_path):
    path = tmp_path / "library_cache.json"
    await LibraryCache(path).refresh("artists", _fetcher(ARTISTS))

    later = LibraryCache(path)
    cached = later.cached("artists")
    assert cached is not None and [a["artist"] for a in cached] == ["One", "Two"]
    assert not later.is_fresh("artists")


async def test_a_failed_fetch_keeps_the_cached_copy(tmp_path):
    path = tmp_path / "library_cache.json"
    await LibraryCache(path).refresh("artists", _fetcher(ARTISTS))

    later = LibraryCache(path)
    assert await later.refresh("artists", _fetcher(None)) is None
    cached = later.cached("artists")
    assert cached is not None and len(cached) == 2
    assert not later.is_fresh("artists")


async def test_a_damaged_file_means_no_cache(tmp_path):
    path = tmp_path / "library_cache.json"
    path.write_text("{not json", encoding="utf-8")
    assert LibraryCache(path).cached("albums") is None

    path.write_text(json.dumps({"schema_version": 999, "albums": []}), encoding="utf-8")
    assert LibraryCache(path).cached("albums") is None


async def test_concurrent_refreshes_share_one_fetch(tmp_path):
    cache = LibraryCache(tmp_path / "library_cache.json")
    calls: list[int] = []
    gate = asyncio.Event()

    async def slow_fetch():
        calls.append(1)
        await gate.wait()
        return ARTISTS

    first = asyncio.create_task(cache.refresh("artists", slow_fetch))
    second = asyncio.create_task(cache.refresh("artists", slow_fetch))
    await asyncio.sleep(0)
    gate.set()
    assert await first == await second
    assert calls == [1]


async def test_a_cancelled_caller_does_not_stop_the_fetch(tmp_path):
    """A page that closes mid-fetch must not throw the result away."""
    cache = LibraryCache(tmp_path / "library_cache.json")
    gate = asyncio.Event()

    async def slow_fetch():
        await gate.wait()
        return ARTISTS

    caller = asyncio.create_task(cache.refresh("artists", slow_fetch))
    await asyncio.sleep(0)
    caller.cancel()
    gate.set()
    for _ in range(10):
        await asyncio.sleep(0.01)
    assert cache.is_fresh("artists")


async def test_albums_keep_the_fields_the_page_shows(tmp_path):
    cache = LibraryCache(tmp_path / "library_cache.json")
    album = {
        "browseId": "MPREb_1",
        "playlistId": "OLAK1",
        "title": "Kind of Blue",
        "type": "Album",
        "artists": [{"name": "Miles Davis", "id": "UCmiles"}],
        "year": "1959",
        "thumbnails": [{"url": "x"}],
    }
    items = await cache.refresh("albums", _fetcher([album, {"title": "No id"}]))
    assert items == [
        {
            "browseId": "MPREb_1",
            "playlistId": "OLAK1",
            "title": "Kind of Blue",
            "type": "Album",
            "artists": [{"name": "Miles Davis", "id": "UCmiles"}],
            "year": "1959",
            "category": "library_album",
        }
    ]


def test_artist_details_are_kept_for_the_latest_artists(tmp_path):
    cache = LibraryCache(tmp_path / "library_cache.json")
    for n in range(60):
        cache.store_artist(f"UC{n}", ArtistDetail(name=str(n)))
    assert cache.artist("UC0") is None
    detail = cache.artist("MPLAUC59")
    assert detail is not None and detail.name == "59"


def test_artist_id_strips_the_library_prefix():
    assert artist_id("MPLAUCabc") == "UCabc"
    assert artist_id("UCabc") == "UCabc"
    assert artist_id(None) == ""
