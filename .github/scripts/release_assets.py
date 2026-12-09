#!/usr/bin/env python3
"""Publish verified kubecli assets through draft Releases, without Actions storage."""
import argparse
import hashlib
import io
import json
import os
import re
import subprocess
from pathlib import Path
import struct
import tarfile
import urllib.error
import urllib.request


class ReleaseAssets:
    def __init__(self):
        self.repository = os.environ['GITHUB_REPOSITORY']
        request_tag = os.environ['GITHUB_REF_NAME']
        self.read_only = request_tag.startswith('verify-product-')
        pattern = (r'verify-product-(v[0-9]+\.[0-9]+\.[0-9]+)-[a-z0-9][a-z0-9.-]*'
                   if self.read_only else r'(v[0-9]+\.[0-9]+\.[0-9]+)(?:\+build\.[0-9]+)?')
        match = re.fullmatch(pattern, request_tag)
        if not match:
            raise ValueError('invalid product release request tag')
        self.tag = os.environ.get('PRODUCT_TAG', match[1])
        if self.tag != match[1]:
            raise ValueError('product tag differs from release request')
        self.sha = os.environ.get('PRODUCT_SOURCE_SHA', os.environ['GITHUB_SHA'])
        if request_tag != self.tag and 'PRODUCT_SOURCE_SHA' not in os.environ:
            self.sha = subprocess.check_output(
                ['git', 'rev-parse', 'refs/tags/' + self.tag + '^{commit}'], text=True).strip()
        self.token = os.environ['GITHUB_TOKEN']
        self.base = 'https://api.github.com/repos/' + self.repository

    def request(self, method, url, data=None, binary=False):
        if not url.startswith(('https://api.github.com/', 'https://uploads.github.com/')):
            raise ValueError('unexpected GitHub API endpoint')
        headers = {'Authorization': 'Bearer ' + self.token,
                   'Accept': 'application/octet-stream' if binary else 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28'}
        if isinstance(data, dict):
            data = json.dumps(data).encode()
            headers['Content-Type'] = 'application/json'
        elif data is not None:
            headers['Content-Type'] = 'application/octet-stream'
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        # Asset download redirects must never forward Authorization to storage.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, response_headers, newurl):
                return None
        try:
            response = urllib.request.build_opener(NoRedirect).open(request, timeout=180)
        except urllib.error.HTTPError as error:
            if binary and error.code in (301, 302, 303, 307, 308):
                location = error.headers['Location']
                if not location.startswith('https://'):
                    raise ValueError('insecure asset download redirect') from None
                with urllib.request.urlopen(location, timeout=180) as response:
                    return response.read()
            raise
        with response:
            content = response.read()
        return content if binary else json.loads(content)

    def release(self, release_id):
        release = self.request('GET', self.base + '/releases/' + str(release_id))
        if release['draft'] == self.read_only or release['tag_name'] != self.tag:
            raise ValueError('release publication state or tag belongs to another source')
        # target_commitish is metadata: when a tag exists GitHub does not use it
        # to choose source. Resolve the real immutable tag before every write.
        source = self.request('GET', self.base + '/commits/' + self.tag)
        if source.get('sha') != self.sha:
            raise ValueError('release tag belongs to another source')
        return release

    def assets(self, release_id):
        values = self.request('GET', self.base + f'/releases/{release_id}/assets?per_page=100')
        if len({v['name'] for v in values}) != len(values):
            raise ValueError('duplicate release assets')
        return {v['name']: v for v in values}

    def prepare(self):
        # The by-tag endpoint only returns published releases, never drafts.
        matches = []
        page = 1
        while True:
            releases = self.request('GET', self.base + f'/releases?per_page=100&page={page}')
            matches.extend(release for release in releases if release['tag_name'] == self.tag)
            if len(releases) < 100:
                break
            page += 1
        if len(matches) > 1:
            raise ValueError('multiple releases belong to the product tag')
        if matches:
            release = matches[0]
        else:
            if self.read_only:
                raise ValueError('readback requires an existing published release')
            source = self.request('GET', self.base + '/commits/' + self.tag)
            if source.get('sha') != self.sha:
                raise ValueError('product tag belongs to another source')
            # The canonical tag already exists. Omitting target_commitish avoids
            # asking Contents-only GITHUB_TOKEN to recreate workflow-changing commits.
            release = self.request('POST', self.base + '/releases', {
                'tag_name': self.tag,
                'name': 'Release ' + self.tag, 'draft': True,
                'body': 'Source: ' + self.sha})
        self.release(release['id'])
        with open(os.environ['GITHUB_OUTPUT'], 'a') as stream:
            stream.write('release_id=' + str(release['id']) + '\n')
            stream.write('product_tag=' + self.tag + '\nsource_sha=' + self.sha + '\n')
        print(('RELEASE_READBACK_READY' if self.read_only else 'RELEASE_DRAFT_PASS') + ' source=' + self.sha)

    def upload(self, release_id, arch):
        self.release(release_id)
        values = self.assets(release_id)
        paths = {name: Path('dist') / name for name in names(arch)}
        verify(arch, {name: path.read_bytes() for name, path in paths.items()})
        for name, path in paths.items():
            data = path.read_bytes()
            if self.read_only:
                print('RELEASE_BUILD_VERIFY_PASS name=' + name + ' sha256=' + hashlib.sha256(data).hexdigest())
                continue
            if name in values:
                if self.request('GET', values[name]['url'], binary=True) != data:
                    raise ValueError('existing asset differs; overwrite refused: ' + name)
            else:
                self.request('POST', 'https://uploads.github.com/repos/' + self.repository +
                             f'/releases/{release_id}/assets?name=' + name, data)
            print('RELEASE_ASSET_PASS name=' + name + ' sha256=' + hashlib.sha256(data).hexdigest())

    def finalize(self, release_id):
        self.release(release_id)
        assets = self.assets(release_id)
        expected = set(names('amd64') + names('arm64'))
        if set(assets) != expected:
            raise ValueError('release does not contain exactly both architecture asset sets')
        for arch in ('amd64', 'arm64'):
            verify(arch, {name: self.request('GET', assets[name]['url'], binary=True) for name in names(arch)})
        if not self.read_only:
            self.request('PATCH', self.base + '/releases/' + str(release_id), {'draft': False, 'make_latest': 'true'})
        print(('PRODUCT_BINARY_READBACK_PASS' if self.read_only else 'PRODUCT_BINARY_RELEASE_PASS') + ' tag=' + self.tag + ' source=' + self.sha)


def names(arch):
    binary = 'kubecli-' + arch
    return [binary, binary + '.sha256', binary + '.tar.gz', binary + '.tar.gz.sha256']


def verify(arch, data):
    binary = 'kubecli-' + arch
    for name in (binary, binary + '.tar.gz'):
        fields = data[name + '.sha256'].decode().strip().split()
        if len(fields) != 2 or fields[0] != hashlib.sha256(data[name]).hexdigest() or fields[1] not in (name, 'dist/' + name):
            raise ValueError('asset checksum mismatch: ' + name)
    elf = data[binary]
    if len(elf) < 20 or elf[:6] != b'\x7fELF\x02\x01' or struct.unpack('<H', elf[18:20])[0] != {'amd64': 62, 'arm64': 183}[arch]:
        raise ValueError('wrong binary architecture: ' + binary)
    with tarfile.open(fileobj=io.BytesIO(data[binary + '.tar.gz']), mode='r:gz') as archive:
        members = archive.getmembers()
        if len(members) != 1 or members[0].name != binary or not members[0].isfile() or not members[0].mode & 0o111:
            raise ValueError('unexpected binary archive content')
        if archive.extractfile(members[0]).read() != elf:
            raise ValueError('archive binary differs from standalone binary')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['prepare', 'upload', 'finalize'])
    parser.add_argument('--arch', choices=['amd64', 'arm64'])
    args = parser.parse_args()
    publisher = ReleaseAssets()
    if args.mode == 'prepare':
        publisher.prepare()
    elif args.mode == 'upload':
        if not args.arch:
            parser.error('upload requires --arch')
        publisher.upload(int(os.environ['RELEASE_ID']), args.arch)
    else:
        publisher.finalize(int(os.environ['RELEASE_ID']))


if __name__ == '__main__':
    main()
