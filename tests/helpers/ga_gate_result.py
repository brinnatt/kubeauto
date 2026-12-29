#!/usr/bin/env python3
"""Publish a durable owning-gate result that does not depend on diagnostics."""
from argparse import ArgumentParser
import hashlib
from pathlib import Path
import re
import subprocess

if __package__:
    from .ga_receipt import read_record, reject_symlink_components, write_record
else:
    from ga_receipt import read_record, reject_symlink_components, write_record

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / 'tests/evidence/gate-runs'
SHA256 = re.compile(r'^[0-9a-f]{64}$')
COMMIT = re.compile(r'^[0-9a-f]{40}$')
FAILURE = re.compile(
    r'^\[FAIL\]|^\[ERROR\]|^ERROR:|^Traceback \(most recent call last\)|'
    r'^[A-Z][A-Z_0-9]*(?:_FAIL|_FAILED|_FIRST_FAILURE)(?:[ :\t]|$)|'
    r'^[A-Z][A-Z_0-9]*_EXIT rc=(?!0$)'
)
DIAGNOSTIC_PARTS = {'logs', '.cache', 'tmp', '.venv', 'build', '__pycache__'}


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def relative_input(name):
    if not isinstance(name, str) or not name:
        raise ValueError('input path is required')
    path = Path(name)
    if not path.parts or path.is_absolute() or '..' in path.parts or str(path) != name:
        raise ValueError(f'input path is not repository-relative: {name}')
    if DIAGNOSTIC_PARTS.intersection(path.parts) or path.suffix in {'.log', '.pid', '.exit', '.finalized'}:
        raise ValueError(f'diagnostic cannot be an owning-gate input: {name}')
    reject_symlink_components(ROOT / name)
    return name


def line_matches(lines, marker):
    return [line for line in lines if line == marker or line.startswith(marker + ' ')]


def verify_terminal(log, fences, terminal, markers, cleanup_log, cleanup):
    lines = log.splitlines()
    if not lines or fences.splitlines() not in (['0', '0'], ['0 0']):
        raise ValueError('missing successful gate terminal fence')
    terminal_lines = line_matches(lines, terminal)
    if terminal_lines != [terminal + ' rc=0'] or lines[-1] != terminal_lines[0]:
        raise ValueError('conflicting or non-terminal gate result')
    if any(FAILURE.match(line) for line in lines):
        raise ValueError('gate contains a failure marker')
    for marker in markers:
        if len(line_matches(lines, marker)) != 1:
            raise ValueError(f'gate marker is missing or duplicated: {marker}')
    cleanup_lines = cleanup_log.splitlines()
    if not cleanup_lines or any(FAILURE.match(line) for line in cleanup_lines):
        raise ValueError('cleanup output is missing or failed')
    for marker in cleanup:
        if len(line_matches(cleanup_lines, marker)) != 1:
            raise ValueError(f'cleanup marker is missing or duplicated: {marker}')
    return {
        'exit': 0,
        'finalized': 0,
        'failure_markers': 0,
        'terminal_marker': terminal_lines[0],
        'business_markers': list(markers),
        'cleanup_markers': list(cleanup),
    }


