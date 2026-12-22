# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import random

import msgspec
import pytest
from sqlalchemy import sql
from starlette.testclient import TestClient

from acoustid.fingerprint import SILENCE_HASH
from acoustid.future.fpindex.feed import BUSY_RETRY_MS, IDLE_RETRY_MS
from acoustid.future.fpindex.stream import (
    StreamShard,
    parse_stream_shard,
    stream_values,
)
from acoustid.future.fpindex.wire import GENERATION, INDEX_NAME
from tests.future.fpindex.test_feed import (  # noqa: F401
    _decode_bootstrap,
    _positions,
    _record_retention_floor,
    changelog,
)


def _random_fingerprint(seed: int, size: int = 1200) -> list[int]:
    rng = random.Random(seed)
    # Signed, as PostgreSQL hands them over, with some repeats and silence.
    hashes = [rng.getrandbits(32) for _ in range(size)]
    hashes[10:20] = [hashes[5]] * 10
    hashes[30:40] = [SILENCE_HASH] * 10
    return [h - 2**32 if h & 0x80000000 else h for h in hashes]


def _main_query(engine, fingerprint: list[int]) -> list[int]:
    with engine.connect() as conn:
        return conn.execute(
            sql.text("SELECT acoustid_extract_query(:fp)"), {"fp": fingerprint}
        ).scalar_one()


# --- shard names --------------------------------------------------------------


@pytest.mark.parametrize(
    "name,shard",
    [
        ("stream-0of1", StreamShard(0, 1)),
        ("stream-1of4", StreamShard(1, 4)),
        ("stream-7of8", StreamShard(7, 8)),
        ("stream-0of268435456", StreamShard(0, 2**28)),
    ],
)
def test_shard_names_parse(name, shard):
    assert parse_stream_shard(name) == shard
    assert shard.name == name


@pytest.mark.parametrize(
    "name",
    [
        "stream-4of4",  # k out of range
        "stream-1of3",  # not a power of two
        "stream-0of0",
        "stream-01of4",  # one shard, one name
        "stream-1of04",
        "stream--1of4",
        "stream-1of4x",
        "Stream-1of4",
        "stream-0of536870912",  # more shard bits than a 28-bit value has
        "stream-" + "9" * 5000 + "of1",  # past int()'s digit limit
        "stream-0of1" + "0" * 5000,
        "acoustid",
        "_meta",
    ],
)
def test_bad_shard_names_are_rejected(name):
    assert parse_stream_shard(name) is None


# --- what a shard holds -------------------------------------------------------


def _all_values(fingerprint, main_query) -> set[int]:
    excluded = {(q & 0xFFFFFFFF) >> 4 for q in main_query}
    return {
        (h & 0xFFFFFFFF) >> 4 for h in fingerprint if h & 0xFFFFFFFF != SILENCE_HASH
    } - excluded


@pytest.mark.parametrize("n", [1, 2, 4, 8, 64])
def test_shards_cover_every_value_exactly_once(changelog, n):  # noqa: F811
    for seed in range(5):
        fp = _random_fingerprint(seed)
        main_query = _main_query(changelog, fp)
        seen: list[int] = []
        for k in range(n):
            shard = StreamShard(k, n)
            # Undo the shift the shard implies, to compare in one value space.
            seen.extend(
                v << shard.bits | k for v in stream_values(fp, main_query, shard)
            )
        assert sorted(seen) == sorted(_all_values(fp, main_query))


@pytest.mark.parametrize("n", [1, 4, 16])
def test_no_main_index_term_is_in_any_shard(changelog, n):  # noqa: F811
    fp = _random_fingerprint(1)
    main_query = _main_query(changelog, fp)
    assert len(main_query) == 120
    main_values = {(q & 0xFFFFFFFF) >> 4 for q in main_query}
    for k in range(n):
        shard = StreamShard(k, n)
        restored = {v << shard.bits | k for v in stream_values(fp, main_query, shard)}
        assert not restored & main_values


def _loader_shard(fingerprint: list[int], shard: int) -> list[int]:
    """load_shard.py's transform for NSHARDS=4 in plain Python: drop silence,
    h >> 4, deduplicate, keep v & 3 == shard, store v >> 2."""
    unsigned = [h & 0xFFFFFFFF for h in fingerprint]
    values = sorted({h >> 4 for h in unsigned if h != SILENCE_HASH})
    return [v >> 2 for v in values if v & 3 == shard]


