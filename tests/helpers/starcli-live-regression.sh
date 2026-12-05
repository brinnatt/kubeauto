#!/usr/bin/env bash
set -euo pipefail

TOOL="${STARCLI_TOOL:?}"
ARCHIVE="${STARCLI_ARCHIVE:?}"
ARCHIVE_SHA256="${STARCLI_ARCHIVE_SHA256:?}"
CLIENT_MODE="${STARCLI_CLIENT_MODE:-docker}"
[[ "$CLIENT_MODE" == docker || "$CLIENT_MODE" == native ]] || { echo STARCLI_CLIENT_MODE_REFUSED >&2; exit 2; }
BIND_IP="${STARCLI_BIND_IP:?}"
[[ "$BIND_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ && "$BIND_IP" != 127.* ]] || { echo STARCLI_BIND_IP_REFUSED >&2; exit 2; }
ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | grep -Fxq "$BIND_IP" || { echo STARCLI_BIND_IP_NOT_LOCAL >&2; exit 2; }
PRIORITY_NETWORKS="$BIND_IP/32"
ROOT=/tmp/starcli-live
HOME_SR="$ROOT/starrocks"
FE_META="$ROOT/fe-meta"
FE_HOST=127.0.0.1
FE_HTTP=18030
FE_RPC=19020
FE_QUERY=19030
FE_EDIT=19010
BE_PORT=18060
BE_HTTP=18040
BE_HEARTBEAT=18050
BE_BRPC=18061
CN_PORT=18062
CN_HTTP=18042
CN_HEARTBEAT=18052
CN_BRPC=18063
PASSWORD='starcli-live-password'
MYSQL_CLIENT_IMAGE=hub.talkedu.cn/kubeauto/mysql-8.4:8.4.4
MYSQL_CLIENT_DIGEST=sha256:c26ba5d7363cdae3f0a31665b2ab9106397324dde56ed536364776901b924b83
MYSQL_CLIENT_REF="${MYSQL_CLIENT_IMAGE%:*}@$MYSQL_CLIENT_DIGEST"

ensure_mysql_client() {
  local candidate
  for candidate in "$MYSQL_CLIENT_REF" "docker.io/brinnatt/mysql-8.4@$MYSQL_CLIENT_DIGEST"; do
    if docker image inspect "$candidate" >/dev/null 2>&1 ||
       timeout --signal=TERM --kill-after=15s 20m docker pull "$candidate"; then
      docker image inspect "$candidate" >/dev/null 2>&1 || return 1
      MYSQL_CLIENT_REF="$candidate"
      echo "STARCLI_MYSQL_CLIENT_READY digest=$MYSQL_CLIENT_DIGEST reference=$MYSQL_CLIENT_REF"
      return 0
    fi
  done
  return 1
}

fail() { echo "STARCLI_LIVE_FAIL: $*" >&2; exit 1; }
run() { echo "+ $*"; "$@"; }
run_tool() { echo "+ StarCli $*"; "$TOOL" "$@"; }
cleanup() {
  local original_rc=$?
  set +e
  if [[ "$original_rc" != 0 ]]; then
    echo "STARCLI_FIXTURE_DIAGNOSTICS rc=$original_rc"
    systemctl --no-pager --full status starrocks-fe starrocks-be starrocks-cn
    for diagnostic in "$HOME_SR/fe/log/fe.warn.log" "$HOME_SR/be/log/be.WARNING"; do
      [[ ! -f "$diagnostic" ]] || tail -n 20 "$diagnostic"
    done
  fi
  [[ -x "$TOOL" ]] && "$TOOL" --deploy cn --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --clean --force --user root --group root >/dev/null 2>&1 || true
  [[ -x "$TOOL" ]] && "$TOOL" --deploy be --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --clean --force --user root --group root >/dev/null 2>&1 || true
  [[ -x "$TOOL" ]] && "$TOOL" --deploy fe --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --clean --force --user root --group root >/dev/null 2>&1 || true
  rm -f /tmp/starcli-invalid.out
  docker ps -aq --filter 'name=^/starcli-mysql-client-' | while read -r container; do
    [[ -n "$container" ]] && docker rm -f "$container" >/dev/null 2>&1 || true
  done
  rm -rf "$ROOT"
}
trap cleanup EXIT INT TERM

test -f "$ARCHIVE" || fail "fixed StarRocks archive missing: $ARCHIVE"
echo "$ARCHIVE_SHA256  $ARCHIVE" | sha256sum -c - >/dev/null || fail "archive SHA256 mismatch"
if ! command -v java >/dev/null 2>&1; then dnf install -y java-17-openjdk-headless; fi
command -v java >/dev/null 2>&1 || fail "Java 17 prerequisite missing"
java -version 2>&1 | grep -Eq 'version "(17|[2-9][0-9])' || fail "Java 17+ prerequisite missing"
command -v docker >/dev/null 2>&1 || fail "Docker prerequisite missing for isolated mysql client"
if [[ "$CLIENT_MODE" == native ]]; then
  # Signed Rocky AppStream package; use the real mysql CLI without a server image download.
  dnf install -y mariadb-10.3.39-2.module+el8.10.0+40062+b4bfe4b1.x86_64
  [[ "$(rpm -q --qf '%{VERSION}-%{RELEASE}' mariadb)" == 10.3.39-2.module+el8.10.0+40062+b4bfe4b1 ]] || fail "native client version mismatch"
  command -v mysql >/dev/null 2>&1 || fail "native mysql client unavailable"
  echo "STARCLI_MYSQL_CLIENT_READY native=1 $(mysql --version)"
else
ensure_mysql_client || fail "fixed mysql client image unavailable"
docker image inspect "$MYSQL_CLIENT_REF" >/dev/null 2>&1 || fail "mysql client image digest mismatch"
fi
rm -rf "$ROOT"; mkdir -p "$ROOT"
PY_FIXTURE="$(command -v python3.12 || command -v python3)"
run "$PY_FIXTURE" - "$ARCHIVE" "$ROOT" <<'PY'
import copy
import os
import sys
import tarfile

archive, destination = sys.argv[1:]
destination = os.path.realpath(destination)
with tarfile.open(archive, mode="r:gz") as source:
    members = source.getmembers()
    member_names = {member.name.rstrip("/") for member in members}
    safe_members = []
    for member in members:
        target = os.path.realpath(os.path.join(destination, member.name))
        if os.path.commonpath((destination, target)) != destination:
            raise SystemExit(f"archive member escapes destination: {member.name!r}")
        if member.issym() and os.path.isabs(member.linkname):
            sibling = os.path.normpath(
                os.path.join(os.path.dirname(member.name), os.path.basename(member.linkname))
            )
            if sibling not in member_names:
                raise SystemExit(
                    f"absolute archive link has no sibling target: {member.name!r}"
                )
            member = copy.copy(member)
            member.linkname = os.path.basename(member.linkname)
        safe_members.append(member)
    source.extractall(destination, members=safe_members, filter="data")
PY
mkdir -p "$ROOT/bin"
if [[ "$CLIENT_MODE" == docker ]]; then
cat >"$ROOT/bin/mysql" <<EOF
#!/usr/bin/env bash
exec docker run --rm --name "starcli-mysql-client-\$\$" --pull=never --network host \
  -e MYSQL_PWD --entrypoint mysql "$MYSQL_CLIENT_REF" "\$@"
EOF
chmod 0755 "$ROOT/bin/mysql"
fi
export PATH="$ROOT/bin:$PATH"
found_home="$(find "$ROOT" -mindepth 1 -maxdepth 2 -type d -name fe -printf '%h\n' | head -1)"
test -n "$found_home" || fail "archive has no StarRocks FE layout"
mv "$found_home" "$HOME_SR"
test -x "$HOME_SR/fe/bin/start_fe.sh" || fail "FE launcher missing"
test -x "$HOME_SR/be/bin/start_be.sh" || fail "BE launcher missing"
test -x "$HOME_SR/be/bin/start_cn.sh" || fail "CN launcher missing"

run_tool --deploy fe --starrocks-home "$HOME_SR" --meta-dir "$FE_META" \
  --http-port "$FE_HTTP" --rpc-port "$FE_RPC" --query-port "$FE_QUERY" --edit-log-port "$FE_EDIT" \
  --priority-networks "$PRIORITY_NETWORKS" --default-replication-num 1 --verify --user root --group root
run_tool --deploy fe --starrocks-home "$HOME_SR" --meta-dir "$FE_META" \
  --http-port "$FE_HTTP" --rpc-port "$FE_RPC" --query-port "$FE_QUERY" --edit-log-port "$FE_EDIT" \
  --setup --root-password "$PASSWORD" --user root --group root
run_tool --status --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD"
(echo >/dev/tcp/127.0.0.1/$FE_HTTP) >/dev/null 2>&1 || fail "FE HTTP port not listening"
(echo >/dev/tcp/127.0.0.1/$FE_QUERY) >/dev/null 2>&1 || fail "FE query port not listening"

grep -q '^audit_log_enable_compress = true$' "$HOME_SR/fe/conf/fe.conf" || fail "new install compression missing"
grep -q '^audit_log_delete_age = 7d$' "$HOME_SR/fe/conf/fe.conf" || fail "new install retention missing"

# CLI-over-config precedence and idempotent repeat deployment.
cat >"$ROOT/config.json" <<EOF
{"deploy":"fe","starrocks_home":"$HOME_SR","meta_dir":"$FE_META","http_port":18031,"rpc_port":18021,"query_port":18031,"edit_log_port":18011,"enable_systemd":true,"priority_networks":"$PRIORITY_NETWORKS","extra_config":{"audit_log_dir":"$ROOT/audit","audit_log_enable_compress":true,"audit_log_delete_age":"120s","log_roll_size_mb":1}}
EOF
run_tool --config "$ROOT/config.json" --deploy fe --starrocks-home "$HOME_SR" \
  --meta-dir "$FE_META" --http-port "$FE_HTTP" --rpc-port "$FE_RPC" --query-port "$FE_QUERY" --edit-log-port "$FE_EDIT" \
  --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --force --user root --group root
grep -q '^http_port = 18030$' "$HOME_SR/fe/conf/fe.conf" || fail "CLI did not override JSON config"
for _ in $(seq 1 60); do
  (echo >/dev/tcp/127.0.0.1/$FE_QUERY) >/dev/null 2>&1 && break
  sleep 1
done
(echo >/dev/tcp/127.0.0.1/$FE_QUERY) >/dev/null 2>&1 || fail "FE did not become query-ready after force redeploy"

# Preflight must reject failures through the real CLI before replacing the live config.
conf_before="$(sha256sum "$HOME_SR/fe/conf/fe.conf" | cut -d' ' -f1)"
mkdir -m 0700 "$ROOT/refused-audit"
for failure in permission space mount; do
  "$PY_FIXTURE" - "$ROOT" "$failure" <<'PY_REFUSAL'
import json,pathlib,sys
root=pathlib.Path(sys.argv[1]); mode=sys.argv[2]
keys=('sys_log_dir','dump_log_dir','big_query_log_dir','profile_log_dir','feature_log_dir','internal_log_dir')
config=dict(extra_config={k:str(root/'probe-logs') for k in keys})
config['extra_config']['audit_log_dir']=str(root/'refused-audit')
if mode=='space': config['fe_log_min_free_mb']=2**40
if mode=='mount': config['fe_audit_expected_mount']=str(root/'absent-mount')
(root/'refusal.json').write_text(json.dumps(config))
PY_REFUSAL
  if "$TOOL" --config "$ROOT/refusal.json" --deploy fe --starrocks-home "$HOME_SR" \
    --meta-dir "$ROOT/refusal-meta" --http-port 18130 --rpc-port 19120 --query-port 19130 --edit-log-port 19110 \
    --no-systemd --user nobody --group "$(id -gn nobody)" >"$ROOT/refusal.out" 2>&1; then
    fail "log preflight accepted $failure"
  fi
  grep -q 'FE日志预检失败' "$ROOT/refusal.out" || { cat "$ROOT/refusal.out"; fail "unrelated log refusal $failure"; }
  case "$failure" in
    permission) grep -q '服务用户无法写入日志目录' "$ROOT/refusal.out" ;;
    space) grep -q '可用空间/inode不足' "$ROOT/refusal.out" ;;
    mount) grep -q '预期挂载未满足' "$ROOT/refusal.out" ;;
  esac
  test "$conf_before" = "$(sha256sum "$HOME_SR/fe/conf/fe.conf" | cut -d' ' -f1)" || fail "preflight replaced live configuration"
