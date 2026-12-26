# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""What a stream index shard holds.

The stream indexes match radio streams against whole fingerprints rather than
the 120-term query the main index keeps. Each fingerprint contributes every one
of its hashes except:

  - the silence hash, compared on the full 32 bits,
  - the terms the main index already has for it, which is what
    acoustid_extract_query() returns, since that is what the changelog trigger
    and the main bootstrap store.

Each hash is cut to its top NUM_QUERY_BITS (28) bits, `v = h >> 4`, and the
values are deduplicated. A shard `k` of `n` (n a power of two) keeps the values
with `v & (n - 1) == k` and stores `v >> log2(n)`, because the low bits are
implied by the shard. For n=4 that is `h >> 6` in shard `(h >> 4) & 3`, the
scheme of the shards the one-off loader built, so query clients that already
speak it keep working.

The shard is named `stream-{k}of{n}`, and that name is all a node needs: see
the feed's mount, which serves each shard under its own URL prefix.
"""

import re
from collections.abc import Iterable
from typing import NamedTuple

from acoustid.fingerprint import NUM_QUERY_BITS, SILENCE_HASH

QUERY_SHIFT = 32 - NUM_QUERY_BITS

# The shard bits come out of a 28-bit value, so there can be no more shards
# than that leaves room for.
MAX_SHARD_BITS = NUM_QUERY_BITS

# Nine digits is enough for any valid shard (2^28 has nine) and keeps int()
# away from a name long enough to hit its digit limit.
_NAME = re.compile(r"stream-(0|[1-9][0-9]{0,8})of([1-9][0-9]{0,8})")


class StreamShard(NamedTuple):
    k: int
    n: int

    @property
    def bits(self) -> int:
        return self.n.bit_length() - 1

    @property
    def name(self) -> str:
        return "stream-{}of{}".format(self.k, self.n)


def parse_stream_shard(name: str) -> StreamShard | None:
    """The shard a name like `stream-1of4` stands for, or None.

    Only the canonical spelling is accepted (no leading zeros), so one shard
    has one name and a node cannot end up replicating the same data under two.
    """
    match = _NAME.fullmatch(name)
    if match is None:
        return None
    k, n = int(match.group(1)), int(match.group(2))
    if n & (n - 1) or n > 1 << MAX_SHARD_BITS or k >= n:
        return None
    return StreamShard(k, n)


def stream_values(
    fingerprint: Iterable[int], main_query: Iterable[int], shard: StreamShard
) -> list[int]:
    """The terms `shard` holds for one fingerprint, sorted.

    `main_query` is acoustid_extract_query() of the same fingerprint. Its terms
    are full 32-bit values with the low bits masked off, so shifting them gives
    the same 28-bit values as shifting the raw hashes.
    """
    excluded = {(q & 0xFFFFFFFF) >> QUERY_SHIFT for q in main_query}
    mask = shard.n - 1
    # The silence hash is dropped on its full value, before the shift, as the
    # loader does: a hash that only shares its top bits with it is kept.
    values = {
        u >> QUERY_SHIFT
        for u in (h & 0xFFFFFFFF for h in fingerprint)
        if u != SILENCE_HASH
    }
    return sorted(v >> shard.bits for v in values - excluded if v & mask == shard.k)