def test_four_shards_match_the_loader_apart_from_the_main_terms(
    changelog,  # noqa: F811
):
    fp = _random_fingerprint(2)
    main_query = _main_query(changelog, fp)
    for k in range(4):
        ours = stream_values(fp, main_query, StreamShard(k, 4))
        main_here = {
            ((q & 0xFFFFFFFF) >> 4) >> 2
            for q in main_query
            if ((q & 0xFFFFFFFF) >> 4) & 3 == k
        }
        loader = _loader_shard(fp, k)
        assert ours == [v for v in loader if v not in main_here]
        # Without anything to exclude, exactly the loader's output.
        assert stream_values(fp, [], StreamShard(k, 4)) == loader


def test_silence_is_dropped_on_its_full_value():
    near_silence = (SILENCE_HASH & ~0xF) | ((SILENCE_HASH + 1) & 0xF)
    assert near_silence != SILENCE_HASH
    assert stream_values([SILENCE_HASH], [], StreamShard(0, 1)) == []
    assert stream_values([near_silence], [], StreamShard(0, 1)) == [near_silence >> 4]


# --- the endpoints ------------------------------------------------------------

SHARD = StreamShard(1, 4)
PREFIX = "/" + SHARD.name
FEED = f"{PREFIX}/_changelog/{SHARD.name}/{GENERATION}"
BOOTSTRAP = f"{PREFIX}/_bootstrap/{SHARD.name}/{GENERATION}"

INSERT_FINGERPRINT = """
    INSERT INTO fingerprint (fingerprint, length, track_id, submission_count)
    VALUES (:fingerprint, 100, 1, 1)
    RETURNING id
"""


def _add(engine, fingerprint: list[int]) -> int:
    with engine.connect() as conn:
        fingerprint_id = conn.execute(
            sql.text(INSERT_FINGERPRINT), {"fingerprint": fingerprint}
        ).scalar_one()
        conn.commit()
    return fingerprint_id


def _expected(engine, fingerprint: list[int], shard: StreamShard = SHARD):
    return stream_values(fingerprint, _main_query(engine, fingerprint), shard)


def test_meta_lists_the_shard_and_nothing_else(client: TestClient):
    decoded = msgspec.msgpack.decode(client.get(f"{PREFIX}/_meta").content)
    assert decoded == {
        "o": [{"p": GENERATION, "k": 0, "i": SHARD.name}],
        "r": IDLE_RETRY_MS,
    }
    assert (
        msgspec.msgpack.decode(
            client.get(f"{PREFIX}/_meta", params={"after": GENERATION}).content
        )["o"]
        == []
    )


def test_root_meta_does_not_list_shards(client: TestClient):
    """A replica creates every index /_meta lists: a shard there would be
    replicated by every main-index node."""
    decoded = msgspec.msgpack.decode(client.get("/_meta").content)
    assert [op["i"] for op in decoded["o"]] == [INDEX_NAME]


@pytest.mark.parametrize(
    "path",
    [
        "/stream-4of4/_meta",
        "/stream-1of3/_meta",
        "/nonsense/_meta",
        f"/stream-1of4/_changelog/stream-2of4/{GENERATION}",
        f"/stream-1of4/_changelog/{INDEX_NAME}/{GENERATION}",
        f"/stream-1of4/_changelog/stream-1of4/{GENERATION + 1}",
        f"/stream-1of4/_bootstrap/stream-2of4/{GENERATION}",
        f"/stream-1of3/_bootstrap/stream-1of3/{GENERATION}",
        f"/_changelog/stream-1of4/{GENERATION}",
        f"/_bootstrap/stream-1of4/{GENERATION}",
    ],
)
def test_inconsistent_or_bad_shard_urls_are_404(client: TestClient, path):
    assert client.get(path).status_code == 404


def test_writes_under_a_shard_are_refused(client: TestClient):
    assert client.post(FEED).status_code == 403
    assert client.put(f"{PREFIX}/_index/{SHARD.name}").status_code == 403


def test_writes_under_a_bad_prefix_are_404(client: TestClient):
    assert client.post(f"/bogus/_changelog/bogus/{GENERATION}").status_code == 404
    assert client.put("/stream-1of3/_index/stream-1of3").status_code == 404


def test_changelog_sends_the_shard_values_of_each_fingerprint(
    client: TestClient, changelog  # noqa: F811
):
    fps = [_random_fingerprint(seed) for seed in range(3)]
    ids = [_add(changelog, fp) for fp in fps]

    decoded = msgspec.msgpack.decode(client.get(FEED, params={"after": 0}).content)

    assert [e["i"] for e in decoded["e"]] == _positions(changelog)
    assert [e["c"]["i"]["i"] for e in decoded["e"]] == ids
    assert [e["c"]["i"]["h"] for e in decoded["e"]] == [
        _expected(changelog, fp) for fp in fps
    ]
    assert all(len(e["c"]["i"]["h"]) > 120 for e in decoded["e"])
    assert decoded["r"] == IDLE_RETRY_MS