done
echo "STARCLI_LOG_REFUSAL_PASS service-user=1 low-space=1 expected-mount=1 original-config=preserved"

run_tool --deploy be --starrocks-home "$HOME_SR" --storage-root-path "$ROOT/be-data,medium:SSD" \
  --be-port "$BE_PORT" --be-http-port "$BE_HTTP" --heartbeat-port "$BE_HEARTBEAT" --brpc-port "$BE_BRPC" \
  --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --priority-networks "$PRIORITY_NETWORKS" \
  --user root --group root
run_tool --deploy be --starrocks-home "$HOME_SR" --storage-root-path "$ROOT/be-data,medium:SSD" \
  --be-port "$BE_PORT" --be-http-port "$BE_HTTP" --heartbeat-port "$BE_HEARTBEAT" --brpc-port "$BE_BRPC" \
  --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --user root --group root

run_tool --status --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" >"$ROOT/status-be.out"
grep -q 'BE节点:' "$ROOT/status-be.out" || fail "BE status section missing"
grep -q "$BE_HEARTBEAT" "$ROOT/status-be.out" || fail "deployed BE missing from status"

# Independent SQL readback checks the instance deployed through StarCli, not just a registered port.
"$PY_FIXTURE" - "$FE_HOST" "$FE_QUERY" "$BE_HEARTBEAT" "$PASSWORD" <<'PY_READY'
import os, subprocess, sys, time
deadline=time.monotonic()+60
while time.monotonic()<deadline:
    result=subprocess.run(['mysql','-h',sys.argv[1],'-P',sys.argv[2],'-uroot','-e','SHOW BACKENDS;'],
        env=dict(os.environ,MYSQL_PWD=sys.argv[4]),capture_output=True,text=True,timeout=15)
    rows=[line.split('\t') for line in result.stdout.strip().splitlines()]
    if result.returncode==0 and rows and {'HeartbeatPort','Alive'}<=set(rows[0]):
        nodes=[dict(zip(rows[0],row)) for row in rows[1:]]
        if any(n.get('HeartbeatPort')==sys.argv[3] and n.get('Alive')=='true' for n in nodes):
            print('STARCLI_STORAGE_READY_PASS alive=1');break
    time.sleep(1)
