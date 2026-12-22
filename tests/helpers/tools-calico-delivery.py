#!/usr/bin/env python3
"""Launch and collect the tools-owned Calico fixture through its durable fence."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

ROOT=Path(__file__).resolve().parents[2]
HOST='root@192.168.47.130'
REMOTE='/tmp/tools-calico-delivery'
SSH=['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=no','-o','ConnectTimeout=8',HOST]
BINARY_HOST=os.environ.get('TOOLS_CALICO_BINARY_HOST','root@192.168.122.2')
if BINARY_HOST not in ('root@192.168.47.138','root@192.168.122.2'):
    raise ValueError('TOOLS_CALICO_BINARY_HOST_REFUSED')


def run(command,**kwargs):
    return subprocess.run([*SSH,command],check=True,timeout=kwargs.pop('timeout',30),**kwargs)


def recover_stale_remote():
    probe=subprocess.run(
        [*SSH, 'test -e '+REMOTE], capture_output=True, timeout=30)
    if probe.returncode:
        return
    command=(
        'set -e; test ! -e /tmp/tools-calico-lab; '
        'if test -e '+REMOTE+'/state.pid; then '
        'test -s '+REMOTE+'/state.finalized; '
        'pid=$(cat '+REMOTE+'/state.pid); ! kill -0 "$pid" 2>/dev/null; '
        'fi; rm -rf '+REMOTE+' /tmp/tools-calico-fixture-evidence.tar.gz')
    result=subprocess.run([*SSH,command],capture_output=True,text=True,timeout=30)
    if result.returncode:
        raise ValueError('TOOLS_CALICO_STALE_REMOTE_REFUSED '+result.stderr.strip())
    print('TOOLS_CALICO_STALE_REMOTE_CLEAN_PASS',flush=True)


def ensure_remote_python(source_path):
    venv=REMOTE+'/control-venv'
    python=venv+'/bin/python'
    requirements=source_path+'/requirements-control.txt'
    command=(
        'set -e\n'
        'if command -v python3.12 >/dev/null 2>&1; then base=$(command -v python3.12); '
        'else dnf install -y python3.12 python3.12-pip >/dev/null; base=$(command -v python3.12); fi\n'
        'if test ! -x '+shlex.quote(python)+' || ! '+shlex.quote(python)+' -c '+shlex.quote('import ansible_runner,docker,taskflow,yaml')+' >/dev/null 2>&1; then\n'
        '  rm -rf '+shlex.quote(venv)+'; "$base" -m venv '+shlex.quote(venv)+';\n'
        '  '+shlex.quote(python)+' -m pip install -q --index-url https://repo.huaweicloud.com/repository/pypi/simple --trusted-host repo.huaweicloud.com -r '+shlex.quote(requirements)+'\n'
        'fi\n'
        +shlex.quote(python)+' -c '+shlex.quote('import sys,ansible_runner,docker,taskflow,yaml; assert sys.version_info >= (3, 12)')
    )
    result=run(command,capture_output=True,text=True,timeout=900)
    if result.returncode:
        raise ValueError('TOOLS_CALICO_REMOTE_PYTHON_MISSING '+result.stderr.strip())
    print('TOOLS_CALICO_RUNTIME_PASS python='+python,flush=True)
    return python


def create_source_archive():
    archive=Path(tempfile.gettempdir()) / ('tools-calico-source-'+uuid.uuid4().hex+'.tar.gz')
    excludes=(
        '--exclude=.git', '--exclude=.venv', '--exclude=logs', '--exclude=dist',
        '--exclude=build', '--exclude=__pycache__', '--exclude=.pytest_cache',
        '--exclude=tests/evidence',
    )
    subprocess.run(['tar','--warning=no-timestamp','-czf',str(archive),*excludes,'-C',str(ROOT),'.'],check=True)
    return archive


def upload_source_archive(archive):
    remote_archive=REMOTE+'/source.tar.gz'
    run('mkdir -m 700 '+REMOTE+' && mkdir -m 700 '+REMOTE+'/source')
    subprocess.run(['scp','-q','-o','BatchMode=yes',str(archive),HOST+':'+remote_archive],check=True,timeout=180)
    local_sha=hashlib.sha256(archive.read_bytes()).hexdigest()
    remote_sha=run('sha256sum '+remote_archive,capture_output=True,text=True).stdout.split()[0]
    if remote_sha != local_sha:
        raise ValueError('TOOLS_CALICO_SOURCE_ARCHIVE_STALE')
    run('tar -xzf '+remote_archive+' -C '+REMOTE+'/source && test -f '+REMOTE+'/source/kubecli.py')
    archive.unlink()
    return REMOTE+'/source'


def align_clocks():
    """Repair only the active leased fixture's clocks, never a foreign cluster."""
    owner=json.loads(run('cat /tmp/tools-calico-lab/owner.json',capture_output=True,text=True).stdout)
    nodes=['192.168.47.'+str(n) for n in range(131,137)]
    if owner.get('nodes')!=nodes:raise ValueError('TOOLS_CALICO_CLOCK_OWNER_REFUSED')
    # The durable launcher must still own the fixture. A leftover owner file
    # by itself is not authorization to change any machine's clock.
    run('test ! -e '+REMOTE+'/state.finalized && pid=$(cat '+REMOTE+'/state.pid) && test -e /proc/$pid && grep -aq TOOLS_CALICO_EXIT /proc/$pid/cmdline')
    epoch=str(int(time.time()))
    for host in [HOST,*['root@'+n for n in nodes]]:
        subprocess.run(['ssh','-o','BatchMode=yes','-o','StrictHostKeyChecking=no','-o','ConnectTimeout=8',host,
                        'date -u -s @'+epoch],check=True,timeout=20)
    print('TOOLS_CALICO_CLOCK_REPAIR_PASS hosts=7 basis=development-clock',flush=True)


