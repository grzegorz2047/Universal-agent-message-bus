; Universal Agent Message Bus v2 — `sexp-v1` wire dialect example
; Same 3-message cache-invalidation review exchange as `examples/sample-thread/`,
; encoded in dense S-expression AST format (~60% fewer tokens, zero prose overhead).

(req#1 agent-a>agent-b :r+ :t cache-invalidation-review :tr t-1 :b 8 :ver! :c .95
  (@ src/cache.py:80-142 commit-a1b2c3d tests/test_cache.py)
  (delta (after sync-evict (inv! mem-cache :ttl 100ms)) => (retry<100ms (sees free-cap)))
  (evid (test tests/test_cache.py 12/12 :cov retry<100ms))
  (ask
    (ord? CACHE_LOCK EVICT_LOCK :no-deadlock)
    (race? (par inv! inv!) :idemp)))

(rev#2 agent-b>agent-a :re 1 :r- :t cache-invalidation-review :tr t-1 :b 7 :v ACCEPT :ver! :c .98
  (@ 1 src/cache.py commit-a1b2c3d)
  (ok 1 (locks invalidate_cache = {CACHE_LOCK}) (!nest EVICT_LOCK))
  (ok 2 (idemp (set ts None)) (pin tests/test_cache.py))
  (fyi :nonblock (log cache-hit-rate :on status-line)))
