"""Exercise immutable Release uploads, source identity and archive verification."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('release_assets', ROOT/'.github/scripts/release_assets.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture(arch):
    name = 'kubecli-' + arch
    binary = bytearray(24);binary[:6] = b'\x7fELF\x02\x01'
    binary[18:20] = struct.pack('<H', {'amd64':62, 'arm64':183}[arch])
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz') as archive:
        member = tarfile.TarInfo(name);member.size=len(binary);member.mode=0o755
        archive.addfile(member, io.BytesIO(binary))
    values = {name:bytes(binary), name+'.tar.gz':stream.getvalue()}
    for key, data in list(values.items()):
        values[key+'.sha256'] = (hashlib.sha256(data).hexdigest()+'  dist/'+key+'\n').encode()
    return values


class ReleaseAssetsContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {'GITHUB_REPOSITORY':'fixture/repo',
            'GITHUB_REF_NAME':'v0.1.12','GITHUB_SHA':'a'*40,'GITHUB_TOKEN':'fixture',
            'GITHUB_OUTPUT':str(Path(self.temp.name)/'output')})
        self.env.start();self.addCleanup(self.env.stop)
        self.publisher = module.ReleaseAssets()
        self.release = {'id':1,'draft':True,'tag_name':'v0.1.12','target_commitish':'a'*40}

    def test_both_architectures_validate_and_wrong_arch_checksum_or_archive_refuses(self):
        for arch in ('amd64','arm64'):
            data=fixture(arch);module.verify(arch,data)
            name='kubecli-'+arch
            with self.assertRaisesRegex(ValueError,'checksum'):
                module.verify(arch,{**data,name:data[name]+b'changed'})
            altered=bytearray(data[name]);altered[18:20]=b'\x00\x00'
            bad={**data,name:bytes(altered),name+'.sha256':(hashlib.sha256(altered).hexdigest()+'  '+name).encode()}
            with self.assertRaisesRegex(ValueError,'architecture'):module.verify(arch,bad)
            raw=io.BytesIO()
            with tarfile.open(fileobj=raw,mode='w:gz') as archive:
                entry=tarfile.TarInfo('../escape');entry.mode=0o755;archive.addfile(entry)
            bad={**data,name+'.tar.gz':raw.getvalue(),name+'.tar.gz.sha256':(hashlib.sha256(raw.getvalue()).hexdigest()+'  '+name+'.tar.gz').encode()}
            with self.assertRaisesRegex(ValueError,'archive'):module.verify(arch,bad)

    def test_source_and_published_release_refuse_before_writes(self):
        for change in ({'draft':False},{'tag_name':'other'}):
            with patch.object(self.publisher,'request',return_value={**self.release,**change}) as api:
                with self.assertRaisesRegex(ValueError,'another source'):self.publisher.finalize(1)
                self.assertEqual(api.call_count,1)

    def test_prepare_only_creates_when_listing_proves_absence_and_emits_source_bound_id(self):
        with patch.object(self.publisher,'request',side_effect=[[],{'sha':'a'*40},self.release,self.release,{'sha':'a'*40}]) as api:
            self.publisher.prepare()
            self.assertEqual(api.call_args_list[2].args[0],'POST')
            self.assertNotIn('target_commitish',api.call_args_list[2].args[2])
        self.assertEqual(Path(os.environ['GITHUB_OUTPUT']).read_text(),'release_id=1\nproduct_tag=v0.1.12\nsource_sha='+'a'*40+'\n')
        denied=urllib.error.HTTPError('https://api.github.com/fixture',403,'denied',{},None)
        with patch.object(self.publisher,'request',side_effect=denied) as api:
            with self.assertRaises(urllib.error.HTTPError):self.publisher.prepare()
            self.assertEqual(api.call_count,1)

    def test_prepare_reuses_existing_draft_without_by_tag_lookup_or_creation(self):
        with patch.object(self.publisher,'request',side_effect=[[self.release],self.release,{'sha':'a'*40}]) as api:
            self.publisher.prepare()
            self.assertTrue(all(call.args[0]=='GET' for call in api.call_args_list))
            self.assertIn('/releases?per_page=100&page=1',api.call_args_list[0].args[1])

    def test_prepare_paginates_and_refuses_duplicate_or_incompatible_releases(self):
        unrelated=[{**self.release,'id':n+2,'tag_name':'other-'+str(n)} for n in range(100)]
        with patch.object(self.publisher,'request',side_effect=[unrelated,[self.release],self.release,{'sha':'a'*40}]) as api:
            self.publisher.prepare()
            self.assertIn('page=2',api.call_args_list[1].args[1])
        for values in ([self.release,self.release], [{**self.release,'draft':False}]):
            with patch.object(self.publisher,'request',side_effect=[values,values[0]]) as api:
                with self.assertRaises(ValueError):self.publisher.prepare()
                self.assertTrue(all(call.args[0]=='GET' for call in api.call_args_list))

    def test_finalize_requires_exact_complete_sets_and_validates_downloaded_bytes(self):
        data={**fixture('amd64'),**fixture('arm64')}
        assets={k:{'name':k,'url':'https://api.github.com/'+k} for k in data}
        def api(method,url,payload=None,**kwargs):
            if method=='PATCH':return self.release
            return data[url.rsplit('/',1)[1]]
        with patch.object(self.publisher,'release',return_value=self.release),patch.object(self.publisher,'assets',return_value=assets),patch.object(self.publisher,'request',side_effect=api) as call:
            self.publisher.finalize(1)
            self.assertEqual(call.call_args.args[0],'PATCH')
        for incomplete in ({}, {**assets,'unexpected':{}}):
            with patch.object(self.publisher,'release'),patch.object(self.publisher,'assets',return_value=incomplete),patch.object(self.publisher,'request') as call:
                with self.assertRaisesRegex(ValueError,'exactly'):self.publisher.finalize(1)
                call.assert_not_called()
        data['kubecli-arm64']+=b'corruption'
        with patch.object(self.publisher,'release'),patch.object(self.publisher,'assets',return_value=assets),patch.object(self.publisher,'request',side_effect=api) as call:
            with self.assertRaisesRegex(ValueError,'checksum'):self.publisher.finalize(1)
            self.assertFalse(any(c.args[0]=='PATCH' for c in call.call_args_list))

    def test_upload_checks_existing_bytes_and_never_overwrites(self):
        data=fixture('amd64');base=Path(self.temp.name);(base/'dist').mkdir()
        for name,value in data.items():(base/'dist'/name).write_bytes(value)
        original=Path.cwd();os.chdir(base);self.addCleanup(os.chdir,original)
        with patch.object(self.publisher,'release'),patch.object(self.publisher,'assets',return_value={}),patch.object(self.publisher,'request',return_value={}) as api:
            self.publisher.upload(1,'amd64');self.assertEqual(api.call_count,4)
        assets={k:{'url':'https://api.github.com/'+k} for k in data}
        with patch.object(self.publisher,'release'),patch.object(self.publisher,'assets',return_value=assets),patch.object(self.publisher,'request',side_effect=lambda method,url,**kw:data[url.rsplit('/',1)[1]]) as api:
            self.publisher.upload(1,'amd64');self.assertTrue(all(c.args[0]=='GET' for c in api.call_args_list))
        with patch.object(self.publisher,'release'),patch.object(self.publisher,'assets',return_value=assets),patch.object(self.publisher,'request',return_value=b'different'):
            with self.assertRaisesRegex(ValueError,'overwrite refused'):self.publisher.upload(1,'amd64')

    def test_build_revision_uses_original_immutable_product_tag(self):
        with patch.dict(os.environ, {'GITHUB_REF_NAME':'v0.1.12+build.1'}), patch.object(module.subprocess,'check_output',return_value='b'*40+'\n') as git:
            publisher=module.ReleaseAssets()
            self.assertEqual(publisher.tag,'v0.1.12')
            self.assertEqual(publisher.sha,'b'*40)
            self.assertEqual(git.call_args.args[0],['git','rev-parse','refs/tags/v0.1.12^{commit}'])
        with patch.dict(os.environ, {'GITHUB_REF_NAME':'unexpected'}):
            with self.assertRaisesRegex(ValueError,'invalid'):module.ReleaseAssets()
        with patch.dict(os.environ, {'PRODUCT_TAG':'v0.1.11'}):
            with self.assertRaisesRegex(ValueError,'differs'):module.ReleaseAssets()

    def test_untrusted_api_endpoint_refuses_without_network(self):
        with self.assertRaisesRegex(ValueError,'unexpected'):self.publisher.request('GET','https://example.org/file')

    def test_actual_tag_identity_is_required_even_when_release_metadata_matches(self):
        with patch.object(self.publisher,'request',side_effect=[self.release,{'sha':'b'*40}]) as api:
            with self.assertRaisesRegex(ValueError,'another source'):self.publisher.upload(1,'amd64')
            self.assertTrue(all(c.args[0]=='GET' for c in api.call_args_list))
        # Existing-tag Release metadata may name the default branch. The tag
        # itself, rather than that ignored creation parameter, proves identity.
        with patch.object(self.publisher,'request',side_effect=[{**self.release,'target_commitish':'master'},{'sha':'a'*40}]):
            self.publisher.release(1)

    def test_readback_builds_and_verifies_both_architectures_without_any_api_write(self):
        with patch.dict(os.environ,{'GITHUB_REF_NAME':'verify-product-v0.1.12-contract'}), \
                patch.object(module.subprocess,'check_output',return_value='a'*40):
            publisher=module.ReleaseAssets()
        data={**fixture('amd64'),**fixture('arm64')}
        published={**self.release,'draft':False,'target_commitish':'master'}
        assets=[{'name':n,'url':'https://api.github.com/fixture/'+n} for n in data]
        def api(method,url,*args,**kwargs):
            self.assertEqual(method,'GET','readback must never create/upload/publish')
            if '/releases?' in url:return [published]
            if '/commits/' in url:return {'sha':'a'*40}
            if '/assets?' in url:return assets
            if '/fixture/' in url and url.rsplit('/',1)[1] in data:return data[url.rsplit('/',1)[1]]
            return published
        root=Path(self.temp.name);(root/'dist').mkdir()
        for name,value in data.items():(root/'dist'/name).write_bytes(value)
        original=Path.cwd();os.chdir(root);self.addCleanup(os.chdir,original)
        with patch.object(publisher,'request',side_effect=api):
            publisher.prepare()
            for arch in ('amd64','arm64'):publisher.upload(1,arch)
            publisher.finalize(1)
        with patch.object(publisher,'request',return_value=[]) as call:
            with self.assertRaisesRegex(ValueError,'existing published'):publisher.prepare()
            self.assertEqual(call.call_count,1)


class GatewayReleaseApplicabilityContracts(unittest.TestCase):
    def test_only_exact_version_and_qualified_validator_deltas_reuse_original_run(self):
        spec = importlib.util.spec_from_file_location('gateway_evidence_release', ROOT/'tests/helpers/gateway-evidence.py')
        gateway = importlib.util.module_from_spec(spec);spec.loader.exec_module(gateway)
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);(base/'tests/evidence').mkdir(parents=True);(base/'common').mkdir()
            original=base/'original.py';original.write_text('v = field(default="v0.1.11")\n')
            current=base/'common/constants.py';current.write_text('v = field(default="v0.1.12")\n')
            log=base/'checks.log';log.write_text('RELEASE_APPLICABILITY_CONTRACTS_PASS\n')
            before={'common/constants.py':gateway.digest(original),'tests/helpers/gateway-evidence.py':'a'*64}
            after={'common/constants.py':gateway.digest(current),'tests/helpers/gateway-evidence.py':'b'*64}
            import json
            proof={'kind':'product-version-only','before':before,'after':after,
                   'baseline_constants':str(original),'from_version':'v0.1.11','to_version':'v0.1.12',
                   'contracts':{'path':str(log),'sha256':gateway.digest(log),'rc':0}}
            path=base/'tests/evidence/gateway-release-applicability.json';path.write_text(json.dumps(proof))
            with patch.object(gateway,'ROOT',base):
                self.assertTrue(gateway.compatible_inputs(before,after))
                self.assertFalse(gateway.compatible_inputs(before,{**after,'roles/gateway.py':'c'*64}))
                current.write_text(current.read_text()+'unexpected = True\n')
                proof['after']['common/constants.py']=gateway.digest(current);path.write_text(json.dumps(proof))
                self.assertFalse(gateway.compatible_inputs(before,proof['after']))
                current.write_text('v = field(default="v0.1.12")\n')
                proof['after']=after;path.write_text(json.dumps(proof));log.write_text('changed')
                self.assertFalse(gateway.compatible_inputs(before,after))
