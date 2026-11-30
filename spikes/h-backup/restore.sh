#!/usr/bin/env bash
# Spike (h), part 1: does the UNLOGGED session-token table survive a restore?
#
# Fills an UNLOGGED table (session tokens) and a logged control table, then
# restores through four paths and after a database crash, counting rows each
# time. Prints one JSON object per path and writes them to the raw-data file
# given as $1 (default: ../../docs/m0/raw/h/restore-<utc>.jsonl).
#
# Paths:
#   A  papaia-ctl backup equivalent: `docker pause` the database container,
#      tar the data volume with alpine:3, unpause (what tools/lib/sh/backup.sh
#      of papaia Core does for a volume); restore = untar into a fresh volume.
#   B  pg_basebackup (plain format, WAL streamed) into a fresh data directory.
#   C  point-in-time recovery: base backup B plus archived WAL, recovery target
#      time between two batches of logged rows.
#   D  cold copy: clean shutdown (`docker stop`), tar the volume, restore.
#   X  crash: `docker kill -s KILL` the running server, start it again.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${1:-$here/../../docs/m0/raw/h/restore-$(date -u +%Y%m%dT%H%M%SZ).jsonl}"
work="$here/out"
mkdir -p "$work" "$(dirname "$out")"
: > "$out"

P=flow-spike-h
IMG=postgres:18.3
PGDATA_DIR=/var/lib/postgresql/18/docker
LABEL=(--label "com.docker.compose.project=$P")

cleanup() {
  for c in "$P-src" "$P-a" "$P-b" "$P-c" "$P-d"; do docker rm -f "$c" >/dev/null 2>&1 || true; done
  for v in "$P-src" "$P-wal" "$P-a" "$P-b" "$P-c" "$P-d"; do docker volume rm "$v" >/dev/null 2>&1 || true; done
}
trap cleanup EXIT
cleanup

psql_in() { docker exec "$1" psql -U postgres -d postgres -Atq -v ON_ERROR_STOP=1 -c "$2"; }

wait_ready() {
  for _ in $(seq 1 120); do
    if docker exec "$1" pg_isready -U postgres -q 2>/dev/null && psql_in "$1" "select 1" >/dev/null 2>&1; then
      # pg_isready answers during recovery; wait until the server accepts writes.
      if [[ "$(psql_in "$1" "select pg_is_in_recovery()")" == "f" ]]; then return 0; fi
    fi
    sleep 1
  done
  echo "server $1 did not become ready" >&2
  docker logs --tail 30 "$1" >&2
  return 1
}

start_on() { # $1 container name, $2 volume, extra docker args...
  local name="$1" vol="$2"
  shift 2
  docker run -d --name "$name" "${LABEL[@]}" -e POSTGRES_PASSWORD=spike -v "$vol:/var/lib/postgresql" "$@" "$IMG" >/dev/null
}

record() { # $1 path, $2 container, $3 note
  local tokens logged valid
  tokens="$(psql_in "$2" "select count(*) from session_tokens")"
  # Fallback under test: a token is usable only on the server start that wrote it.
  valid="$(psql_in "$2" "select count(*) from session_tokens where writer_start = pg_postmaster_start_time()")"
  logged="$(psql_in "$2" "select count(*) from runs")"
  local line
  line="$(printf '{"path":"%s","session_tokens":%s,"usable_tokens_bound_to_server_start":%s,"runs":%s,"note":"%s"}' \
    "$1" "$tokens" "$valid" "$logged" "$3")"
  echo "$line" | tee -a "$out"
}

untar_into() { # $1 archive file in $work, $2 volume
  docker run --rm -v "$work:/backup:ro" -v "$2:/volume" alpine:3 sh -c "tar xzf /backup/$1 -C /volume"
}

docker volume create "${LABEL[@]}" "$P-wal" >/dev/null
docker run --rm -v "$P-wal:/wal" alpine:3 chown 999:999 /wal

docker run -d --name "$P-src" "${LABEL[@]}" -e POSTGRES_PASSWORD=spike \
  -v "$P-src:/var/lib/postgresql" -v "$P-wal:/wal" "$IMG" \
  -c wal_level=replica -c archive_mode=on -c archive_timeout=60 \
  -c "archive_command=test ! -f /wal/%f && cp %p /wal/%f" >/dev/null
wait_ready "$P-src"

