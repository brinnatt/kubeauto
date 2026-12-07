#!/usr/bin/env python3
"""Reject TLS downgrade through the actual source/frozen CLI, before authentication."""
import argparse
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading


def qualify(tool, python):
    with tempfile.TemporaryDirectory(prefix='migration-tls-refusal-') as directory:
        root = Path(directory)
        binary = root/'bin'
        binary.mkdir()
        # Only satisfy dependency discovery; no real native operation is allowed.
        for name in ('mysql', 'mysqldump'):
            path = binary/name
            path.write_text('#!/bin/sh\nif [ "$1" = --version ]; then echo "Ver 8.0.46"; exit 0; fi\nexit 77\n')
            path.chmod(0o700)
        for mode, advertise_tls in (('REQUIRED', False), ('REQUIRED', True), ('PREFERRED', True)):
            with socket.socket() as listener:
                listener.bind(('127.0.0.1', 0))
                listener.listen()
                listener.settimeout(.1)
                stop = threading.Event()
                observed, errors = [], []

                def serve():
                    while not stop.is_set():
                        try:
                            connection, _ = listener.accept()
                        except socket.timeout:
                            continue
                        try:
                            with connection:
                                connection.settimeout(4)
                                caps = 512 | 32768 | 524288 | (2048 if advertise_tls else 0)
                                data = (b'\x0a8.0.46-fixture\0' + struct.pack('<I', 1) + b'12345678\0'
                                        + struct.pack('<H', caps & 65535) + b'\x2d\x02\x00'
                                        + struct.pack('<H', caps >> 16) + b'\x15' + b'\0'*10
                                        + b'abcdefghijkl\0mysql_native_password\0')
                                connection.sendall(len(data).to_bytes(3, 'little') + b'\0' + data)
                                header = connection.recv(4)
                                size = int.from_bytes(header[:3], 'little') if header else 0
                                payload = b''
                                while len(payload) < size:
                                    block = connection.recv(size-len(payload))
                                    if not block:
                                        break
                                    payload += block
                                observed.append(dict(request_bytes=size, auth_sent=size > 32))
                                if size == 32:
                                    connection.sendall(b'invalid TLS handshake')
                        except (ConnectionResetError, BrokenPipeError):
                            pass
                        except Exception as error:
                            errors.append(type(error).__name__)

                thread = threading.Thread(target=serve)
                thread.start()
                try:
                    argv = [python, '-B', str(tool)] if tool.suffix == '.py' else [str(tool)]
                    result = subprocess.run([*argv, '--source',
                        '127.0.0.1:%s:fixture:tls_probe:fixture-secret' % listener.getsockname()[1],
                        '--target', 'target.invalid:3306:target:tls_probe:fixture-secret',
                        '--ssl-mode', mode, '--dry-run', '--report-dir', str(root)],
                        env=dict(os.environ, PATH=str(binary)+os.pathsep+os.environ.get('PATH', ''),
                                 MYSQL_MIGRATION_LOG_DIR=str(root)),
                        capture_output=True, text=True, timeout=15)
                finally:
                    stop.set()
                    thread.join(5)
                assert not thread.is_alive() and not errors, errors
                assert result.returncode != 0, 'CLI accepted an invalid TLS boundary'
                assert 'fixture-secret' not in result.stdout+result.stderr, 'secret leaked'
                assert len(observed) == 1, 'TLS failure was retried or did not reach the peer'
                assert not observed[0]['auth_sent'], 'authentication sent before TLS'
                assert observed[0]['request_bytes'] == (32 if advertise_tls else 0), observed
                print('MIGRATION_TLS_BOUNDARY_PASS mode=%s server_tls=%s auth_sent=0' %
                      (mode, advertise_tls), flush=True)
    print('MIGRATION_TLS_REFUSAL_PASS auth_sent=0', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tool', required=True, type=Path)
    parser.add_argument('--python', default=sys.executable)
    args = parser.parse_args()
    qualify(args.tool.resolve(), args.python)
