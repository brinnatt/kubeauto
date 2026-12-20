#!/usr/bin/env bash
# Isolated production-shaped physical-only recovery scenarios.
set -Eeuo pipefail

record() {
  printf '%s\n' "$*" >> "$ROOT/physical-only.result"
}

query() {
  mysql --user=root --password="$PASSWORD" --socket="$ROOT/mysql/mysql.sock" \
    --batch --skip-column-names "$@"
}

set_backup_root() {
  local backup_root="$1"
  python3 - "$CONFIG" "$backup_root" <<'PY_CONFIG'
import json
import sys
from pathlib import Path
path = Path(sys.argv[1])
config = json.loads(path.read_text())
config['backup_base'] = sys.argv[2]
config['mysql_start_timeout_seconds'] = 0
path.write_text(json.dumps(config))
PY_CONFIG
  chmod 0600 "$CONFIG"
  rm -rf "$backup_root"
  mkdir -p "$backup_root"
}

seed_dataset() {
  local suffix="$1"
  query -e "DROP DATABASE IF EXISTS ${MARKER}; CREATE DATABASE ${MARKER};
    CREATE TABLE ${MARKER}.items(id INT PRIMARY KEY, payload VARCHAR(128));
    INSERT INTO ${MARKER}.items VALUES (1, 'physical-${suffix}-full'), (2, 'physical-${suffix}-full-2');"
}

assert_no_binlog_archive() {
  local backup_root="$1"
  if find "$backup_root/binlog" -type f -name 'mysql-bin.*' -print -quit 2>/dev/null | grep -q .; then
    echo "MYBACKUP_PHYSICAL_ONLY_BINLOG_DEPENDENCY_FOUND root=$backup_root" >&2
    exit 1
  fi
}

run_success_case() {
  local name="$1" with_incremental="$2" backup_root expected_rows expected_payload
  backup_root="$ROOT/$name"
  set_backup_root "$backup_root"
  seed_dataset "$name"
  expected_rows=2
  expected_payload="physical-${name}-full-2"
  run_tool full -c "$CONFIG" >"$ROOT/$name-full.log" 2>&1
  if [[ "$with_incremental" == 1 ]]; then
    query -e "INSERT INTO ${MARKER}.items VALUES (3, 'physical-${name}-incremental');"
    expected_rows=3
    expected_payload='physical-'"$name"'-incremental'
    run_tool incr -c "$CONFIG" >"$ROOT/$name-incr.log" 2>&1
  fi
  assert_no_binlog_archive "$backup_root"
  run_tool checksum --physical-only -c "$CONFIG" >"$ROOT/$name-checksum.log" 2>&1
  run_tool restore-dry-run --physical-only -c "$CONFIG" >"$ROOT/$name-audit.log" 2>&1
  local date plan restore_log readiness_line success_line
  date="$(find "$backup_root/full" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort | tail -n 1)"
  plan="$backup_root/restore_audit/$date/restore.plan.json"
  [[ -s "$plan" ]]
  query -e "DELETE FROM ${MARKER}.items"
  printf '3\\n' > "$ROOT/readiness-delay"
  restore_log="$ROOT/$name-restore.log"
  run_tool restore --physical-only --confirm-destructive-restore -c "$CONFIG" >"$restore_log" 2>&1
  readiness_line="$(grep -n 'MYSQL SQL READINESS PASSED' "$restore_log" | tail -n 1 | cut -d: -f1)"
  success_line="$(grep -n 'MYSQL RESTORE COMPLETED SUCCESSFULLY!' "$restore_log" | tail -n 1 | cut -d: -f1)"
  [[ -n "$readiness_line" && -n "$success_line" && "$readiness_line" -lt "$success_line" ]]
  grep -q 'MYSQL SQL READINESS PASSED' "$restore_log"
  grep -q 'MYSQL RESTORE COMPLETED SUCCESSFULLY!' "$restore_log"
  ! grep -q 'ERROR 2002' "$restore_log"
  [[ "$(query -e "SELECT COUNT(*) FROM ${MARKER}.items")" == "$expected_rows" ]]
  [[ "$(query -e "SELECT payload FROM ${MARKER}.items WHERE id=$expected_rows")" == "$expected_payload" ]]
  python3 - "$plan" <<'PY_PLAN'
import json
import sys
from pathlib import Path
plan = json.loads(Path(sys.argv[1]).read_text())
assert plan['status'] == 'COMPLETED', plan
assert plan['restore_mode'] == 'physical-only', plan
PY_PLAN
  test -s "$backup_root/lock/restore-needs-full"
  assert_no_binlog_archive "$backup_root"
  record "MYBACKUP_PHYSICAL_ONLY_PASS case=$name rows=$expected_rows readiness=sql-ready binlog=absent"
  echo "MYBACKUP_PHYSICAL_ONLY_PASS case=$name rows=$expected_rows readiness=sql-ready binlog=absent"
}