def validate_record(record):
    if not isinstance(record, dict) or record.get('schema') != 1:
        raise ValueError('unsupported owning-gate record')
    for key in ('runner', 'scope', 'run_id'):
        if not isinstance(record.get(key), str) or not record[key].strip():
            raise ValueError(f'{key} is required')
    if not COMMIT.fullmatch(record.get('source', '')):
        raise ValueError('source must be a commit SHA')
    inputs = record.get('inputs')
    if not isinstance(inputs, dict) or not inputs:
        raise ValueError('owning-gate inputs are required')
    for name, digest in inputs.items():
        relative_input(name)
        if not SHA256.fullmatch(digest):
            raise ValueError(f'invalid input digest: {name}')
    for key in ('markers', 'cleanup_markers'):
        values = record.get(key)
        if not isinstance(values, list) or not values or len(values) != len(set(values)):
            raise ValueError(f'{key} must contain unique markers')
        if not all(isinstance(value, str) and value for value in values):
            raise ValueError(f'{key} contains an invalid marker')
    terminal = record['terminal']
    if (not isinstance(terminal, dict) or
            any(type(terminal.get(field)) is not int for field in ('exit', 'finalized', 'failure_markers')) or
            not re.fullmatch(r'[A-Z][A-Z_0-9]* rc=0', terminal.get('terminal_marker', ''))):
        raise ValueError('invalid terminal fields')
    if terminal != {
        'exit': 0,
        'finalized': 0,
        'failure_markers': 0,
        'terminal_marker': record['terminal']['terminal_marker'],
        'business_markers': record['markers'],
        'cleanup_markers': record['cleanup_markers'],
    }:
        raise ValueError('terminal facts do not match the owning-gate record')
    for key in ('log_sha256', 'cleanup_sha256'):
        if not SHA256.fullmatch(record.get(key, '')):
            raise ValueError(f'invalid {key}')
    return record


def publish(args):
    raw = args.log.read_bytes()
    cleanup_raw = args.cleanup_log.read_bytes()
    sources = {}
    for name, digest in args.input:
        name = relative_input(name)
        if name in sources and sources[name] != digest:
            raise ValueError(f'conflicting input digest: {name}')
        sources[name] = digest
    if not sources or any(not (ROOT / name).is_file() or fingerprint(ROOT / name) != digest
                          for name, digest in sources.items()):
        raise ValueError('owning-gate input differs from launch')
    facts = verify_terminal(raw.decode('utf-8'), args.fences.read_text(), args.terminal,
                            args.marker, cleanup_raw.decode('utf-8'), args.cleanup)
    body = {'schema': 1, 'runner': args.runner, 'scope': args.scope,
            'source': args.source, 'run_id': args.run_id, 'inputs': sources,
            'markers': args.marker, 'cleanup_markers': args.cleanup,
            'terminal': facts, 'log_sha256': hashlib.sha256(raw).hexdigest(),
            'cleanup_sha256': hashlib.sha256(cleanup_raw).hexdigest()}
    return write_record(DIRECTORY, validate_record(body))


def read_current(path):
    result = validate_record(read_record(path, DIRECTORY))
    if any(fingerprint(ROOT / name) != digest for name, digest in result['inputs'].items()):
        raise ValueError('owning gate inputs changed')
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    capture = sub.add_parser('inputs')
    capture.add_argument('paths', nargs='+')
    record = sub.add_parser('record')
    for key in ('runner', 'scope', 'source', 'run-id', 'terminal'):
        record.add_argument('--' + key, required=True)
    for key in ('log', 'fences', 'cleanup-log'):
        record.add_argument('--' + key, type=Path, required=True)
    for key in ('marker', 'cleanup'):
        record.add_argument('--' + key, action='append', required=True)
    record.add_argument('--input', nargs=2, action='append', required=True)
    check = sub.add_parser('verify')
    check.add_argument('path', type=Path)
    check.add_argument('--current', action='store_true')
    args = parser.parse_args()
    if args.command == 'inputs':
        print('source ' + subprocess.check_output(
            ['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip())
        for name in args.paths:
            name = relative_input(name)
            path = ROOT / name
            if not path.is_file():
                raise ValueError(f'owning-gate input does not exist: {name}')
            print(name, fingerprint(path))
    elif args.command == 'record':
        print('GA_GATE_RECORD path=' + str(publish(args).relative_to(ROOT)))
    else:
        path = args.path.absolute()
        result = read_current(path) if args.current else validate_record(read_record(path, DIRECTORY))
        print('GA_GATE_VERIFY_PASS scope=' + result['scope'])


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, UnicodeError) as error:
        raise SystemExit(f'GA_GATE_RECORD_REFUSED {error}') from error