else:
    raise SystemExit('STARCLI_STORAGE_NOT_READY '+result.stdout+result.stderr)
PY_READY
MYSQL_PWD="$PASSWORD" mysql -h "$FE_HOST" -P "$FE_QUERY" -uroot -e '
CREATE DATABASE starcli_log_gate;
CREATE TABLE starcli_log_gate.readback (id INT, value VARCHAR(32)) DUPLICATE KEY(id)
DISTRIBUTED BY HASH(id) BUCKETS 1 PROPERTIES("replication_num"="1");
INSERT INTO starcli_log_gate.readback VALUES (1,"starcli-fixture");'
readback="$(MYSQL_PWD="$PASSWORD" mysql -h "$FE_HOST" -P "$FE_QUERY" -uroot -BN -e 'SELECT value FROM starcli_log_gate.readback WHERE id=1;')"
[[ "$readback" == starcli-fixture ]] || fail "storage SQL readback mismatch"
MYSQL_PWD="$PASSWORD" mysql -h "$FE_HOST" -P "$FE_QUERY" -uroot -e 'DROP DATABASE starcli_log_gate FORCE;'
echo "STARCLI_STORAGE_READBACK_PASS rows=1"

# No business payload is read or retained. All SQL below is synthetic test data.
run_tool --check-fe-logs --starrocks-home "$HOME_SR" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" >"$ROOT/log-check.out"
grep -q '^FE_LOG_CHECK_PASS$' "$ROOT/log-check.out" || fail "log settings did not read back"
"$PY_FIXTURE" - "$ROOT/audit" "$FE_QUERY" "$PASSWORD" <<'PY_LOGS'
import gzip, os, pathlib, subprocess, sys, time
path=pathlib.Path(sys.argv[1])
stale=path/'fe.audit.log.20000101-1.gz'
fresh=path/'fe.audit.log.20000102-1.gz'
for p in (stale,fresh):
    with gzip.open(p,'wb') as f: f.write(b'synthetic-retention-fixture')
