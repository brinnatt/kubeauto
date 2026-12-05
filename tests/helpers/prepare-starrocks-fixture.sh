#!/usr/bin/env bash
# Stage the fixed StarRocks archive atomically for the standalone StarCli gate.
set -Eeuo pipefail

URL=https://releases.starrocks.io/starrocks/StarRocks-3.5.12-centos-amd64.tar.gz
SHA256=ec385951242bb3943141633bd73395a6668d23d6c64373bd546d9a2950fd76f9
VERSION="${STARCLI_FIXTURE_VERSION:-3.5.12}"
if [[ "$VERSION" == 3.5.14 ]]; then
  URL=https://releases.starrocks.io/starrocks/StarRocks-3.5.14-centos-amd64.tar.gz
  SHA256=""
  # Official S3 multipart ETag, read from the immutable release object's HTTPS HEAD.
  ETAG=62b5cb8352be152fa805b070f446bba2-422
elif [[ "$VERSION" != 3.5.12 ]]; then
  echo STARROCKS_FIXTURE_VERSION_REFUSED >&2; exit 2
fi
DEST="/root/StarRocks-${VERSION}-centos-amd64.tar.gz"
PARTIAL="${DEST}.partial"

verify_official_etag() {
  python3 - "$1" "$ETAG" <<'PY_ETAG'
import hashlib, sys
parts=[]
with open(sys.argv[1],'rb') as f:
    while True:
        block=f.read(8*1024*1024)
        if not block: break
        parts.append(hashlib.md5(block).digest())
actual=hashlib.md5(b''.join(parts)).hexdigest()+'-'+str(len(parts))
if actual!=sys.argv[2]: raise SystemExit('STARROCKS_OFFICIAL_ETAG_MISMATCH '+actual)
print('STARROCKS_OFFICIAL_ETAG_PASS '+actual)
PY_ETAG
}

cleanup_partial() {
  rm -f "$PARTIAL"
}
trap cleanup_partial EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ -n "$SHA256" && -s "$DEST" ]] && printf '%s  %s\n' "$SHA256" "$DEST" | sha256sum -c - >/dev/null; then
  printf '%s  %s\n' "$SHA256" "$DEST" >"${DEST}.sha256"
  echo "STARROCKS_FIXTURE_PASS source=reused sha256=$SHA256 path=$DEST"
  exit 0
fi

if [[ "$VERSION" == 3.5.14 && -s "$DEST" && -s "${DEST}.sha256" ]] && sha256sum -c "${DEST}.sha256" >/dev/null; then
  verify_official_etag "$DEST"
  SHA256="$(sha256sum "$DEST" | cut -d' ' -f1)"
  echo "STARROCKS_FIXTURE_PASS source=reused sha256=$SHA256 path=$DEST"
  exit 0
fi

rm -f "$DEST" "$PARTIAL"
if [[ "$VERSION" == 3.5.14 && "${STARCLI_PARALLEL_DOWNLOADS:-1}" != 1 ]]; then
  PY_DOWNLOAD="$(command -v python3.12 || command -v python3)"
  "$PY_DOWNLOAD" - "$URL" "$PARTIAL" 3533601946 "$STARCLI_PARALLEL_DOWNLOADS" <<'PY_DOWNLOAD'
import concurrent.futures
import os
from pathlib import Path
import sys
import threading
import time
import http.client
import urllib.request


def download(url, destination, total, workers):
    if workers not in (16, 32, 64) or total <= 0:
        raise ValueError('STARROCKS_DOWNLOAD_SCOPE_REFUSED')
    destination=Path(destination)
    parts=destination.with_suffix('.parts')
    parts.mkdir(mode=0o700,exist_ok=True)
    size=8*1024*1024
    count=(total+size-1)//size
    stopped=threading.Event()
    def fetch_one(index):
        start=index*size;end=min(total,start+size)-1
        part=parts/('%04d'%index)
        if part.exists() and part.stat().st_size==end-start+1:
            return
        temporary=part.with_suffix('.partial')
        try:
            request=urllib.request.Request(url,headers={'Range':'bytes=%d-%d'%(start,end),'Accept-Encoding':'identity'})
            with urllib.request.urlopen(request,timeout=120) as response:
                if response.status!=206 or response.headers.get('Content-Range')!='bytes %d-%d/%d'%(start,end,total):
                    raise ValueError('STARROCKS_DOWNLOAD_RANGE_REFUSED')
                with temporary.open('wb') as target:
                    written=0
                    while True:
                        if stopped.is_set(): raise OSError('STARROCKS_DOWNLOAD_CANCELLED')
                        block=response.read(256*1024)
                        if not block: break
                        written+=len(block)
                        if written>end-start+1: raise ValueError('STARROCKS_DOWNLOAD_OVERSIZE')
                        target.write(block)
                    if written!=end-start+1: raise OSError('STARROCKS_DOWNLOAD_TRUNCATED')
                    target.flush();os.fsync(target.fileno())
            temporary.replace(part)
        finally:
            if temporary.exists(): temporary.unlink()
    def fetch(index):
        for attempt in range(3):
            if stopped.is_set(): raise OSError('STARROCKS_DOWNLOAD_CANCELLED')
            try:
                return fetch_one(index)
            except (OSError,http.client.HTTPException):
                if stopped.is_set() or attempt==2: raise
                time.sleep(attempt+1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures=[pool.submit(fetch,index) for index in range(count)]
        try:
            for complete,future in enumerate(concurrent.futures.as_completed(futures),1):
                future.result()
                if complete%16==0: print('STARROCKS_DOWNLOAD_PROGRESS parts=%d/%d'%(complete,count),flush=True)
        except BaseException as exc:
            print('STARROCKS_DOWNLOAD_ERROR '+repr(exc),flush=True)
            stopped.set()
            for future in futures: future.cancel()
            raise
    with destination.open('wb') as target:
        for index in range(count):
            with (parts/('%04d'%index)).open('rb') as source:
                while True:
                    block=source.read(1024*1024)
                    if not block: break
                    target.write(block)
        target.flush();os.fsync(target.fileno())
    # Do not accept or remove reusable complete chunks until the outer official checksum passes.


if __name__=='__main__': download(sys.argv[1],sys.argv[2],int(sys.argv[3]),int(sys.argv[4]))
PY_DOWNLOAD
else
curl --fail --location --silent --show-error --retry 4 --retry-delay 5 --connect-timeout 15 --max-time 1800 \
  --output "$PARTIAL" "$URL"
fi
if [[ "$VERSION" == 3.5.14 ]]; then
  verify_official_etag "$PARTIAL"
  SHA256="$(sha256sum "$PARTIAL" | cut -d' ' -f1)"
else
  printf '%s  %s\n' "$SHA256" "$PARTIAL" | sha256sum -c -
fi
mv -f "$PARTIAL" "$DEST"
if [[ -d "${DEST}.parts" ]]; then rm -rf "${DEST}.parts"; fi
chmod 0600 "$DEST"
printf '%s  %s\n' "$SHA256" "$DEST" >"${DEST}.sha256"
chmod 0600 "${DEST}.sha256"
echo "STARROCKS_FIXTURE_PASS source=official sha256=$SHA256 path=$DEST"