psql_in "$P-src" "
create unlogged table session_tokens(run_id int primary key, token text not null, subject_exp timestamptz not null,
  writer_start timestamptz not null default pg_postmaster_start_time());
create table runs(id int primary key, note text not null);
insert into session_tokens select g, md5(g::text), now() + interval '10 minutes' from generate_series(1,1000) g;
insert into runs select g, 'before-backup' from generate_series(1,1000) g;
checkpoint;"
record source "$P-src" "filled before backups"

# --- A: papaia-ctl backup equivalent (pause + tar of the live volume) -------
docker pause "$P-src" >/dev/null
docker run --rm -v "$P-src:/volume:ro" -v "$work:/backup" alpine:3 tar czf /backup/a.tgz -C /volume .
docker unpause "$P-src" >/dev/null
docker volume create "${LABEL[@]}" "$P-a" >/dev/null
untar_into a.tgz "$P-a"
start_on "$P-a" "$P-a"
wait_ready "$P-a"
record A-papaia-ctl-backup-equivalent "$P-a" "pause+tar of live volume, restored by untar"
docker rm -f "$P-a" >/dev/null

# --- B: pg_basebackup --------------------------------------------------------
docker exec "$P-src" sh -c "rm -rf /wal/base && pg_basebackup -U postgres -D /wal/base -Fp -X stream -c fast"
restore_base() { # $1 volume
  docker volume create "${LABEL[@]}" "$1" >/dev/null
  docker run --rm -v "$P-wal:/wal:ro" -v "$1:/dst" alpine:3 sh -c \
    "mkdir -p /dst/18/docker && cp -a /wal/base/. /dst/18/docker/ && chown -R 999:999 /dst && chmod 700 /dst/18/docker"
}
restore_base "$P-b"
start_on "$P-b" "$P-b"
wait_ready "$P-b"
record B-pg_basebackup "$P-b" "plain base backup with streamed WAL"
docker rm -f "$P-b" >/dev/null

# --- C: point-in-time recovery -------------------------------------------------
psql_in "$P-src" "
insert into session_tokens select g, md5(g::text), now() + interval '10 minutes' from generate_series(1001,2000) g;
insert into runs select g, 'before-target' from generate_series(1001,1500) g;"
target="$(psql_in "$P-src" "select now()")"
sleep 2
psql_in "$P-src" "insert into runs values (2001, 'after-target')"
psql_in "$P-src" "select pg_switch_wal()" >/dev/null
psql_in "$P-src" "insert into runs values (2002, 'after-target')"
psql_in "$P-src" "select pg_switch_wal()" >/dev/null
sleep 3
restore_base "$P-c"
docker run --rm -v "$P-c:/dst" alpine:3 sh -c "
  d=/dst${PGDATA_DIR#/var/lib/postgresql}
  touch \$d/recovery.signal
  printf \"restore_command = 'cp /wal/%%f %%p'\nrecovery_target_time = '$target'\nrecovery_target_action = 'promote'\n\" >> \$d/postgresql.auto.conf
  chown -R 999:999 /dst"
start_on "$P-c" "$P-c" -v "$P-wal:/wal:ro"
wait_ready "$P-c"
after="$(psql_in "$P-c" "select count(*) from runs where note = 'after-target'")"
record C-point-in-time "$P-c" "target $target; rows after target present: $after"
docker rm -f "$P-c" >/dev/null

# --- D: cold copy after clean shutdown ----------------------------------------
docker stop -t 60 "$P-src" >/dev/null
docker run --rm -v "$P-src:/volume:ro" -v "$work:/backup" alpine:3 tar czf /backup/d.tgz -C /volume .
docker volume create "${LABEL[@]}" "$P-d" >/dev/null
untar_into d.tgz "$P-d"
start_on "$P-d" "$P-d"
wait_ready "$P-d"
record D-cold-copy "$P-d" "docker stop (clean shutdown), tar, untar"
docker rm -f "$P-d" >/dev/null

# --- X: crash ------------------------------------------------------------------
docker start "$P-src" >/dev/null
wait_ready "$P-src"
record X0-after-clean-restart "$P-src" "same server after clean stop and start"
docker kill -s KILL "$P-src" >/dev/null
docker start "$P-src" >/dev/null
wait_ready "$P-src"
record X-crash-sigkill "$P-src" "docker kill -s KILL, start"

echo "raw data: $out"