os.utime(stale,(time.time()-600,)*2)
env=dict(os.environ,MYSQL_PWD=sys.argv[3])
# One client container, bounded synthetic statements; force a size rollover without 1 GiB writes.
sql="SELECT LENGTH('STARCLI_SYNTHETIC_"+'a'*18000+"');\n"
subprocess.run(['mysql','-h','127.0.0.1','-P',sys.argv[2],'-uroot'],input=sql*140,
    text=True,env=env,stdout=subprocess.DEVNULL,check=True,timeout=120)
deadline=time.monotonic()+30
while time.monotonic()<deadline:
    archives=[p for p in path.glob('fe.audit.log.*.gz') if p not in (stale,fresh)]
    if archives and not stale.exists(): break
    time.sleep(1)
assert not stale.exists(), 'expired archive survived rollover'
assert fresh.exists(), 'fresh archive in another date cycle was incorrectly deleted'
assert archives, 'no real compressed rollover'
assert any(b'STARCLI_SYNTHETIC_' in gzip.open(p,'rb').read() for p in archives), 'gzip content readback failed'
print('STARCLI_LOG_ROTATION_PASS gzip=1 ttl=1 date-cycle=1 payload=synthetic')
PY_LOGS

# BE and CN are intentionally mutually exclusive on one host.  Exercise the
# supported lifecycle by cleaning BE through StarCli before deploying CN.
run_tool --deploy be --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" \
  --root-password "$PASSWORD" --clean --force --user root --group root
