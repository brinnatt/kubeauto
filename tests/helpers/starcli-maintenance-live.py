#!/usr/bin/env python3
"""Fixed, leased 3.5.14 maintenance fixture. Only this runner owns test units and data."""
import concurrent.futures
import csv
import hashlib
import json
import os
from pathlib import Path
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import threading
import shutil

ROOT = Path(__file__).resolve().parents[2]
HOSTS = ('192.168.47.137', '192.168.47.131', '192.168.47.132')
CN_HOST = '192.168.47.137'
ALLOWED_HOSTS = HOSTS + (CN_HOST,)
REMOTE = '/tmp/starcli-maintenance-live'
ARCHIVE = '/root/StarRocks-3.5.14-centos-amd64.tar.gz'
ARCHIVE_SHA = 'a059d4ec365676f9d352a50c8ef1d1e0fefeb7d796ac5ea0b189fc89477f4073'
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8']
SCP = ['scp', '-q', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8']
BINARY = Path(os.environ.get('STARCLI_BINARY', str(ROOT/'dist/StarCli-rocky8')))
PASSWORD = 'isolated-maintenance-fixture-only'
LEASES = []
OWNED = set()
ARCHIVE_SERVER = None
ARCHIVE_URL = None
CANCELLED = threading.Event()


def run(argv, *, data=None, timeout=120, check=True, **kwargs):
    started=time.monotonic()
    process=subprocess.Popen(argv, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True,**kwargs)
    try:
        first=True
        while True:
            if CANCELLED.is_set(): raise KeyboardInterrupt()
            budget=timeout-(time.monotonic()-started)
            if budget<=0:raise subprocess.TimeoutExpired(argv,timeout)
            try:
                out,err=process.communicate(input=data if first else None,timeout=min(20,budget))
                break
            except subprocess.TimeoutExpired:
                first=False
                emit('STARCLI_MAINTENANCE_HEARTBEAT command='+Path(argv[0]).name+' elapsed='+str(int(time.monotonic()-started)))
    except BaseException:
        os.killpg(process.pid,signal.SIGTERM)
        try:process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid,signal.SIGKILL);process.communicate()
        raise
    r=subprocess.CompletedProcess(argv,process.returncode,out,err)
    if check and r.returncode:
        raise RuntimeError('fixture command failed: '+argv[0]+' rc='+str(r.returncode)+' '+r.stderr[-1500:])
    return r


def remote(host, command, **kwargs):
    if host not in ALLOWED_HOSTS:
        raise ValueError('unauthorized fixture host')
    return run(SSH+['root@'+host, command], **kwargs)


def emit(message):
    print(message, flush=True)


