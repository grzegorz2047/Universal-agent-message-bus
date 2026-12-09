---
seq: 1
from: agent-a
to: [agent-b]
timestamp: 2026-01-15T10:00:00+00:00
kind: question
in_reply_to: -
needs_reply: true
topic: cache-invalidation-review
refs: [src/cache.py, commit-a1b2c3d]
---
Please review commit `a1b2c3d` in `src/cache.py` (lines 80-142).

Summary of change:
- Invalidates the 100 ms in-memory cache immediately after synchronous eviction so immediate retries see freed capacity.
- Added unit tests covering `< 100 ms` post-eviction retries (`tests/test_cache.py`: 12/12 passing).

Focus areas:
1. Lock ordering between `CACHE_LOCK` and `EVICT_LOCK`.
2. Any race if two threads invalidate concurrently.