test ! -e /etc/systemd/system/starrocks-be.service || fail "BE systemd unit survived StarCli cleanup"

# A rejected deployment must not create a service or report success.  Run it
# while the host is role-free so storage-path validation is reached (the
# separate CN/BE conflict branch is checked below).
if "$TOOL" --deploy be --starrocks-home "$HOME_SR" --storage-root-path "../outside" \
  --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --user root --group root >/tmp/starcli-invalid.out 2>&1; then
  fail "invalid storage path unexpectedly succeeded"
fi
grep -qi '存储路径\|storage' /tmp/starcli-invalid.out || fail "invalid storage failure was not diagnosable"
rm -f /tmp/starcli-invalid.out

run_tool --deploy cn --starrocks-home "$HOME_SR" --be-port "$CN_PORT" --be-http-port "$CN_HTTP" \
  --heartbeat-port "$CN_HEARTBEAT" --brpc-port "$CN_BRPC" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" \
  --root-password "$PASSWORD" --user root --group root
run_tool --deploy cn --starrocks-home "$HOME_SR" --be-port "$CN_PORT" --be-http-port "$CN_HTTP" \
  --heartbeat-port "$CN_HEARTBEAT" --brpc-port "$CN_BRPC" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" \
  --root-password "$PASSWORD" --user root --group root