def test_changelog_full_batch_is_judged_on_rows_read(
    client: TestClient, changelog  # noqa: F811
):
    for seed in range(3):
        _add(changelog, _random_fingerprint(seed))
    decoded = msgspec.msgpack.decode(
        client.get(FEED, params={"after": 0, "max": 2}).content
    )
    assert len(decoded["e"]) == 2
    assert decoded["r"] == BUSY_RETRY_MS


def _nothing_in_shard(engine) -> list[int]:
    """A fingerprint with no values left for SHARD: its hashes all fall in
    other shards."""
    rng = random.Random(9)
    fp: list[int] = []
    while len(fp) < 300:
        h = rng.getrandbits(32)
        if (h >> 4) & 3 != SHARD.k:
            fp.append(h - 2**32 if h & 0x80000000 else h)
    assert _expected(engine, fp) == []
    return fp


def test_a_fingerprint_with_nothing_in_the_shard_still_advances_the_cursor(
    client: TestClient, changelog  # noqa: F811
):
    """A consumer resumes after the last entry it got. If the batch ended on a
    fingerprint with nothing for this shard and it were left out, the consumer
    would read the same rows again, forever."""
    empty = _nothing_in_shard(changelog)
    full_id = _add(changelog, _random_fingerprint(1))
    _add(changelog, empty)
    _add(changelog, empty)
    positions = _positions(changelog)

    decoded = msgspec.msgpack.decode(client.get(FEED, params={"after": 0}).content)
    entries = decoded["e"]
    # The one in the middle is dropped; the last is sent, with no terms.
    assert [e["i"] for e in entries] == [positions[0], positions[2]]
    assert entries[0]["c"]["i"]["i"] == full_id
    assert entries[1]["c"]["i"]["h"] == []

    # Only empties left: still one entry, at the end of what was read.
    decoded = msgspec.msgpack.decode(
        client.get(FEED, params={"after": positions[0]}).content
    )
    assert [e["i"] for e in decoded["e"]] == [positions[2]]


def test_changelog_below_retention_answers_410(
    client: TestClient, changelog  # noqa: F811
):
    _add(changelog, _random_fingerprint(1))
    _add(changelog, _random_fingerprint(2))
    first, second = _positions(changelog)
    _record_retention_floor(changelog, second)
    assert client.get(FEED, params={"after": first}).status_code == 410
    assert client.get(FEED, params={"after": second}).status_code == 200


def test_bootstrap_streams_the_shard(client: TestClient, changelog):  # noqa: F811
    fps = [_random_fingerprint(seed) for seed in range(3)]
    fps.insert(1, _nothing_in_shard(changelog))
    ids = [_add(changelog, fp) for fp in fps]

    for chunk in (1, 2, 1000):
        header, changes = _decode_bootstrap(
            client.get(BOOTSTRAP, params={"chunk": chunk}).content
        )
        assert header["p"] == _positions(changelog)[-1]
        # The fingerprint with nothing in the shard is not sent at all.
        assert [c["i"]["i"] for c in changes] == [ids[0]] + ids[2:]
        assert [c["i"]["h"] for c in changes] == [
            _expected(changelog, fp) for fp in fps if fp is not fps[1]
        ]


def test_bootstrap_and_changelog_agree(client: TestClient, changelog):  # noqa: F811
    fps = [_random_fingerprint(seed) for seed in range(3)]
    for fp in fps:
        _add(changelog, fp)
    for k in range(4):
        shard = StreamShard(k, 4)
        prefix = "/" + shard.name
        _, changes = _decode_bootstrap(
            client.get(f"{prefix}/_bootstrap/{shard.name}/{GENERATION}").content
        )
        log = msgspec.msgpack.decode(
            client.get(
                f"{prefix}/_changelog/{shard.name}/{GENERATION}", params={"after": 0}
            ).content
        )["e"]
        assert [c["i"] for c in changes] == [e["c"]["i"] for e in log]


def test_bootstrap_after_the_whole_log_expired_resumes_at_the_floor(
    client: TestClient, changelog  # noqa: F811
):
    """With every changelog row gone, position 0 would be answered with 410
    on the very next read, and the node would bootstrap again, forever."""
    _add(changelog, _random_fingerprint(1))
    floor = _positions(changelog)[-1]
    with changelog.connect() as conn:
        conn.execute(sql.text("DELETE FROM fpindex_changelog"))
        conn.commit()
    _record_retention_floor(changelog, floor)

    header, changes = _decode_bootstrap(client.get(BOOTSTRAP).content)
    assert header["p"] == floor
    assert len(changes) == 1
    assert client.get(FEED, params={"after": header["p"]}).status_code == 200