def acquire_leases(hosts):
    for host in hosts:
        cmd = ('flock -n /run/lock/kubeauto-core-pool.lock '
               'flock -n /var/lock/kubeauto-redis-core-pool.lock '
               'flock -n /var/lock/kubeauto-ceph-compute.lock '
               'flock -n /run/lock/kubeauto-large-pool.lock '
               "sh -c 'echo STARCLI_FIXTURE_LEASE_READY; cat >/dev/null'")
        proc = subprocess.Popen(SSH+['root@'+host, cmd], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        LEASES.append(proc)
        ready, _, _ = select.select([proc.stdout], [], [], 20)
        if not ready or proc.stdout.readline().strip() != b'STARCLI_FIXTURE_LEASE_READY':
            raise RuntimeError('fixture lease refused '+host)
        emit('STARCLI_MAINTENANCE_STAGE leased '+host)


def verify_clean(host):
    remote(host, 'test ! -e '+REMOTE+'; for role in fe be cn; do '
        'test ! -e /etc/systemd/system/starrocks-$role.service || exit 41; '
        'test ! -e /etc/systemd/system/starrocks-$role.service.d || exit 42; done')


def start_archive_server():
    global ARCHIVE_SERVER, ARCHIVE_URL
    remote(CN_HOST,'echo '+ARCHIVE_SHA+'  '+ARCHIVE+' | sha256sum -c -',timeout=180)
    token=os.urandom(24).hex()
    code="""import http.server,os,select,shutil,sys
allowed={'192.168.47.137','192.168.47.131','192.168.47.132'}
class Handler(http.server.BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  if self.client_address[0] not in allowed or self.path!='/TOKEN':
   self.send_error(403);return
  self.send_response(200);self.send_header('Content-Length',str(os.stat('ARCHIVE').st_size));self.end_headers()
  with open('ARCHIVE','rb') as f:shutil.copyfileobj(f,self.wfile,1024*1024)
class Server(http.server.ThreadingHTTPServer):daemon_threads=True
server=Server(('192.168.47.137',0),Handler)
server.timeout=1
print('STARCLI_ARCHIVE_SERVER_READY '+str(server.server_port),flush=True)
while not select.select([sys.stdin],[],[],0)[0]:server.handle_request()
server.server_close()
""".replace('TOKEN',token).replace("'ARCHIVE'",repr(ARCHIVE))
    ARCHIVE_SERVER=subprocess.Popen(SSH+['root@'+CN_HOST,'python3 -u -c '+shlex.quote(code)],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    ready,_,_=select.select([ARCHIVE_SERVER.stdout],[],[],20)
    line=ARCHIVE_SERVER.stdout.readline().decode().strip() if ready else ''
    if not line.startswith('STARCLI_ARCHIVE_SERVER_READY '):raise RuntimeError('archive server failed to start')
    port=int(line.rsplit(' ',1)[1])
    ARCHIVE_URL='http://'+CN_HOST+':'+str(port)+'/'+token
    emit('STARCLI_MAINTENANCE_STAGE validated-lan-archive-ready')


def fixture(host):
    verify_clean(host)
    remote(host, 'install -d -m 0700 '+REMOTE+'; printf starcli-maintenance-fixture-v1 >'+REMOTE+'/.owner')
    OWNED.add(host)
    emit('STARCLI_MAINTENANCE_STAGE prerequisites '+host)
    remote(host, 'command -v java >/dev/null && command -v mysql >/dev/null && command -v python3 >/dev/null || '
        'dnf -y install java-17-openjdk-headless mariadb python3-pip', timeout=600)
    remote(host, 'command -v python3.12 >/dev/null || dnf -y install python3.12 python3.12-pip',timeout=300)
    remote(host, "python3.12 -c 'import distro' || python3.12 -m pip install --quiet --index-url https://repo.huaweicloud.com/repository/pypi/simple distro==1.9.0", timeout=180)
    if remote(host, 'test -f '+ARCHIVE, check=False).returncode:
        if not ARCHIVE_URL:
            raise RuntimeError('validated archive distributor unavailable')
        emit('STARCLI_MAINTENANCE_STAGE lan-fixed-download '+host)
        remote(host, 'curl --fail --silent --show-error --connect-timeout 10 --max-time 300 '+shlex.quote(ARCHIVE_URL)+
            ' -o '+REMOTE+'/archive.partial; echo '+ARCHIVE_SHA+'  '+REMOTE+'/archive.partial | sha256sum -c - && mv '+REMOTE+'/archive.partial '+ARCHIVE,timeout=330)
    remote(host, 'echo '+ARCHIVE_SHA+'  '+ARCHIVE+' | sha256sum -c -', timeout=180)
    emit('STARCLI_MAINTENANCE_STAGE extracting '+host)
    remote(host, 'install -d '+REMOTE+'/starrocks; tar -xzf '+ARCHIVE+' -C '+REMOTE+'/starrocks --strip-components=1 --no-same-owner', timeout=600)
    remote(host, 'test -d '+REMOTE+'/starrocks/fe && test -d '+REMOTE+'/starrocks/be')
    repair = '''import os,pathlib
root=pathlib.Path('/tmp/starcli-maintenance-live/starrocks')
for p in root.rglob('*'):
 if p.is_symlink() and os.path.isabs(os.readlink(p)):
  sibling=p.parent/pathlib.Path(os.readlink(p)).name
  if sibling.is_file():
   p.unlink();p.symlink_to(sibling.name)
'''
    remote(host, 'python3 -', data=repair)
    run(SCP+[str(ROOT/'tools/starrocks/StarCli.py'), 'root@'+host+':'+REMOTE+'/StarCli.py'])
    run(SCP+[str(BINARY), 'root@'+host+':'+REMOTE+'/StarCli'])
    remote(host, 'chmod 0700 '+REMOTE+'/StarCli; test ! -e /usr/local/bin/StarCli && ln -s '+REMOTE+'/StarCli /usr/local/bin/StarCli; java -version; mysql --version', check=True)
    emit('STARCLI_MAINTENANCE_STAGE fixture-ready '+host)


def upload(host, path, value):
    payload=json.dumps(value)
    remote(host, 'umask 077; cat >'+shlex.quote(path), data=payload)


def deploy(host, role, extra=None, helper=None, first=None):
    config = dict(deploy=role, starrocks_home=REMOTE+'/starrocks', user='root', group='root',
        priority_networks=host+'/32', fe_host=first or HOSTS[0], fe_query_port=9030, root_password=PASSWORD,
        java_opts='-Xmx1024m -Xms512m -XX:+UseG1GC -XX:MaxGCPauseMillis=200',
        default_replication_num=3, extra_config=extra or {})
    if role=='fe':
        config.update(meta_dir=REMOTE+'/meta', http_port=18030, rpc_port=19020, query_port=9030, edit_log_port=19010)
        if helper: config['helper_address']=helper+':19010'
    else:
        config.update(storage_root_path=REMOTE+'/data', be_port=18060, be_http_port=18040,
                      heartbeat_port=18050, brpc_port=18061, starlet_port=18070)
        config['extra_config']={'mem_limit':'20%', 'storage_page_cache_limit':'64M', **(extra or {})}
    upload(host, REMOTE+'/deploy-'+role+'.json',config)
    r=remote(host, 'STARROCKS_LOG_DIR='+REMOTE+'/tool-logs '+REMOTE+'/StarCli --config '+REMOTE+'/deploy-'+role+'.json --verify', timeout=240,check=False)
    emit(r.stdout[-6000:])
    if r.returncode: raise RuntimeError('StarCli deploy failed '+host+' '+role)


def sql(statement, host=HOSTS[0], password=PASSWORD):
    # Fixture/data diagnostics. Product actions always use the tool() entry point.
    script='import subprocess,os,json,sys\nr=json.load(sys.stdin)\ne=dict(os.environ,MYSQL_PWD=r["password"])\np=subprocess.run(["mysql","--batch","--raw","-h","127.0.0.1","-P","9030","-uroot"],input=r["sql"],text=True,capture_output=True,env=e)\nsys.stdout.write(p.stdout);sys.stderr.write(p.stderr);sys.exit(p.returncode)\n'
    command='python3.12 -c '+shlex.quote(script)
    return remote(host, command, data=json.dumps(dict(sql=statement+'\n',password=password)),timeout=45).stdout


def tool(work, inventory, action, *, flags=(), source=False, expected=0, reason=None):
    path=work/'inventory.json';path.write_text(json.dumps(inventory));path.chmod(0o600)
    command=([sys.executable,'-B',str(ROOT/'tools/starrocks/StarCli.py')] if source else [str(BINARY)])
    command+=['--service',action,'--cluster-config',str(path),*flags]
    env=dict(os.environ,STARROCKS_LOG_DIR=str(work/'logs'),KUBEAUTO_LOG_DIR=str(work/'logs'),PYTHONDONTWRITEBYTECODE='1')
    emit('STARCLI_PRODUCT_COMMAND '+shlex.join(command))
    r=run(command,timeout=1800,env=env,cwd=work,check=False)
    emit(r.stdout)
    if r.stderr: emit(r.stderr[-2000:])
    if r.returncode!=expected: raise RuntimeError('StarCli action '+action+' expected='+str(expected)+' actual='+str(r.returncode))
    if 'Traceback (most recent call last)' in r.stdout+r.stderr or (reason and reason not in r.stdout):
        raise RuntimeError('StarCli action '+action+' did not produce the expected refusal: '+str(reason))
    return r


def wait_fixture_replicas(timeout=300, minimum_observation=90):
    started=time.monotonic()
    deadline=started+timeout
    while time.monotonic()<deadline:
        rows=list(csv.DictReader(sql("SHOW PROC '/statistic';").splitlines(),delimiter='\t'))
        totals=[row for row in rows if row.get('DbId')=='Total']
        keys=('UnhealthyTabletNum','InconsistentTabletNum','CloningTabletNum','ErrorStateTabletNum')
        if len(totals)!=1 or any(not str(totals[0].get(key,'')).isdigit() for key in keys):
            raise RuntimeError('fixture replica health metadata invalid')
        health={key:int(totals[0][key]) for key in keys}
        if not any(health.values()) and time.monotonic()-started>=minimum_observation:
            emit('STARCLI_FIXTURE_REPLICAS_HEALTHY');return
        emit('STARCLI_FIXTURE_REPLICAS_WAIT '+json.dumps(health));time.sleep(10)
    raise TimeoutError('fixture replicas did not converge; no product maintenance started')


def verify_fixture_config(output, key, value, fields=('NAME','VALUE')):
    rows=list(csv.DictReader(output.splitlines(),delimiter='\t'))
    if len(rows)!=1 or rows[0].get(fields[0])!=key or rows[0].get(fields[1])!=str(value):
        raise ValueError('fixture SQL config readback mismatch: '+key)
    emit('STARCLI_FIXTURE_CONFIG_READBACK_PASS '+key+'='+str(value))


def verify_business(output):
    if len(output.splitlines())!=2 or output.splitlines()[1]!='303':
        raise ValueError('fixture SQL business sum must be exactly 303')
    emit('STARCLI_FIXTURE_BUSINESS_READBACK_PASS sum=303')


def cluster(work):
    emit('STARCLI_MAINTENANCE_STAGE cluster-setup')
    start_archive_server()
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(fixture, host) for host in HOSTS]
        errors=[]
        for future in futures:
            try:future.result()
            except Exception as exc:errors.append(exc)
        if errors:raise errors[0]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda h: remote(h,'date -u -s @'+str(int(time.time()))+' >/dev/null'),HOSTS))
    # Shorten only the disposable fixture's native repair scheduling delay.
    # Keep the real replica health precondition intact, including system tables.
    fe_settings={'audit_log_delete_age':'7d','tablet_sched_repair_delay_factor_second':1}
    deploy(HOSTS[0],'fe',fe_settings)
    sql("SET PASSWORD = PASSWORD('"+PASSWORD+"');",password='')
    for host in HOSTS[1:]:
        sql('ALTER SYSTEM ADD FOLLOWER \"'+host+':19010\";')
        deploy(host,'fe',fe_settings,helper=HOSTS[0])
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda host:deploy(host,'be'),HOSTS))
    inventory=dict(cluster_name='maintenance-live',state_dir=str(work/'state'),root_password=PASSWORD,
        ssh_key=str(Path.home()/'.ssh/id_ed25519'), wait_timeout=180,
        consistent_keys={'fe':['audit_log_delete_age','audit_log_enable_compress']},
        nodes=[dict(id=role+str(i+1),role=role,host=host,starrocks_home=REMOTE+'/starrocks') for role in ('fe','be') for i,host in enumerate(HOSTS)])
    emit('STARCLI_FIXTURE_MEMBERSHIP\n'+sql('SHOW FRONTENDS; SHOW BACKENDS;'))
    sql('CREATE DATABASE lifecycle; CREATE TABLE lifecycle.probe (id INT, value BIGINT) DUPLICATE KEY(id) DISTRIBUTED BY HASH(id) BUCKETS 3 PROPERTIES("replication_num"="3"); INSERT INTO lifecycle.probe VALUES (1,101),(2,202); CREATE VIEW lifecycle.probe_view AS SELECT * FROM lifecycle.probe;')
    wait_fixture_replicas()
    tool(work,inventory,'status',source=True)
    tool(work,inventory,'prepare',flags=('--dry-run',))
    tool(work,inventory,'prepare')
    tool(work,inventory,'rollback')
    tool(work,inventory,'prepare')
    tool(work,inventory,'prepare')
    tool(work,inventory,'check',source=True)
    tool(work,inventory,'stop',flags=('--role','fe','--dry-run'),expected=1,reason='整批stop会失去FE多数派')
    tool(work,inventory,'stop',flags=('--role','fe'),expected=1,reason='整批stop会失去FE多数派') # Full-batch quorum refusal before first stop.
    tool(work,inventory,'restart',flags=('--node','fe2'))
    tool(work,inventory,'stop',flags=('--node','be2'))
    tool(work,inventory,'start',flags=('--node','be2'))
    tool(work,inventory,'start',flags=('--node','be2'))
    tool(work,inventory,'restart',flags=('--role','be'),source=True)
    # Competing controller must fail before taking the service down.
    held=subprocess.Popen(SSH+['root@'+HOSTS[1],"flock -n /run/lock/starcli-maintenance-be.lock sh -c 'echo READY; cat >/dev/null'"],stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    try:
        ready,_,_=select.select([held.stdout],[],[],15)
        if not ready or held.stdout.readline().strip()!=b'READY':raise RuntimeError('lock injection failed')
        tool(work,inventory,'stop',flags=('--node','be2'),expected=1,reason='远程维护锁被占用或不可达')
    finally:
        held.stdin.close();held.wait(timeout=15)
    # Mismatched PID refuses any signal, then recovery preserves SQL data.
    original_pid=remote(HOSTS[1],'cat '+REMOTE+'/starrocks/be/bin/be.pid').stdout.strip()
    remote(HOSTS[1],'printf 1 >'+REMOTE+'/starrocks/be/bin/be.pid')
    try:tool(work,inventory,'stop',flags=('--node','be2'),expected=1,reason='PID文件与systemd MainPID不一致')
    finally:remote(HOSTS[1],'printf '+original_pid+' >'+REMOTE+'/starrocks/be/bin/be.pid')
    tool(work,inventory,'recover')
    # A frozen BE models a delayed graceful exit. CLI budget must never kill it.
    remote(HOSTS[1],'kill -STOP '+original_pid)
    try:
        tool(work,inventory,'stop',flags=('--node','be2','--stop-mode','offline','--wait-timeout','1'),expected=1,reason='等待超时，未强杀/未继续下一节点')
        remote(HOSTS[1],'kill -0 '+original_pid)
        tool(work,inventory,'recover',expected=1,reason='服务仍在过渡状态')
    finally:remote(HOSTS[1],'kill -CONT '+original_pid)
    for _ in range(60):
        if remote(HOSTS[1],'test ! -d /proc/'+original_pid,check=False).returncode==0:break
        time.sleep(1)
    else:raise RuntimeError('delayed BE did not finish graceful exit')
    tool(work,inventory,'recover')
    tool(work,inventory,'start',flags=('--node','be2'))
    verify_business(sql('SELECT SUM(value) FROM lifecycle.probe;'))
    emit('STARCLI_MAINTENANCE_FAILURE_RECOVERY_PASS lock=1 pid=1 timeout=1 original_pid_preserved=1 data=303')

    change=work/'change.json';change.write_text(json.dumps({'common':{'fe':{'audit_log_delete_age':'3d','audit_log_enable_compress':True}},'nodes':{'fe2':{'JAVA_OPTS':'-Xmx1024m -Xms512m -XX:+UseG1GC'}}}))
    tool(work,inventory,'configure',flags=('--change-file',str(change),'--dry-run'))
    tool(work,inventory,'configure',flags=('--change-file',str(change)))
    tool(work,inventory,'check',expected=1,reason='runtime-vs-file') # Persisted files changed; old runtime must be reported.
    tool(work,inventory,'restart',flags=('--role','fe'))
    tool(work,inventory,'check')
    verify_business(sql('SELECT SUM(value) FROM lifecycle.probe;'))
    original_conf=remote(HOSTS[1],'cat '+REMOTE+'/starrocks/fe/conf/fe.conf').stdout
    remote(HOSTS[1],"printf '\n# external-maintenance-change\n' >>"+REMOTE+'/starrocks/fe/conf/fe.conf')
    try:tool(work,inventory,'rollback',expected=1,reason='配置出现第三方修改')
    finally:remote(HOSTS[1],'cat >'+REMOTE+'/starrocks/fe/conf/fe.conf',data=original_conf)
    tool(work,inventory,'rollback')
    tool(work,inventory,'restart',flags=('--role','fe'))
    tool(work,inventory,'check')
    dynamic=work/'dynamic.json';dynamic.write_text(json.dumps({'scope':'fe-cluster','common':{'fe':{'qe_slow_log_ms':'7000'}}}))
    tool(work,inventory,'reload',flags=('--reload-file',str(dynamic),'--dry-run'))
    tool(work,inventory,'reload',flags=('--reload-file',str(dynamic)))
    for host in HOSTS:
        readback=sql('ADMIN SHOW FRONTEND CONFIG LIKE "qe_slow_log_ms";',host=host)
        emit('STARCLI_FIXTURE_FE_CONFIG_SQL host='+host+'\n'+readback)
        verify_fixture_config(readback,'qe_slow_log_ms',7000,fields=('Key','Value'))
    bad=work/'static.json';bad.write_text(json.dumps({'scope':'fe-cluster','common':{'fe':{'audit_log_delete_age':'1d'}}}))
    tool(work,inventory,'reload',flags=('--reload-file',str(bad)),expected=1,reason='参数不可在线修改')
    tool(work,inventory,'recover')
    tool(work,inventory,'restart',flags=('--node','fe2'),expected=1,reason='启动后配置一致性未通过')
    tool(work,inventory,'check',expected=1,reason='qe_slow_log_ms')
    tool(work,inventory,'recover')
    emit('STARCLI_MAINTENANCE_RUNTIME_DRIFT_PASS key=qe_slow_log_ms restarted_fe=fe2')
    # True offline full stop/start, with the original metadata and SQL data.
    tool(work,inventory,'stop',flags=('--stop-mode','offline'))
    tool(work,inventory,'start',flags=('--stop-mode','offline'))
    tool(work,inventory,'check')
    verify_business(sql('SELECT SUM(value) FROM lifecycle.probe;'))
    emit('STARCLI_MAINTENANCE_CLUSTER_PASS fe=3 be=3 source=1 frozen=1 static=1 dynamic=1 rollback=1 data=303')


def verify_image_readback(pins):
    """Use the current official readback for the registry unreachable from this lab."""
    import datetime
    import re
    import zipfile
    proof=json.loads((ROOT/'tests/evidence/tools-starcli-maintenance-images-20261213.json').read_text())
    if (proof.get('rc')!=0 or proof.get('result')!='pass' or proof.get('mode')!='readback'
            or proof.get('mutation')!='none' or proof.get('images')!=pins):
        raise ValueError('image readback identity or pins invalid')
    for name,digest in {**proof['inputs'],**proof['files']}.items():
        path=(ROOT/name).resolve()
        if not path.is_relative_to(ROOT.resolve()) or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
            raise ValueError('image readback input/raw changed')
    raw=ROOT/'logs/starcli-maintenance-20261213-images-readback'
    run=json.loads((raw/'run.json').read_text())
    age=datetime.datetime.now(datetime.timezone.utc)-datetime.datetime.fromisoformat(run['updated_at'].replace('Z','+00:00'))
    if (run['id']!=proof['run_id'] or run['head_sha']!=proof['head'] or run['head_branch']!=proof['tag']
            or run['conclusion']!='success' or not 0<=age.total_seconds()<=7*86400):
        raise ValueError('image readback run stale or mismatched')
    jobs=json.loads((raw/'jobs.json').read_text())['jobs']
    if {x['name']:x['conclusion'] for x in jobs}!={'plan':'success','complete':'success','prepare':'skipped','release':'skipped'}:
        raise ValueError('image readback jobs invalid')
    with zipfile.ZipFile(raw/'actions-logs.zip') as archive:
        plan=archive.read('plan/11_Finalize release plan.txt').decode()
        complete=archive.read('complete/2_Confirm requested scope.txt').decode()
    for key,pin in pins.items():
        if not re.search(r'Z DUAL_REGISTRY_VERIFY_PASS image=\S+/'+re.escape(pin['fallback'].split('/',1)[1])+r' digest='+re.escape(pin['digest'])+r'\s',plan):
            raise ValueError('image dual registry actual step missing: '+key)
    if 'Z IMAGE_PLAN_PASS mode=readback items=0 shards=0' not in plan or 'Z IMAGE_RELEASE_PASS mode=readback count=2' not in complete:
        raise ValueError('image readback actual scope missing')
    emit('STARCLI_FIXTURE_OFFICIAL_READBACK_PASS run='+str(proof['run_id'])+' images=2')


def fixture_images():
    """Reuse fixed published fixtures; authenticate in memory and inspect both registry indexes."""
    import re
    fields={}
    for line in (Path.home()/'.hub.talkedu.cn').read_text().splitlines():
        match=re.match(r'\s*(user|password)\s*[:=]\s*(.*?)\s*$',line)
        if match: fields[match[1]]=match[2].strip('\"\'')
    if set(fields)!={'user','password'}: raise ValueError('registry credential entry invalid')
    pins={key:json.loads((ROOT/'tests/evidence'/('starrocks-compose-image-'+key+'.json')).read_text())['image'] for key in ('rustfs','aws-cli')}
    verify_image_readback(pins)
    code=r'''
import base64,http.client,json,re,socket,sys,urllib.request,urllib.parse
payload=json.load(sys.stdin)
creds=payload['creds']
accept='application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json'
def read_registry(host,repo,tag,private):
 url='https://'+host+'/v2/'+repo+'/manifests/'+tag
 headers={'Accept':accept}
 try:
  response=urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=20)
 except urllib.error.HTTPError as e:
  if e.code!=401:raise
  challenge=e.headers.get('WWW-Authenticate','')
  if not challenge.lower().startswith('bearer '):raise ValueError('unsupported registry challenge')
  values=dict(re.findall(r'(\w+)="([^"]*)"',challenge))
  realm=values['realm']
  if urllib.parse.urlparse(realm).hostname not in ('hub.talkedu.cn','auth.docker.io'):raise ValueError('foreign auth realm')
  query=urllib.parse.urlencode({k:values[k] for k in ('service','scope') if k in values})
  auth={}
  if private:auth['Authorization']='Basic '+base64.b64encode((creds['user']+':'+creds['password']).encode()).decode()
  with urllib.request.urlopen(urllib.request.Request(realm+'?'+query,headers=auth),timeout=20) as r: token=json.load(r)
  headers['Authorization']='Bearer '+(token.get('token') or token['access_token'])
  response=urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=20)
 with response:
  digest=response.headers['Docker-Content-Digest'];data=json.load(response)
 platforms={(x.get('platform',{}).get('os'),x.get('platform',{}).get('architecture')) for x in data.get('manifests',[])}
 if not {('linux','amd64'),('linux','arm64')}<=platforms:raise ValueError('missing dual architecture')
 return digest
class DockerConnection(http.client.HTTPConnection):
 def connect(self):
  self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);self.sock.settimeout(600);self.sock.connect('/var/run/docker.sock')
for key,pin in payload['pins'].items():
 repo,tag=pin['primary'].split('/',1)[1].rsplit(':',1)
 primary=read_registry('hub.talkedu.cn',repo,tag,True)
 if primary!=pin['digest']:raise ValueError('fixture tag digest changed')
 print('STARCLI_FIXTURE_MANIFEST_PASS '+key+' '+primary,flush=True)
 ref=pin['primary'].rsplit(':',1)[0]+'@'+primary
 auth=base64.b64encode(json.dumps({'username':creds['user'],'password':creds['password'],'serveraddress':'hub.talkedu.cn'}).encode()).decode()
 conn=DockerConnection('localhost',timeout=600)
 conn.request('POST','/images/create?'+urllib.parse.urlencode({'fromImage':ref}),headers={'X-Registry-Auth':auth})
 response=conn.getresponse()
 if response.status!=200:raise ValueError('Docker pull HTTP '+str(response.status))
 for line in response:
  record=json.loads(line)
  if 'error' in record:raise ValueError('Docker pull failed for '+key)
 conn.close()
 print('STARCLI_FIXTURE_PULL_PASS '+key+' '+primary,flush=True)
'''
    r=remote(CN_HOST,'python3 -c '+shlex.quote(code),data=json.dumps({'creds':fields,'pins':pins}),timeout=900,check=False)
    emit(r.stdout)
    if r.returncode:raise RuntimeError('fixture registry/pull precondition failed '+r.stderr[-1500:])
    return pins


def cn(work):
    emit('STARCLI_MAINTENANCE_STAGE cn-setup')
    pins=fixture_images()
    fixture(CN_HOST)
    image=lambda name:pins[name]['primary'].rsplit(':',1)[0]+'@'+pins[name]['digest']
    remote(CN_HOST,'install -d '+REMOTE+'/s3-data '+REMOTE+'/s3-logs; chown 10001:10001 '+REMOTE+'/s3-data '+REMOTE+'/s3-logs')
    remote(CN_HOST,'docker run -d --name starcli-maintenance-s3 --label starcli.fixture=maintenance-v1 --memory 1g '
        '--user 10001:10001 -p '+CN_HOST+':19000:9000 '
        '-e RUSTFS_VOLUMES=/data -e RUSTFS_ADDRESS=0.0.0.0:9000 -e RUSTFS_CONSOLE_ENABLE=false '
        '-e RUSTFS_ACCESS_KEY=starcli-fixture -e RUSTFS_SECRET_KEY=starcli-fixture-only-secret '
        '-e RUSTFS_OBS_LOG_DIRECTORY=/logs '
        '-v '+REMOTE+'/s3-data:/data -v '+REMOTE+'/s3-logs:/logs '+image('rustfs'))
    for _ in range(60):
        r=remote(CN_HOST,'curl -fsS http://'+CN_HOST+':19000/health',check=False)
        if r.returncode==0:break
        time.sleep(2)
    else: raise RuntimeError('RustFS health timeout')
    aws=('docker run --rm --network host -e AWS_ACCESS_KEY_ID=starcli-fixture '
         '-e AWS_SECRET_ACCESS_KEY=starcli-fixture-only-secret -e AWS_DEFAULT_REGION=us-east-1 '
         '-e AWS_EC2_METADATA_DISABLED=true '+image('aws-cli')+' --endpoint-url http://'+CN_HOST+':19000 ')
    remote(CN_HOST,aws+'s3 mb s3://starcli-maintenance',timeout=60)
    deploy(CN_HOST,'fe',{'run_mode':'shared_data','cloud_native_meta_port':'19090','enable_load_volume_from_conf':False},first=CN_HOST)
    sql("SET PASSWORD = PASSWORD('"+PASSWORD+"');",host=CN_HOST,password='')
    deploy(CN_HOST,'cn',first=CN_HOST)
    props="'enabled'='true','aws.s3.endpoint'='http://"+CN_HOST+":19000','aws.s3.region'='us-east-1','aws.s3.access_key'='starcli-fixture','aws.s3.secret_key'='starcli-fixture-only-secret','aws.s3.enable_path_style_access'='true','aws.s3.enable_ssl'='false','aws.s3.use_instance_profile'='false','aws.s3.use_aws_sdk_default_behavior'='false'"
    sql("CREATE STORAGE VOLUME maintenance_s3 TYPE=S3 LOCATIONS=('s3://starcli-maintenance') PROPERTIES("+props+"); SET maintenance_s3 AS DEFAULT STORAGE VOLUME; CREATE DATABASE lifecycle; CREATE TABLE lifecycle.probe (id INT, value BIGINT) DUPLICATE KEY(id) DISTRIBUTED BY HASH(id) BUCKETS 1; INSERT INTO lifecycle.probe VALUES (1,303);",host=CN_HOST)
    inventory=dict(cluster_name='maintenance-cn-live',state_dir=str(work/'cn-state'),root_password=PASSWORD,
        ssh_key=str(Path.home()/'.ssh/id_ed25519'),wait_timeout=180,
        nodes=[dict(id='cn-fe' if role=='fe' else 'cn-worker',host=CN_HOST,role=role,starrocks_home=REMOTE+'/starrocks') for role in ('fe','cn')])
    tool(work,inventory,'prepare')
    tool(work,inventory,'check',source=True)
    tool(work,inventory,'stop',flags=('--role','cn'),expected=1,reason='整批stop没有剩余CN')
    tool(work,inventory,'recover')
    tool(work,inventory,'stop',flags=('--role','cn','--stop-mode','offline'))
    tool(work,inventory,'stop',flags=('--role','cn','--stop-mode','offline'))
    tool(work,inventory,'start',flags=('--role','cn'),source=True)
    tool(work,inventory,'restart',flags=('--role','cn','--stop-mode','offline'))
    verify_business(sql('SELECT SUM(value) FROM lifecycle.probe;',host=CN_HOST))
    change=work/'cn-change.json';change.write_text(json.dumps({'common':{'cn':{'sys_log_roll_num':20}}}))
    tool(work,inventory,'configure',flags=('--change-file',str(change)))
    tool(work,inventory,'restart',flags=('--role','cn','--stop-mode','offline'))
    tool(work,inventory,'check')
    tool(work,inventory,'rollback')
    tool(work,inventory,'restart',flags=('--role','cn','--stop-mode','offline'))
    dynamic=work/'cn-runtime.json';dynamic.write_text(json.dumps({'scope':'node','nodes':{'cn-worker':{'scanner_thread_pool_thread_num':6}}}))
    tool(work,inventory,'reload',flags=('--reload-file',str(dynamic)))
    readback=sql("SELECT NAME, VALUE FROM information_schema.be_configs WHERE NAME='scanner_thread_pool_thread_num';",host=CN_HOST)
    emit('STARCLI_FIXTURE_CONFIG_SQL\n'+readback)
    verify_fixture_config(readback,'scanner_thread_pool_thread_num',6)
    tool(work,inventory,'rollback')
    tool(work,inventory,'restart',flags=('--stop-mode','offline'))
    verify_business(sql('SELECT SUM(value) FROM lifecycle.probe;',host=CN_HOST))
    objects=remote(CN_HOST,aws+'s3api list-objects-v2 --bucket starcli-maintenance --query "length(Contents[])" --output text').stdout.strip()
    if not objects.isdigit() or int(objects)<1:raise RuntimeError('S3 object readback empty')
    emit('STARCLI_MAINTENANCE_CN_PASS fe=1 cn=1 s3_objects='+objects+' data=303 source=1 frozen=1')


def cleanup():
    global ARCHIVE_SERVER, ARCHIVE_URL
    errors=[]
    if ARCHIVE_SERVER:
        ARCHIVE_SERVER.stdin.close()
        try: ARCHIVE_SERVER.wait(timeout=15)
        except subprocess.TimeoutExpired: ARCHIVE_SERVER.terminate();ARCHIVE_SERVER.wait(timeout=10)
        ARCHIVE_SERVER=None;ARCHIVE_URL=None
    for host in sorted(OWNED):
        # Exact ownership marker and unit path fence before any fixture cleanup.
        script='''set -e
r=/tmp/starcli-maintenance-live
test "$(cat "$r/.owner")" = starcli-maintenance-fixture-v1
if docker inspect starcli-maintenance-s3 >/dev/null 2>&1; then
 test "$(docker inspect -f '{{index .Config.Labels \"starcli.fixture\"}}' starcli-maintenance-s3)" = maintenance-v1
 docker rm -f starcli-maintenance-s3 >/dev/null
fi
for role in cn be fe; do
 u=starrocks-$role.service
 if test -f /etc/systemd/system/$u; then
  grep -Fq "WorkingDirectory=$r/starrocks" /etc/systemd/system/$u
  systemctl stop --no-block "$u" || true
  systemctl kill --kill-who=all --signal=SIGKILL "$u" || true
  rm -f /etc/systemd/system/$u
  if test -e /etc/systemd/system/$u.d/80-starcli-maintenance.conf; then
   grep -q starcli-maintenance-v1 /etc/systemd/system/$u.d/80-starcli-maintenance.conf
   rm /etc/systemd/system/$u.d/80-starcli-maintenance.conf
   rmdir /etc/systemd/system/$u.d
  fi
 fi
done
systemctl daemon-reload
if test -L /usr/local/bin/StarCli; then
 test "$(readlink /usr/local/bin/StarCli)" = "$r/StarCli"
 rm /usr/local/bin/StarCli
fi
rm -rf -- "$r"
python3 - <<'PY_CLEAN_PROTOCOL'
from pathlib import Path
import shutil
for root in (Path('/usr/bin/python3.12 '),Path('/root/python3 ')):
 if not root.exists():continue
 leaves=[p for p in root.rglob('*') if p.is_file()]
 if any(p.name!='starrocks_deploy.log' or 'starcli-maintenance.' not in str(p) for p in leaves):
  raise ValueError('unknown files in failed protocol log root')
 shutil.rmtree(root)
p=Path('/usr/local/bin/starrocks_deploy.log')
if p.exists():
 if not p.is_file() or p.stat().st_size:raise ValueError('unknown installed-directory log')
 p.unlink()
PY_CLEAN_PROTOCOL
'''
        try:
            remote(host,script,timeout=120)
            verify_clean(host)
        except Exception as exc: errors.append(host+': '+str(exc))
    for p in reversed(LEASES):
        if p.stdin: p.stdin.close()
        try: p.wait(timeout=15)
        except subprocess.TimeoutExpired: p.terminate();p.wait(timeout=10)
    LEASES.clear(); OWNED.clear()
    if errors: raise RuntimeError('scoped cleanup failed: '+';'.join(errors))
    emit('TOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance')


def evidence_inputs():
    names=['tools/starrocks/StarCli.py','tools-onefile.spec','tests/run_tools_regression.sh',
           'tests/helpers/starcli-maintenance-live.py','tests/unit/test_starcli_maintenance.py',
           'tests/evidence/tools-starcli-maintenance-images-20261213.json',
           'tests/evidence/starrocks-compose-image-rustfs.json','tests/evidence/starrocks-compose-image-aws-cli.json']
    paths=[ROOT/name for name in names]+[BINARY,ROOT/'dist/starcli-build.json']
    return {str(path.relative_to(ROOT)):hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def verify_prerequisites(stage):
    provenance=json.loads((ROOT/'dist/starcli-build.json').read_text())
    for name,digest in provenance['inputs'].items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest:raise ValueError('build input changed: '+name)
    if provenance['artifacts']['StarCli']!=hashlib.sha256(BINARY.read_bytes()).hexdigest():raise ValueError('frozen artifact changed')
    if stage=='final':
        proof=json.loads((ROOT/'tests/evidence/tools-starcli-maintenance-preflight-20261213.json').read_text())
        if proof.get('rc')!=0 or any(proof.get('inputs',{}).get(k)!=v for k,v in evidence_inputs().items()):
            raise ValueError('current preflight evidence required')
        for name,digest in proof['files'].items():
            if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest:raise ValueError('preflight raw evidence changed')
        for item in ('cluster','cn'):
            proof=json.loads((ROOT/'tests/evidence'/('tools-starcli-maintenance-'+item+'-20261213.json')).read_text())
            if proof.get('rc')!=0 or proof.get('result')!='pass' or proof['inputs']!=evidence_inputs():
                raise ValueError('final prerequisite not accepted/current: '+item)
            for name,digest in proof['files'].items():
                if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest:raise ValueError('raw prerequisite changed: '+name)
    emit('STARCLI_MAINTENANCE_PREREQUISITES_PASS stage='+stage)


def record_evidence(stage, directory):
    directory=Path(directory).resolve()
    log=(directory/(stage+'.log')).read_text()
    marker='STARCLI_MAINTENANCE_'+stage.upper()+'_PASS'
    if marker not in log or 'TOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance' not in log:
        raise ValueError('live success/cleanup markers missing')
    for suffix in ('exit','finalized'):
        if (directory/('kubeauto-starcli-maintenance-'+stage+'.'+suffix)).read_text().strip()!='0':
            raise ValueError('durable rc refused')
    names=[directory/(stage+'.log')]+list(directory.glob('*.exit'))+list(directory.glob('*.finalized'))
    names += [p for p in (directory/'controller-state').rglob('*') if p.is_file()]
    proof=dict(tool='StarCli',date='2026-12-13',result='pass',rc=0,stage=stage,
        command='bash tests/run_tools_regression.sh --star-maintenance-live '+stage,
        inputs=evidence_inputs(),files={str(x.relative_to(ROOT)):hashlib.sha256(x.read_bytes()).hexdigest() for x in names},
        official='StarRocks 3.5.14 official stop scripts, StarRocksFE.java, ConfigBase.java, BeConfigsSystemTable.java; systemd.service and systemd.kill',
        boundary='real isolated StarRocks 3.5.14 amd64; own CLI source and Rocky8 frozen; existing accepted deployment/log evidence reused; no production operations')
    (ROOT/'tests/evidence'/('tools-starcli-maintenance-'+stage+'-20261213.json')).write_text(json.dumps(proof,indent=2,ensure_ascii=False)+'\n')
    emit('STARCLI_MAINTENANCE_EVIDENCE_PASS stage='+stage)


def diagnostics():
    try:emit('STARCLI_FIXTURE_SQL_DIAGNOSTICS\n'+sql('SHOW FRONTENDS; SHOW BACKENDS; SHOW COMPUTE NODES;'))
    except Exception as exc:emit('STARCLI_FIXTURE_SQL_DIAGNOSTICS_UNAVAILABLE '+type(exc).__name__)
    for query in ("SHOW PROC '/statistic';", 'SHOW DATABASES;', 'SHOW FULL TABLES FROM lifecycle;', 'SHOW PARTITIONS FROM lifecycle.probe;'):
        try:emit('STARCLI_FIXTURE_GUARD_DIAGNOSTICS '+query+'\n'+sql(query))
        except Exception as exc:emit('STARCLI_FIXTURE_GUARD_DIAGNOSTICS_FAILED '+query+' '+str(exc))
    try:
        rows=list(csv.DictReader(sql('SHOW TABLES FROM _statistics_;').splitlines(),delimiter='\t'))
        for row in rows:
            name=next(iter(row.values()))
            if name.replace('_','').isalnum():
                emit('STARCLI_FIXTURE_STATISTICS_PARTITIONS '+name+'\n'+sql('SHOW PARTITIONS FROM _statistics_.`'+name+'`;'))
                emit('STARCLI_FIXTURE_STATISTICS_REPLICAS '+name+'\n'+sql('ADMIN SHOW REPLICA STATUS FROM _statistics_.`'+name+'` WHERE STATUS != "OK";'))
    except Exception as exc:emit('STARCLI_FIXTURE_STATISTICS_DIAGNOSTICS_FAILED '+str(exc))
    for host in sorted(OWNED):
        command='for role in fe be cn; do systemctl show starrocks-$role.service -p ActiveState -p SubState -p MainPID; journalctl -u starrocks-$role.service -n 15 --no-pager; done; df -h /tmp; free -m'
        try:
            result=remote(host,command,check=False,timeout=30)
            emit('STARCLI_FIXTURE_DIAGNOSTICS host='+host+'\n'+result.stdout[-7000:])
        except Exception as exc:emit('STARCLI_FIXTURE_DIAGNOSTICS_UNAVAILABLE '+host+' '+type(exc).__name__)


def main():
    if len(sys.argv)>1 and sys.argv[1]=='record':
        record_evidence(sys.argv[2],sys.argv[3]);return
    stage=sys.argv[1] if len(sys.argv)>1 else 'final'
    if stage not in ('cluster','cn','final'): raise SystemExit('invalid stage')
    if not BINARY.is_file() or not os.access(BINARY,os.X_OK): raise SystemExit('build current StarCli first')
    verify_prerequisites(stage)
    def interrupt(signum,frame):
        CANCELLED.set();raise KeyboardInterrupt()
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,interrupt)
    starting_inputs=evidence_inputs()
    with tempfile.TemporaryDirectory(prefix='starcli-maintenance-acceptance-') as directory:
        work=Path(directory)
        try:
            acquire_leases(HOSTS if stage != 'cn' else (CN_HOST,))
            if stage in ('cluster','final'): cluster(work)
            if stage=='final':
                cleanup();acquire_leases((CN_HOST,))
            if stage in ('cn','final'): cn(work)
        except BaseException:
            CANCELLED.clear();diagnostics();raise
        finally:
            CANCELLED.clear()
            destination=os.environ.get('STARCLI_MAINTENANCE_EVIDENCE_DIR')
            if destination:
                target=Path(destination)/'controller-state'
                shutil.copytree(work,target,dirs_exist_ok=True)
                target.chmod(0o700)
            cleanup()
    if evidence_inputs()!=starting_inputs:raise RuntimeError('maintenance execution inputs changed during run')
    if stage=='final': emit('STARCLI_MAINTENANCE_FINAL_PASS')


if __name__=='__main__': main()