def clear_failed():
    outcome=run('cat '+REMOTE+'/state.exit '+REMOTE+'/state.finalized',capture_output=True,text=True).stdout.split()
    if len(outcome)!=2 or outcome[0]!=outcome[1] or outcome[0]=='0':
        raise ValueError('TOOLS_CALICO_FAILED_CLEAN_STATE_REFUSED')
    run('test ! -e /tmp/tools-calico-lab')
    expected=run('sha256sum '+REMOTE+'/console.log',capture_output=True,text=True).stdout.split()[0]
    archive=run('sha256sum /tmp/tools-calico-fixture-evidence.tar.gz',capture_output=True,text=True).stdout.split()[0]
    matches=[p for p in (ROOT/'logs').glob('tools-calico-live-*/console.log')
             if hashlib.sha256(p.read_bytes()).hexdigest()==expected and
             (p.parent/'evidence.tar.gz').is_file() and
             hashlib.sha256((p.parent/'evidence.tar.gz').read_bytes()).hexdigest()==archive]
    if not matches:raise ValueError('TOOLS_CALICO_FAILED_EVIDENCE_NOT_COLLECTED')
    run("python3 -c \"import shutil,pathlib; shutil.rmtree('"+REMOTE+"'); pathlib.Path('/tmp/tools-calico-fixture-evidence.tar.gz').unlink()\"")
    print('TOOLS_CALICO_FAILED_SCOPED_CLEAN_PASS evidence='+str(matches[0].relative_to(ROOT)),flush=True)


