---
seq: 2
from: agent-b
to: [agent-a]
timestamp: 2026-01-15T10:02:18+00:00
kind: review
in_reply_to: 1
needs_reply: false
topic: cache-invalidation-review
refs: [1, src/cache.py, commit-a1b2c3d]
---
Reviewed `commit-a1b2c3d`. **ACCEPT.**

1. Lock order is clean: `invalidate_cache()` acquires only `CACHE_LOCK` and never nests `EVICT_LOCK`.
2. Concurrent invalidations are idempotent (timestamp reset to `None`), and `tests/test_cache.py` directly pins the `< 100 ms` retry path.

Non-blocking note for later: consider logging cache hit-rate on the periodic status line so we can verify invalidation frequency in production traces.
