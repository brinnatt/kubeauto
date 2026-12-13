#!/usr/bin/env python3
"""Leased, isolated Kafka 4.3.1 maintenance qualification and final regression."""
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import select
import shlex
import signal
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
HOSTS=('192.168.47.137','192.168.47.131','192.168.47.132')
CONTROL=HOSTS[0]
STATIC_CHANGE={'queued.max.requests':700,'auto.create.topics.enable':False,
               'socket.request.max.bytes':104857601,'log.retention.hours':169}
DYNAMIC_CHANGE={'num.io.threads':4,'num.network.threads':2,'background.threads':5,
                'min.insync.replicas':2,'message.max.bytes':1048600,
                'log.segment.bytes':268435456,'log.retention.ms':604800000,
                'log.retention.bytes':-1}
REMOTE='/tmp/kafka-maintenance-live'
SSH=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10']
LEASES=[];OWNED=set();UNITS={};AUTHORIZED={};PUBLIC_KEY=None
BINARY=ROOT/'dist/KafkaCli-rocky8'
EVIDENCE=Path(os.environ.get('KAFKA_MAINTENANCE_EVIDENCE_DIR',str(ROOT/'logs/kafka-maintenance-20261213')))


def emit(s):print(s,flush=True)


def run(argv,*,data=None,timeout=180,check=True):
    started=time.monotonic()
    p=subprocess.Popen(argv,stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,start_new_session=True)
    try:
        first=True
        while True:
            budget=timeout-(time.monotonic()-started)
            if budget<=0:raise subprocess.TimeoutExpired(argv,timeout)
            try:out,err=p.communicate(input=data if first else None,timeout=min(20,budget));break
            except subprocess.TimeoutExpired:
                first=False;emit('KAFKA_MAINTENANCE_HEARTBEAT command='+Path(argv[0]).name+' elapsed='+str(int(time.monotonic()-started)))
    except BaseException:
        os.killpg(p.pid,signal.SIGTERM)
        try:p.communicate(timeout=5)
        except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.communicate()
        raise
    r=subprocess.CompletedProcess(argv,p.returncode,out,err)
    if check and r.returncode:raise ValueError('fixture command failed rc='+str(r.returncode)+' '+r.stderr[-2000:]+' '+r.stdout[-2000:])
    return r


def remote(host,command,**kw):
    if host not in HOSTS:raise ValueError('unauthorized fixture host')
    return run(SSH+['root@'+host,command],**kw)


def upload(host,path,value,mode='0600'):
    remote(host,'umask 077; cat > '+shlex.quote(path)+'; chmod '+mode+' '+shlex.quote(path),data=value if isinstance(value,str) else json.dumps(value))