def launch(stage,resume=False):
    if stage not in ('stage','probe','live'):raise ValueError('TOOLS_CALICO_STAGE_REFUSED')
    artifact=ROOT/'dist/CalicoPolicyCli-rocky8'
    build=json.loads((ROOT/'dist/calico-build.json').read_text())
    def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
    if (sha(artifact)!=build['artifacts']['CalicoPolicyCli'] or
            sha(ROOT/'tools/k8stools/CalicoPolicyCli.py')!=build['inputs']['tools/k8stools/CalicoPolicyCli.py']):
        raise ValueError('TOOLS_CALICO_BUILD_STALE')
    output=ROOT/'logs'/('tools-calico-'+stage+'-'+time.strftime('%Y%m%d-%H%M%S'))
    output.mkdir(mode=0o700)
    if not resume:
        recover_stale_remote()
    source_archive=None
    source_path=REMOTE+'/source'
    if not resume:
        source_archive=create_source_archive()
        upload_source_archive(source_archive)
    remote_python=ensure_remote_python(source_path)
    files=[(ROOT/'tests/helpers/tools-calico-lab.py','fixture.py'),
           (ROOT/'tests/helpers/calico-live-regression.sh','calico-live-regression.sh'),
           (ROOT/'tests/helpers/run-durable-gate.sh','durable.sh'),(artifact,'CalicoPolicyCli')]
    for path,name in files:
        if not resume:subprocess.run(['scp','-q','-o','BatchMode=yes',str(path),HOST+':'+REMOTE+'/'+name],check=True,timeout=90)
        if run('sha256sum '+REMOTE+'/'+name,capture_output=True,text=True).stdout.split()[0]!=sha(path):
            raise ValueError('TOOLS_CALICO_UPLOAD_STALE '+name)
    argument={'stage':' --stage-only','probe':' --probe-only','live':''}[stage]
    if not resume:
        command=(
            'cd '+REMOTE+' && { nohup bash durable.sh state TOOLS_CALICO_EXIT env '
            'TOOLS_CALICO_SOURCE='+source_path+' TOOLS_CALICO_PYTHON='+remote_python+' '
            'TOOLS_CALICO_BINARY_HOST='+BINARY_HOST+' '
            +shlex.quote(remote_python)+' -B fixture.py'+argument+' >console.log 2>&1 </dev/null & }')
        run(command)
        # The leased lab nodes can carry stale clocks.  Wait until the fixture
        # has written its ownership record, then repair only that active lease
        # before certificate creation and the first etcd start.
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            owner=subprocess.run([*SSH,'test -s /tmp/tools-calico-lab/owner.json'],
                                 capture_output=True,timeout=25)
            if owner.returncode==0:
                break
            time.sleep(1)
        else:
            raise TimeoutError('TOOLS_CALICO_OWNER_TIMEOUT')
        align_clocks()
    started=time.monotonic();offset=1
    with (output/'console.log').open('wb') as raw:
        while time.monotonic()-started<5400:
            data=run('tail -c +'+str(offset)+' '+REMOTE+'/console.log',capture_output=True).stdout
            raw.write(data);raw.flush();sys.stdout.buffer.write(data);sys.stdout.buffer.flush();offset+=len(data)
            status=subprocess.run([*SSH,'test -s '+REMOTE+'/state.finalized && cat '+REMOTE+'/state.exit '+REMOTE+'/state.finalized'],capture_output=True,timeout=25)
            if status.returncode==0:
                outcome=status.stdout.decode().split()
                remaining=run('tail -c +'+str(offset)+' '+REMOTE+'/console.log',capture_output=True).stdout
                raw.write(remaining);raw.flush();sys.stdout.buffer.write(remaining);sys.stdout.buffer.flush()
                for suffix in ('exit','finalized'):(output/('state.'+suffix)).write_text(outcome[0 if suffix=='exit' else 1]+'\n')
                evidence_error=None
                if stage=='live':
                    evidence=subprocess.run(
                        ['scp','-q','-o','BatchMode=yes',HOST+':/tmp/tools-calico-fixture-evidence.tar.gz',str(output/'evidence.tar.gz')],
                        capture_output=True,text=True,timeout=90)
                    if evidence.returncode:
                        evidence_error='TOOLS_CALICO_EVIDENCE_COLLECTION_FAILED '+evidence.stderr.strip()
                        (output/'evidence-collection-error').write_text(evidence_error+'\n')
                if outcome!=['0','0']:
                    detail='TOOLS_CALICO_REMOTE_NONZERO '+repr(outcome)+' diagnostics='+str(output)
                    if evidence_error:
                        detail+='; '+evidence_error
                    raise ValueError(detail)
                if evidence_error:
                    raise ValueError(evidence_error+' diagnostics='+str(output))
                text=(output/'console.log').read_text()
                markers={'stage':['TOOLS_CALICO_BINARY_STAGE_PASS'],
                         'probe':['TOOLS_CALICO_PROBE_SSH_PASS'],
                         'live':['TOOLS_CALICO_FIXTURE_READY','CALICO_LIVE_REGRESSION_PASS','TOOLS_CALICO_FIXTURE_SCOPED_CLEAN_PASS']}[stage]
                if any(m not in text for m in markers):raise ValueError('TOOLS_CALICO_TERMINAL_MARKER_MISSING')
                run("python3 -c \"import shutil,pathlib; shutil.rmtree('"+REMOTE+"'); p=pathlib.Path('/tmp/tools-calico-fixture-evidence.tar.gz'); p.unlink() if p.exists() else None\"")
                run('test ! -e '+REMOTE+' && test ! -e /tmp/tools-calico-lab')
                print('TOOLS_CLEAN_VERIFY_PASS scope=calico stage='+stage,flush=True)
                return
            print('TOOLS_CALICO_HEARTBEAT stage='+stage+' elapsed='+str(int(time.monotonic()-started))+' bytes='+str(offset-1),flush=True)
            time.sleep(10)
    raise TimeoutError('TOOLS_CALICO_MONITOR_TIMEOUT; remote durable state retained')


if __name__=='__main__':
    if sys.argv[1:]==['align-clocks']:align_clocks()
    elif sys.argv[1:]==['clear-failed']:clear_failed()
    else:launch(sys.argv[1],resume=sys.argv[2:]==['--resume'])