run_tool --status --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" >"$ROOT/status-cn.out"
grep -q 'CN节点:' "$ROOT/status-cn.out" || fail "CN status section missing"
grep -q "$CN_HEARTBEAT" "$ROOT/status-cn.out" || fail "deployed CN missing from status"

# The opposite role must be rejected while CN is active; this proves the
# local coexistence guard without mutating the deployment.
if "$TOOL" --deploy be --starrocks-home "$HOME_SR" --storage-root-path "$ROOT/be-data" \
  --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --user root --group root >/tmp/starcli-invalid.out 2>&1; then
  fail "BE/CN coexistence unexpectedly succeeded"
fi
grep -Eqi '共存|coexist|不能同时|CN.*BE|BE.*CN' /tmp/starcli-invalid.out || fail "BE/CN conflict failure was not diagnosable"
rm -f /tmp/starcli-invalid.out

grep -Fxq "priority_networks = $PRIORITY_NETWORKS" "$HOME_SR/fe/conf/fe.conf" || fail "priority network not rendered"
run_tool --deploy cn --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --clean --force --user root --group root
run_tool --deploy be --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --clean --force --user root --group root
run_tool --deploy fe --starrocks-home "$HOME_SR" --fe-host "$FE_HOST" --fe-query-port "$FE_QUERY" --root-password "$PASSWORD" --clean --force --user root --group root
test ! -e /etc/systemd/system/starrocks-fe.service || fail "FE systemd unit leaked"
test ! -e /etc/systemd/system/starrocks-be.service || fail "BE systemd unit leaked"
test ! -e /etc/systemd/system/starrocks-cn.service || fail "CN systemd unit leaked"
test -s "$ROOT/audit/fe.audit.log" || fail "external audit was removed by clean"
echo "STARCLI_EXTERNAL_AUDIT_PRESERVED_PASS"
# Requalify only the changed frozen artifact; sibling tools keep their accepted cross-runtime evidence.
for runtime in debian12 ubuntu24; do
  if [[ "$runtime" == debian12 ]]; then
    image=swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/library/debian@sha256:9df39a1d5bfac0249f0eef61a3ff74fcf7576c5947f23127c57e92267ad98ced
  else
    image=swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/library/ubuntu@sha256:b0c08a4b639b5fca9aa4943ecec614fe241a0cebd1a7b460093ccaeae70df698
  fi
  docker image inspect "$image" >/dev/null 2>&1 || timeout 180s docker pull "$image"
  mkdir -p "$ROOT/portability-$runtime"
  docker run --rm --name "starcli-mysql-client-portability-$runtime" --network none \
    -v "$TOOL:/tools/StarCli:ro" -v "$ROOT/portability-$runtime:/work" "$image" bash -c '
      set -euo pipefail
      mkdir /work/runtime
      echo customer-input >/work/customer.keep
      TMPDIR=/work/runtime /tools/StarCli --help >/work/help1 & first=$!
      TMPDIR=/work/runtime /tools/StarCli --help >/work/help2 & second=$!
      wait "$first"; wait "$second"
      grep -q -- --check-fe-logs /work/help1
      test "$(cat /work/customer.keep)" = customer-input
      test -z "$(find /work/runtime -mindepth 1 -print -quit)"
    '
  echo "STARCLI_PORTABILITY_PASS runtime=$runtime isolation=1"
done
echo "STARCLI_LIVE_REGRESSION_PASS fe=1 be=1 cn=1 config-override=1 idempotent=1 cleanup=1"