def acquire_leases():
    for host in HOSTS:
        command=('flock -n /run/lock/kubeauto-core-pool.lock flock -n /var/lock/kubeauto-redis-core-pool.lock '
                 'flock -n /var/lock/kubeauto-ceph-compute.lock flock -n /run/lock/kubeauto-large-pool.lock '
                 "sh -c 'echo KAFKA_FIXTURE_LEASE_READY; cat >/dev/null'")
        proc=subprocess.Popen(SSH+['root@'+host,command],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        LEASES.append(proc)
        ready,_,_=select.select([proc.stdout],[],[],20)
        if not ready or proc.stdout.readline().strip()!=b'KAFKA_FIXTURE_LEASE_READY':raise ValueError('lease refused '+host)
        emit('KAFKA_MAINTENANCE_STAGE leased '+host)


def verify_clean(host):
    remote(host,'test ! -e '+REMOTE+"; test -z \"$(find /etc/systemd/system -maxdepth 1 -name 'kafkacli-maintenance-*' -print -quit)\"; ! pgrep -af '[k]afka.Kafka.*kafka-maintenance-live'")


def inventory_only():
    for host in HOSTS:
        r=remote(host,"hostname; cat /etc/os-release | head -n 3; uname -m; free -m; df -Pm /tmp; python3 --version; python3.12 --version; python3 -c 'import subprocess; subprocess.run([\"true\"],capture_output=True,text=True)' || true; java -version 2>&1 || true; test ! -e "+REMOTE+"; ls -la /root/.ssh; ls -l /var/cache/kubeauto-tools/kafka_2.13-4.3.1.tgz /root/.ssh/id_ed25519 /root/.ssh/id_rsa 2>/dev/null || true; systemctl list-units 'kafka*' --no-pager --all",check=False)
        emit('KAFKA_MAINTENANCE_INVENTORY '+host+'\n'+r.stdout+r.stderr)


def prepare():
    acquire_leases()
    for host in HOSTS:verify_clean(host)
    if not BINARY.is_file():raise ValueError('frozen artifact missing')
    for host in HOSTS:
        remote(host,'mkdir -m 0700 '+REMOTE);OWNED.add(host);UNITS[host]=[]
    # Reuse the existing checksum-pinned fixture loader; no new image dependency.
    helper=ROOT/'tests/helpers/kafka-fixture-prepare.py'
    upload(CONTROL,REMOTE+'/fixture.py',helper.read_text())
    code="import importlib.util,pathlib; s=importlib.util.spec_from_file_location('fixture','"+REMOTE+"/fixture.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m);p=pathlib.Path('/var/cache/kubeauto-tools')/m.ARCHIVE;m.download(p,m.SOURCES,m.SHA512);print(m.sha512(p))"
    remote(CONTROL,'python3 -c '+shlex.quote(code),timeout=300)
    cache='/var/cache/kubeauto-tools/kafka_2.13-4.3.1.tgz'
    archive=EVIDENCE/'fixture.tgz'
    run(['scp','-q','-o','BatchMode=yes','root@'+CONTROL+':'+cache,str(archive)],timeout=180)
    spec=importlib.util.spec_from_file_location('kafka_fixture',helper);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    if m.sha512(archive)!=m.SHA512:raise ValueError('fixture cache checksum mismatch')
    try:
        for host in HOSTS:
            run(['scp','-q','-o','BatchMode=yes',str(archive),str(BINARY),'root@'+host+':'+REMOTE+'/'],timeout=240)
            upload(host,REMOTE+'/fixture.py',helper.read_text())
            code="import importlib.util,pathlib;s=importlib.util.spec_from_file_location('f','"+REMOTE+"/fixture.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m);a=pathlib.Path('"+REMOTE+"/fixture.tgz');assert m.sha512(a)==m.SHA512;m.unpack(a,pathlib.Path('"+REMOTE+"/kafka'));a.unlink()"
            # scp preserves the local leaf name fixture.tgz.
            remote(host,'python3 -c '+shlex.quote(code)+'; chmod 0755 '+REMOTE+'/KafkaCli-rocky8; java -version',timeout=180)
    finally:archive.unlink(missing_ok=True)
    prepare_ssh()
    upload(CONTROL,REMOTE+'/KafkaCli.py',(ROOT/'tools/kafka/KafkaCli.py').read_text())
    remote(CONTROL,'python3.12 --version; test -f '+REMOTE+'/id_ed25519')
    for host in HOSTS:
        remote(CONTROL,'ssh -i '+REMOTE+'/id_ed25519 -o UserKnownHostsFile='+REMOTE+'/known_hosts -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 root@'+host+' true')
    emit('KAFKA_MAINTENANCE_STAGE fixtures-ready version=4.3.1')



def prepare_ssh():
    global PUBLIC_KEY
    known=[]
    for host in HOSTS:
        result=run(['ssh-keygen','-F',host,'-f',str(Path.home()/'.ssh/known_hosts')])
        rows=[line for line in result.stdout.splitlines() if line and not line.startswith('#')]
        if not rows:raise ValueError('verified host key missing '+host)
        known.extend(rows)
    upload(CONTROL,REMOTE+'/known_hosts','\n'.join(known)+'\n')
    remote(CONTROL,"ssh-keygen -q -t ed25519 -N '' -C kafkacli-maintenance-fixture -f "+REMOTE+'/id_ed25519')
    PUBLIC_KEY=remote(CONTROL,'cat '+REMOTE+'/id_ed25519.pub').stdout.strip()
    for host in HOSTS:
        # Record ownership before append: cleanup also covers interrupted writes.
        AUTHORIZED[host]=remote(host,'cat /root/.ssh/authorized_keys').stdout
        remote(host,"umask 077; cat >> /root/.ssh/authorized_keys",data='\n'+PUBLIC_KEY+'\n')


def cli(flags,*,source=False,expect=0,label='operation',timeout=900):
    entry=['python3.12',REMOTE+'/KafkaCli.py'] if source else [REMOTE+'/KafkaCli-rocky8']
    command='env KAFKA_LOG_DIR='+REMOTE+'/logs KUBEAUTO_LOG_DIR='+REMOTE+'/logs KAFKA_CLI_TIMEOUT=60 '+shlex.join(entry+list(map(str,flags)))
    emit('KAFKA_MAINTENANCE_CLI '+label+' mode='+('source' if source else 'frozen'))
    r=remote(CONTROL,command,timeout=timeout,check=False)
    (EVIDENCE/(label+'.log')).write_text(r.stdout+r.stderr)
    if (expect==0 and r.returncode!=0) or (expect!=0 and r.returncode==0):raise ValueError('product '+label+' rc='+str(r.returncode)+' '+r.stdout[-2000:]+r.stderr[-2000:])
    emit('KAFKA_MAINTENANCE_CLI_RESULT '+label+' rc='+str(r.returncode))
    return r.stdout+r.stderr


def maintain(inv,action,*,flags=(),source=False,expect=0,label=None):
    return cli(['--maintenance',action,'--maintenance-inventory',REMOTE+'/'+inv+'.json','--maintenance-timeout','90',*flags],source=source,expect=expect,label=label or inv+'-'+action)


def cluster_inventory(cid,standalone=False):
    nodes=[]
    for i,host in enumerate(HOSTS if not standalone else HOSTS[:1],1):
        for role,node_id,name,config in ([('standalone',11,'single','server-standalone.properties')] if standalone else [('controller',i,'c'+str(i),'controller-'+str(i)+'.properties'),('broker',i+3,'b'+str(i),'server-broker-'+str(i+3)+'.properties')]):
            nodes.append(dict(name=name,host=host,role=role,node_id=node_id,kafka_home=REMOTE+'/kafka',config=REMOTE+'/kafka/config/'+config,service='kafkacli-maintenance-'+name))
    return dict(schema=1,cluster_id=cid,client_home=REMOTE+'/kafka',bootstrap_server=(CONTROL+':29092' if standalone else ','.join(h+':19092' for h in HOSTS)),
                state_dir=REMOTE+'/state',ssh=dict(user='root',key=REMOTE+'/id_ed25519',known_hosts=REMOTE+'/known_hosts',port=22),nodes=nodes)


def deployment_flags(n,cid,quorum,directories,standalone=False):
    host=n['host'];role=n['role'];port='29092' if standalone else ('19093' if role=='controller' else '19092')
    root=REMOTE+'/data-'+n['name']
    flags=['--deploy',role,'--kafka-home',REMOTE+'/kafka','--no-systemd','--user','root','--group','root',
           '--node-id',str(n['node_id']),'--cluster-id',cid,'--log-dirs',root,'--advertised-host',host]
    if role=='controller':flags+=['--controller-quorum-bootstrap-servers',quorum,'--metadata-log-dir',root+'-metadata','--controller-scope','cluster','--controller-listen-host','0.0.0.0','--controller-listen-port',port,'--initial-controllers',','.join(str(i)+'@'+h+':19093:'+directories[i-1] for i,h in enumerate(HOSTS,1))]
    elif role=='broker':flags+=['--controller-quorum-bootstrap-servers',quorum,'--broker-listen-host','0.0.0.0','--broker-listen-port',port,'--extra-properties',json.dumps({'offsets.topic.replication.factor':3,'transaction.state.log.replication.factor':3,'transaction.state.log.min.isr':2,'min.insync.replicas':2})]
    else:flags+=['--listeners','PLAINTEXT://'+host+':29092,CONTROLLER://'+host+':29093','--extra-properties',json.dumps({'advertised.listeners':'PLAINTEXT://'+host+':29092','controller.quorum.bootstrap.servers':host+':29093'})]
    return flags


def fixture_deploy(standalone=False,probe_only=False):
    cid=remote(CONTROL,REMOTE+'/kafka/bin/kafka-storage.sh random-uuid').stdout.strip()
    inv=cluster_inventory(cid,standalone);kind='single' if standalone else 'cluster'
    upload(CONTROL,REMOTE+'/'+kind+'.json',inv)
    quorum=','.join(h+':19093' for h in HOSTS)
    directories=[remote(CONTROL,REMOTE+'/kafka/bin/kafka-storage.sh random-uuid').stdout.strip() for h in HOSTS] if not standalone else []
    for n in inv['nodes']:
        host=n['host'];role=n['role'];port='29092' if standalone else ('19093' if role=='controller' else '19092')
        root=REMOTE+'/data-'+n['name']
        flags=deployment_flags(n,cid,quorum,directories,standalone)
        command='env KAFKA_LOG_DIR='+REMOTE+'/logs '+shlex.join([REMOTE+'/KafkaCli-rocky8']+flags)
        r=remote(host,command,timeout=180);(EVIDENCE/(kind+'-deploy-'+n['name']+'.log')).write_text(r.stdout+r.stderr)
        unit=n['service']+'.service';UNITS[host].append(unit)
        content='''[Unit]
Description=Isolated Kafka maintenance fixture
After=network-online.target
[Service]
Type=simple
User=root
Environment="KAFKA_HEAP_OPTS=-Xms192m -Xmx256m"
ExecStart={home}/bin/kafka-server-start.sh {config}
Restart=on-failure
SuccessExitStatus=0 143
TimeoutStopSec=120
KillMode=mixed
KillSignal=SIGTERM
[Install]
WantedBy=multi-user.target
'''.format(home=REMOTE+'/kafka',config=n['config'])
        upload(host,'/etc/systemd/system/'+unit,content,mode='0644');remote(host,'systemctl daemon-reload')
    diagnostic_result=remote(CONTROL,'systemctl show '+inv['nodes'][0]['service']+' --property=LoadState,ActiveState,SubState,MainPID,ExecStart,Restart,SuccessExitStatus,NeedDaemonReload; busctl call org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager GetUnit s '+inv['nodes'][0]['service']+'.service; systemctl cat '+inv['nodes'][0]['service']+'; systemctl --version',check=False)
    diagnostic=diagnostic_result.stdout+diagnostic_result.stderr
    (EVIDENCE/(kind+'-systemd-properties.log')).write_text(diagnostic)
    if probe_only:return inv
    maintain(kind,'start',label=kind+'-start')
    return inv


def business(inv,tag):
    args=['--kafka-home',REMOTE+'/kafka','--bootstrap-server',inv['bootstrap_server']]
    topic='maintenance_'+('single' if len(inv['nodes'])==1 else 'cluster')
    rf='1' if len(inv['nodes'])==1 else '3'
    cli(args+['--topic-create','--topic',topic,'--partitions','3','--replication-factor',rf],label=tag+'-topic')
    values=['kafka-maintenance-'+tag+'-'+str(i) for i in range(3)]
    upload(CONTROL,REMOTE+'/messages.txt','\n'.join(values)+'\n')
    cli(args+['--produce','--topic',topic,'--input-file',REMOTE+'/messages.txt'],label=tag+'-produce')
    out=cli(args+['--consume','--topic',topic,'--consumer-group','maintenance-'+tag,'--max-messages','3'],label=tag+'-consume')
    # A fresh topic per phase avoids consuming a stale message as new evidence.
    if any(out.count(v)!=1 for v in values):raise ValueError('message ledger mismatch '+tag)
    cli(args+['--topic-delete','--topic',topic],label=tag+'-topic-delete')
    emit('KAFKA_MAINTENANCE_LEDGER_PASS tag='+tag+' confirmed=3 consumed=3')



def seed_ledger(inv):
    args=['--kafka-home',REMOTE+'/kafka','--bootstrap-server',inv['bootstrap_server']]
    cli(args+['--topic-create','--topic','maintenance_ledger','--partitions','3','--replication-factor','1' if len(inv['nodes'])==1 else '3'],label=('single' if len(inv['nodes'])==1 else 'cluster')+'-ledger-topic')
    upload(CONTROL,REMOTE+'/ledger.txt','\n'.join('confirmed-record-'+str(i) for i in range(9))+'\n')
    cli(args+['--produce','--topic','maintenance_ledger','--input-file',REMOTE+'/ledger.txt'],label=('single' if len(inv['nodes'])==1 else 'cluster')+'-ledger-produce')


def verify_ledger(inv,tag):
    args=['--kafka-home',REMOTE+'/kafka','--bootstrap-server',inv['bootstrap_server']]
    out=cli(args+['--consume','--topic','maintenance_ledger','--consumer-group','ledger-'+tag,'--max-messages','9'],label=tag+'-retained-ledger')
    if any(out.count('confirmed-record-'+str(i))!=1 for i in range(9)):raise ValueError('retained confirmed message mismatch '+tag)
    emit('KAFKA_MAINTENANCE_RETAINED_LEDGER_PASS tag='+tag+' confirmed_before=9 consumed_after=9')


def transaction(output):
    lines=[line.split(' ',1)[1].strip() for line in output.splitlines() if line.startswith('KAFKA_MAINTENANCE_TRANSACTION ')]
    if len(lines)!=1:raise ValueError('transaction marker missing')
    return lines[0]


def changes(name,value):
    path=REMOTE+'/'+name+'.json';upload(CONTROL,path,value);return ['--maintenance-change-file',path]


def readback_config(inv,key,expected):
    for n in inv['nodes']:
        if n['role'] not in ('broker','standalone'):continue
        code='import pathlib; p=pathlib.Path('+repr(n['config'])+');print(p.read_text())'
        text=remote(n['host'],'python3 -c '+shlex.quote(code)).stdout
        found=dict(line.split('=',1) for line in text.splitlines() if '=' in line and not line.startswith('#'))
        if found.get(key)!=expected:raise ValueError('independent config readback '+n['name'])
    emit('KAFKA_MAINTENANCE_FILE_READBACK_PASS key='+key+' expected='+expected)



def dynamic_readback(inv, label, expected=None, inherited=None, deleted=False):
    observed={}
    for n in inv['nodes']:
        if n['role'] not in ('broker','standalone'):continue
        command=(REMOTE+'/kafka/bin/kafka-configs.sh --bootstrap-server '+inv['bootstrap_server']
                 +' --entity-type brokers --entity-name '+str(n['node_id'])+' --describe --all')
        text=remote(CONTROL,command,timeout=90).stdout
        (EVIDENCE/(label+'-'+n['name']+'-all-configs.log')).write_text(text)
        rows={}
        for line in text.splitlines():
            match=re.fullmatch(r'\s+([A-Za-z0-9_.-]+)=(.*?) sensitive=false synonyms=\{(.*)\}',line)
            if match and match[1] in set(DYNAMIC_CHANGE)|{'log.retention.hours','log.retention.minutes'}:
                rows[match[1]]=(match[2],match[3])
        if not set(DYNAMIC_CHANGE)<=set(rows):raise ValueError('independent dynamic readback incomplete '+n['name'])
        observed[n['name']]=rows
        if expected is not None and {k:rows[k][0] for k in DYNAMIC_CHANGE}!={k:str(v) for k,v in expected.items()}:
            raise ValueError('independent dynamic values mismatch '+n['name'])
        if inherited is not None and not deleted and rows!=inherited[n['name']]:
            raise ValueError('rollback baseline value/source mismatch '+n['name'])
        if deleted:
            for key in set(DYNAMIC_CHANGE)-{'min.insync.replicas'}:
                # The original baseline may itself have a dynamic override.
                # DELETE intentionally restores its static/default synonym.
                def inherited_value(source_rows):
                    keys=[key] if key!='log.retention.ms' else [key,'log.retention.minutes','log.retention.hours']
                    for candidate in keys:
                        synonyms=source_rows.get(candidate,('', ''))[1]
                        found=re.search(r'(?:^|, )(?:STATIC_BROKER_CONFIG|DEFAULT_CONFIG):'+re.escape(candidate)+r'=(-?\d+)(?:,|$)',synonyms)
                        if found:
                            value=int(found[1]);factor={'log.retention.minutes':60000,'log.retention.hours':3600000}.get(candidate,1)
                            return value if value<0 else value*factor
                    raise ValueError('inherited source missing '+key)
                if any('DYNAMIC_' in rows.get(k,('',''))[1] for k in ([key] if key!='log.retention.ms' else [key,'log.retention.minutes','log.retention.hours'])):
                    raise ValueError('deleted source still effective '+n['name']+' '+key)
                if inherited_value(rows)!=inherited_value(inherited[n['name']]):raise ValueError('delete inheritance mismatch '+n['name']+' '+key)
        (EVIDENCE/(label+'-'+n['name']+'-config-sources.json')).write_text(json.dumps(rows,indent=2)+'\n')
    emit('KAFKA_MAINTENANCE_DYNAMIC_READBACK_PASS label='+label+' brokers='+str(len(observed))+' keys='+str(len(DYNAMIC_CHANGE)))
    return observed


def pids(inv):
    return {n['name']:int(remote(n['host'],'systemctl show '+n['service']+' -p MainPID --value').stdout.strip()) for n in inv['nodes']}


def scenarios(stage):
    single=fixture_deploy(True)
    seed_ledger(single)
    maintain('single','check',source=True,label='single-source-check')
    maintain('single','restart',expect=1,label='single-outage-refusal')
    maintain('single','restart',flags=['--maintenance-outage','--maintenance-node','single'],label='single-restart')
    flags=changes('single-file',{'standalone':{'queued.max.requests':600}})
    maintain('single','configure',flags=flags+['--maintenance-outage','--maintenance-dry-run'],label='single-file-plan')
    out=maintain('single','configure',flags=flags+['--maintenance-outage'],label='single-file-apply');tx=transaction(out)
    readback_config(single,'queued.max.requests','600')
    maintain('single','rollback',flags=['--maintenance-transaction',tx,'--maintenance-outage'],label='single-file-rollback')
    verify_ledger(single,'single-after-config-rollback')
    business(single,'single-before-stop')
    frozen_pid=pids(single)['single']
    remote(CONTROL,'kill -STOP '+str(frozen_pid))
    try:
        out=maintain('single','stop',flags=['--maintenance-outage','--maintenance-timeout','10'],expect=1,label='single-stop-timeout')
        if '未强杀' not in out:raise ValueError('wrong stop timeout boundary')
        remote(CONTROL,'kill -0 '+str(frozen_pid))
        emit('KAFKA_MAINTENANCE_TIMEOUT_NO_KILL_PASS pid='+str(frozen_pid))
    finally:remote(CONTROL,'kill -CONT '+str(frozen_pid),check=False)
    time.sleep(3)
    maintain('single','start',label='single-recover-timeout')
    verify_ledger(single,'single-after-timeout')
    maintain('single','stop',flags=['--maintenance-outage'],label='single-stop')
    maintain('single','start',label='single-start-again');verify_ledger(single,'single-after-stop-start');business(single,'single-after-start')
    # Stop the independent single process so its topic replication factor cannot
    # influence the separate cluster. Its files remain until scoped cleanup.
    maintain('single','stop',flags=['--maintenance-outage'],label='single-stop-final')
    inv=fixture_deploy(False)
    seed_ledger(inv)
    maintain('cluster','status',source=True,label='cluster-source-status')
    business(inv,'cluster-before')
    maintain('cluster','restart',flags=['--maintenance-node','b1','--maintenance-dry-run'],label='cluster-restart-plan')
    maintain('cluster','restart',flags=['--maintenance-node','b1'],label='cluster-b1-restart')
    # Files are changed on all brokers, then only changed roles should restart.
    controller_pids={k:v for k,v in pids(inv).items() if k.startswith('c')}
    original_files={n['name']:remote(n['host'],'cat '+n['config']).stdout for n in inv['nodes']}
    f=changes('cluster-file',{'broker':STATIC_CHANGE})
    out=maintain('cluster','configure',flags=f,label='cluster-file-apply');tx=transaction(out)
    for key,value in STATIC_CHANGE.items():
        readback_config(inv,key,str(value).lower() if isinstance(value,bool) else str(value))
    verify_ledger(inv,'cluster-file-config')
    if {k:v for k,v in pids(inv).items() if k.startswith('c')}!=controller_pids:raise ValueError('unchanged controllers were restarted')
    edited=inv['nodes'][1]
    before_edit=remote(edited['host'],'cat '+edited['config']).stdout
    upload(edited['host'],edited['config'],before_edit+'# external edit\n')
    try:
        out=maintain('cluster','rollback',flags=['--maintenance-transaction',tx],expect=1,label='cluster-rollback-external-refusal')
        if '外部变更' not in out:raise ValueError('wrong rollback CAS refusal')
        if remote(edited['host'],'cat '+edited['config']).stdout!=before_edit+'# external edit\n':raise ValueError('external edit was overwritten')
    finally:upload(edited['host'],edited['config'],before_edit)
    maintain('cluster','rollback',flags=['--maintenance-transaction',tx],label='cluster-file-rollback')
    for n in inv['nodes']:
        if remote(n['host'],'cat '+n['config']).stdout!=original_files[n['name']]:raise ValueError('file rollback bytes differ '+n['name'])
    emit('KAFKA_MAINTENANCE_FILE_ROLLBACK_BYTES_PASS')
    baseline=dynamic_readback(inv,'dynamic-before')
    d=changes('cluster-dynamic',{'set':DYNAMIC_CHANGE})
    before_dynamic=pids(inv)
    out=maintain('cluster','reload',flags=d,label='cluster-dynamic-apply');dt=transaction(out)
    if pids(inv)!=before_dynamic:raise ValueError('dynamic reload restarted a process')
    dynamic_readback(inv,'dynamic-set',expected=DYNAMIC_CHANGE)
    emit('KAFKA_MAINTENANCE_DYNAMIC_NO_RESTART_PASS')
    maintain('cluster','rollback',flags=['--maintenance-transaction',dt],label='cluster-dynamic-rollback')
    dynamic_readback(inv,'dynamic-rollback',inherited=baseline)
    out=maintain('cluster','reload',flags=d,label='cluster-dynamic-set-again')
    out=maintain('cluster','reload',flags=changes('cluster-elr-delete',{'delete':['min.insync.replicas']}),expect=1,label='cluster-elr-delete-refusal')
    if 'ELR' not in out:raise ValueError('wrong ELR minISR deletion refusal')
    emit('KAFKA_MAINTENANCE_ELR_DELETE_REFUSAL_PASS')
    maintain('cluster','reload',flags=changes('cluster-dynamic-delete',{'delete':[k for k in DYNAMIC_CHANGE if k!='min.insync.replicas']}),label='cluster-dynamic-delete')
    dynamic_readback(inv,'dynamic-delete',inherited=baseline,deleted=True)
    if pids(inv)!=before_dynamic:raise ValueError('dynamic rollback/delete restarted a process')
    emit('KAFKA_MAINTENANCE_ALL_SUPPORTED_CONFIGS_PASS static=4 dynamic=8')
    # Controlled drift and external-modification refusal; fixtures restore only
    # the exact bytes they saved, without calling production repair routines.
    n=inv['nodes'][-1];before=remote(n['host'],'cat '+n['config']).stdout
    upload(n['host'],n['config'],before+'\nqueued.max.requests=123\n')
    try:
        out=maintain('cluster','check',expect=1,label='cluster-drift-refusal')
        if 'PROPERTIES_DUPLICATE' not in out and '共同项不一致' not in out:raise ValueError('wrong drift refusal')
    finally:upload(n['host'],n['config'],before)
    # A per-broker override must not silently win over a cluster default.
    native=REMOTE+'/kafka/bin/kafka-configs.sh --bootstrap-server '+inv['bootstrap_server']+' --entity-type brokers --entity-name 4 --alter '
    remote(CONTROL,native+'--add-config num.io.threads=4')
    try:
        out=maintain('cluster','reload',flags=d,expect=1,label='cluster-override-refusal')
        if '动态覆盖不一致' not in out and '单Broker' not in out:raise ValueError('wrong override refusal')
    finally:remote(CONTROL,native+'--delete-config num.io.threads')
    maintain('cluster','check',label='cluster-check-after-refusals')
    maintain('cluster','restart',label='cluster-full-rolling-restart')
    verify_ledger(inv,'cluster-after-rolling')
    business(inv,'cluster-after-rolling')
    maintain('cluster','stop',expect=1,label='cluster-stop-refusal')
    maintain('cluster','stop',flags=['--maintenance-outage'],label='cluster-full-stop')
    maintain('cluster','start',label='cluster-full-start');verify_ledger(inv,'cluster-after-full-start');business(inv,'cluster-after-full-start')
    maintain('cluster','check',label='cluster-final-check')
    # This fixture has no credentials in server.properties. Preserve transaction
    # originals for acceptance before removing the remote runtime.
    run(['scp','-q','-r','-o','BatchMode=yes','root@'+CONTROL+':'+REMOTE+'/state',str(EVIDENCE/'controller-state')])
    # Preserve sanitized, executable input examples and host observations.
    (EVIDENCE/'cluster-inventory.json').write_text(json.dumps(inv,indent=2)+'\n')
    emit('KAFKA_MAINTENANCE_'+stage.upper()+'_PASS')


def cleanup():
    errors=[]
    # Keep the complete quorum alive while all brokers stop. Never reset
    # another task's failed services or delete roots with a live owned process.
    targets=sorted(((host,unit) for host in OWNED for unit in UNITS[host]),
                   key=lambda item:('-c' in item[1],item[0],item[1]))
    for host,unit in targets:
        try:
            remote(host,'systemctl stop '+shlex.quote(unit)+'; systemctl disable '+shlex.quote(unit)+' >/dev/null 2>&1 || true')
            remote(host,'test "$(systemctl show '+shlex.quote(unit)+' -p MainPID --value)" = 0')
        except Exception as e:errors.append(host+' '+unit+': '+str(e))
    for host in sorted(OWNED):
        try:
            if any(error.startswith(host+' ') for error in errors):raise ValueError('owned stop incomplete; retaining root')
            for unit in UNITS[host]:
                remote(host,'test "$(systemctl show '+shlex.quote(unit)+' -p MainPID --value)" = 0 && { systemctl reset-failed '+shlex.quote(unit)+' >/dev/null 2>&1 || true; rm -f /etc/systemd/system/'+shlex.quote(unit)+'; }')
            remote(host,'systemctl daemon-reload; test ! -e '+REMOTE+'/KEEP_FOREIGN && rm -rf -- '+REMOTE)
            verify_clean(host)
        except Exception as e:errors.append(host+': '+str(e))
    for host in sorted(AUTHORIZED):
        try:
            code="import json,pathlib,sys; q=json.load(sys.stdin); p=pathlib.Path('/root/.ssh/authorized_keys'); before=q['before'].encode(); owned=q['owned'].encode(); current=p.read_bytes(); assert current.startswith(before+owned), 'authorized_keys concurrently changed'; p.write_bytes(before+current[len(before+owned):])"
            remote(host,'python3 -c '+shlex.quote(code),data=json.dumps({'before':AUTHORIZED[host],'owned':'\n'+PUBLIC_KEY+'\n'}))
        except Exception as e:errors.append('authorized key '+host+': '+str(e))
    for p in reversed(LEASES):
        if p.stdin:p.stdin.close()
        try:p.wait(timeout=15)
        except subprocess.TimeoutExpired:p.terminate();p.wait(timeout=5)
    if errors:raise ValueError('cleanup incomplete '+repr(errors))
    emit('TOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance hosts='+','.join(HOSTS))


def inputs():
    paths=['tests/run_tools_regression.sh','tests/helpers/run-durable-gate.sh','tools/kafka/KafkaCli.py','tests/helpers/kafka-maintenance-live.py','tests/unit/test_kafka_maintenance.py','tests/helpers/kafka-fixture-prepare.py','dist/KafkaCli-rocky8','dist/kafka-build.json']
    return {p:hashlib.sha256((ROOT/p).read_bytes()).hexdigest() for p in paths}


def verify_prerequisites(stage):
    if stage=='final':
        p=json.loads((ROOT/'tests/evidence/tools-kafka-maintenance-qualification-20261213.json').read_text())
        if p.get('rc')!=0 or p.get('inputs')!=inputs():raise ValueError('final qualification not current/accepted')
        for name,digest in p['files'].items():
            if hashlib.sha256((ROOT/name).read_bytes()).hexdigest()!=digest:raise ValueError('qualification raw changed')
        logs=[ROOT/n for n in p['files'] if n.endswith('/qualification.log')]
        if len(logs)!=1 or any(m not in logs[0].read_text() for m in ('KAFKA_MAINTENANCE_QUALIFICATION_PASS','KAFKA_MAINTENANCE_EXIT rc=0','TOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance')):raise ValueError('qualification success/cleanup missing')
        for suffix in ('.exit','.finalized'):
            durable=[ROOT/n for n in p['files'] if n.endswith(suffix)]
            if len(durable)!=1 or durable[0].read_text().strip()!='0':raise ValueError('qualification durable refused')
    emit('KAFKA_MAINTENANCE_PREREQUISITES_PASS stage='+stage)


def record(stage,directory):
    if json.loads((directory/'start-inputs.json').read_text())!=inputs():raise ValueError('run input identity changed after launch')
    log=(directory/(stage+'.log')).read_text()
    for marker in ('KAFKA_MAINTENANCE_'+stage.upper()+'_PASS','TOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance','KAFKA_MAINTENANCE_EXIT rc=0'):
        if marker not in log:raise ValueError('missing marker '+marker)
    for suffix in ('exit','finalized'):
        if (directory/('kubeauto-kafka-maintenance-'+stage+'.'+suffix)).read_text().strip()!='0':raise ValueError('durable rc nonzero')
    files={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.rglob('*') if p.is_file()}
    proof=dict(tool='KafkaCli',date='2026-12-13',stage=stage,rc=0,result='pass',inputs=inputs(),files=files,
               command='bash tests/run_tools_regression.sh --kafka-maintenance-live '+stage,
               boundary='Linux amd64 Kafka4.3.1 systemd source/frozen, isolated standalone and separated3C3B; no production operations, no service SLA claim')
    (ROOT/'tests/evidence'/('tools-kafka-maintenance-'+stage+'-20261213.json')).write_text(json.dumps(proof,ensure_ascii=False,indent=2)+'\n')
    emit('KAFKA_MAINTENANCE_EVIDENCE_PASS stage='+stage)


def main():
    stage=sys.argv[1] if len(sys.argv)>1 else ''
    if stage=='inventory':inventory_only();return
    if stage=='record':record(sys.argv[2],Path(sys.argv[3]));return
    if stage not in ('qualification','final','unit-probe'):raise ValueError('fixture stage refused')
    EVIDENCE.mkdir(parents=True,exist_ok=True)
    verify_prerequisites(stage)
    planned=inputs();(EVIDENCE/'start-inputs.json').write_text(json.dumps(planned,indent=2)+'\n')
    def interrupt(signum,frame):raise KeyboardInterrupt('fixture signal '+str(signum))
    signal.signal(signal.SIGTERM,interrupt);signal.signal(signal.SIGINT,interrupt)
    try:
        prepare()
        if stage=='unit-probe':fixture_deploy(True,probe_only=True)
        else:scenarios(stage)
        if inputs()!=planned:raise ValueError('input changed during execution')
    finally:cleanup()


if __name__=='__main__':main()
