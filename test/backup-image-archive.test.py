#!/usr/bin/env python3
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import backup_image_archive as image


class Archive(unittest.TestCase):
    def test_runtime_references_are_canonical_digest_aliases(self):
        sha='sha256:'+'a'*64
        for value,expected in [('postgres:17@'+sha,'docker.io/library/postgres@'+sha),
             ('pgvector/pgvector:v1@'+sha,'docker.io/pgvector/pgvector@'+sha),
             ('ghcr.io/immich-app/postgres:v1@'+sha,'ghcr.io/immich-app/postgres@'+sha),
             ('registry.local:5000/app:v1@'+sha,'registry.local:5000/app@'+sha)]:
            self.assertEqual(image.image_reference(value),expected)
        with self.assertRaises(RuntimeError):image.image_reference('postgres:latest')
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.target=Path(self.temp.name)/'images.tar'
        self.blobs={}
        def desc(value,media):
            data=value if isinstance(value,bytes) else json.dumps(value).encode()
            digest='sha256:'+hashlib.sha256(data).hexdigest();self.blobs[digest]=data
            return {'digest':digest,'size':len(data),'mediaType':media}
        self.layer=desc(b'compressed image layer','application/vnd.oci.image.layer.v1.tar+gzip')
        config=desc(b'{}','application/vnd.oci.image.config.v1+json')
        manifest=desc({'schemaVersion':2,'config':config,'layers':[self.layer]},'application/vnd.oci.image.manifest.v1+json')
        manifest['platform']={'os':'linux','architecture':'amd64'}
        self.root=desc({'schemaVersion':2,'manifests':[manifest,{'digest':'sha256:'+'f'*64,'platform':{'os':'linux','architecture':'arm64'}}]},'application/vnd.oci.image.index.v1+json')
        self.entries=[['docker.io/rancher/mirrored-metrics-server:v0.8.0',self.root['mediaType'],self.root['digest']]]
        self.calls=[]
    def tearDown(self):self.temp.cleanup()
    def runtime(self,args,**kwargs):
        self.calls.append(args)
        self.assertEqual(args[:4],['k3s','ctr','content','get'])
        data=self.blobs.get(args[4]);return SimpleNamespace(returncode=0 if data is not None else 1,stdout=data or b'')
    def perform(self,urlopen=None):
        with patch.object(image.subprocess,'run',side_effect=self.runtime),patch.object(image.fs,'digest_file',side_effect=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()):
            if urlopen:
                with patch.object(image.urllib.request,'urlopen',side_effect=urlopen):return image.archive(self.entries,self.target)
            with patch.object(image.urllib.request,'urlopen',side_effect=AssertionError('unexpected network access')):return image.archive(self.entries,self.target)
    def test_exact_local_blobs_and_only_selected_platform(self):
        result=self.perform();self.assertTrue(result['all_blob_digests_verified'])
        with tarfile.open(self.target) as archive:
            for member in archive.getmembers():
                if member.name.startswith('blobs/sha256/'):
                    self.assertEqual(hashlib.sha256(archive.extractfile(member).read()).hexdigest(),member.name.rsplit('/',1)[1])
            index=json.load(archive.extractfile('index.json'))
            self.assertEqual(index['manifests'][0]['digest'],self.root['digest'])
    def test_missing_blob_fetched_from_exact_public_repository(self):
        data=self.blobs.pop(self.layer['digest']);urls=[]
        def get(request,**kwargs):
            url=request if isinstance(request,str) else request.full_url;urls.append(url)
            if url.startswith('https://auth.docker.io/'):return io.BytesIO(b'{"token":"fixture-token"}')
            self.assertEqual(url,'https://registry-1.docker.io/v2/rancher/mirrored-metrics-server/blobs/'+self.layer['digest'])
            return io.BytesIO(data)
        self.assertTrue(self.perform(get)['all_blob_digests_verified']);self.assertEqual(len(urls),2)
    def test_corrupt_remote_blob_is_rejected_before_archive_exists(self):
        self.blobs.pop(self.layer['digest'])
        def get(request,**kwargs):return io.BytesIO(b'{"token":"fixture"}' if isinstance(request,str) else b'bad content')
        with self.assertRaisesRegex(RuntimeError,'SHA-256 mismatch'):self.perform(get)
        self.assertFalse(self.target.exists())
    def test_existing_target_cannot_be_overwritten(self):
        self.target.write_bytes(b'keep')
        with self.assertRaisesRegex(RuntimeError,'already exists'):self.perform()
        self.assertEqual(self.target.read_bytes(),b'keep')
    def test_missing_layer_group_keeps_original_image_aliases(self):
        def output(args,**kwargs):
            if args[-2:]==['list','-q']:
                return '\n'.join(d for d in self.blobs if d!=self.layer['digest'])+'\n'
            return self.blobs[args[-1]]
        with patch.object(image.subprocess,'check_output',side_effect=output):
            groups=image.missing_groups(self.entries)
        self.assertEqual(groups[self.root['digest']]['repository'],'rancher/mirrored-metrics-server')
        self.assertEqual(groups[self.root['digest']]['entries'],self.entries)
    def test_complete_image_does_not_need_public_registry_fallback(self):
        def output(args,**kwargs):
            if args[-2:]==['list','-q']:return '\n'.join(self.blobs)+'\n'
            return self.blobs[args[-1]]
        with patch.object(image.subprocess,'check_output',side_effect=output):
            self.assertEqual(image.missing_groups(self.entries),{})


if __name__=='__main__':unittest.main()
