# papaia-flow-engine

Execution layer of papaia Flow on PostgreSQL 18 (ADR 0004, 0005, 0006): run
queue with `FOR UPDATE SKIP LOCKED`, lease, heartbeat and fencing, attempt
mark directly before a call, `not_sent` and `needs_review`, waiting runs
without a worker slot, fair assignment between folders, `LISTEN/NOTIFY` as a
wake-up call with a polling fallback, and leadership by advisory lock with an
epoch on every write.

Only this package touches the schema `flow_exec` (AR-03). Migrations are plain
versioned SQL files in `src/papaia_flow_engine/migrations/`.

Database tests need a PostgreSQL 18.7 test database:

```bash
make test-db        # starts deploy/compose/test, runs the tests, stops it
```

They read `FLOW_TEST_DSN` and are skipped without it. The conformance test
replays sequences of the executable model (`papaia-flow-model`) against the
database; `FLOW_ENGINE_CONFORMANCE_SEQUENCES` sets their number.