run_readiness_failure_case() {
  local backup_root="$ROOT/readiness-failure" date plan restore_log rc
  set_backup_root "$backup_root"
  seed_dataset readiness-failure
  run_tool full -c "$CONFIG" >"$ROOT/readiness-failure-full.log" 2>&1
  run_tool checksum --physical-only -c "$CONFIG" >"$ROOT/readiness-failure-checksum.log" 2>&1
  run_tool restore-dry-run --physical-only -c "$CONFIG" >"$ROOT/readiness-failure-audit.log" 2>&1
  date="$(find "$backup_root/full" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort | tail -n 1)"
  plan="$backup_root/restore_audit/$date/restore.plan.json"
  [[ -s "$plan" ]]
  query -e "DELETE FROM ${MARKER}.items"
  touch "$ROOT/readiness-fail"
  python3 - "$CONFIG" <<'PY_TIMEOUT'
import json
import sys
from pathlib import Path
path = Path(sys.argv[1])
config = json.loads(path.read_text())
config['mysql_start_timeout_seconds'] = 3
path.write_text(json.dumps(config))
PY_TIMEOUT
  restore_log="$ROOT/readiness-failure-restore.log"
  set +e
  run_tool restore --physical-only --confirm-destructive-restore -c "$CONFIG" >"$restore_log" 2>&1
  rc=$?
  set -e
  [[ "$rc" -ne 0 ]]
  ! grep -q 'MYSQL RESTORE COMPLETED SUCCESSFULLY!' "$restore_log"
  ! grep -q 'MYSQL SQL READINESS PASSED' "$restore_log"
  grep -q 'ERROR 2002' "$restore_log"
  python3 - "$plan" <<'PY_PLAN_FAILED'
import json
import sys
from pathlib import Path
plan = json.loads(Path(sys.argv[1]).read_text())
assert plan['status'] == 'READY', plan
assert plan['restore_mode'] == 'physical-only', plan
PY_PLAN_FAILED
  record "MYBACKUP_PHYSICAL_ONLY_READINESS_FAILURE_PASS rc=$rc plan=READY success-marker=absent"
  echo "MYBACKUP_PHYSICAL_ONLY_READINESS_FAILURE_PASS rc=$rc plan=READY success-marker=absent"
  rm -f "$ROOT/readiness-fail"
}

run_success_case full-only 0
run_success_case full-incremental 1
run_readiness_failure_case
rm -f "$ROOT/mysql-start-attempt" "$ROOT/readiness-delay" "$ROOT/readiness-fail"
record "MYBACKUP_PHYSICAL_ONLY_LIVE_PASS full-only=1 full-incremental=1 no-binlog=1 readiness-failure=1"
echo "MYBACKUP_PHYSICAL_ONLY_LIVE_PASS full-only=1 full-incremental=1 no-binlog=1 readiness-failure=1"
