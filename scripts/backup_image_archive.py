"""Preserve exact public OCI images despite missing compressed cache blobs.

Fetches only immutable SHA-256 objects from its public Docker repository into
backup scratch. Never pulls or changes an image in the production runtime.
"""
import hashlib
import io
import json
import re
from pathlib import Path
import subprocess
import tarfile
import urllib.request

import backup_fs as fs

REPOSITORY = 'rancher/mirrored-metrics-server'


def image_reference(value):
    """CRI accepts tag@digest shorthand; ctr requires the canonical digest alias."""
    fs.require(value.count('@') == 1, 'Pinned image digest is required')
    name, digest = value.split('@')
    fs.require(re.fullmatch(r'sha256:[a-f0-9]{64}', digest), 'Invalid image digest')
    if name.rfind(':') > name.rfind('/'):
        name = name.rsplit(':', 1)[0]
    parts = name.split('/')
    if len(parts) == 1:
        name = 'docker.io/library/' + name
    elif '.' not in parts[0] and ':' not in parts[0] and parts[0] != 'localhost':
        name = 'docker.io/' + name
    return name + '@' + digest


def missing_groups(entries):
    available = set(subprocess.check_output(['k3s', 'ctr', 'content', 'list', '-q'], text=True).splitlines())
    cache = {}
    def missing(descriptor):
        digest = descriptor['digest']
        if digest in cache:
            return cache[digest]
        if digest not in available:
            return True
        if 'manifest' not in descriptor['mediaType'] and 'index' not in descriptor['mediaType']:
            return False
        value = json.loads(subprocess.check_output(['k3s', 'ctr', 'content', 'get', digest]))
        children = value.get('manifests')
        if children is not None:
            children = [d for d in children if d.get('platform', {}).get('os') == 'linux'
                        and d.get('platform', {}).get('architecture') == 'amd64']
            fs.require(len(children) == 1, 'Expected one Linux/amd64 manifest')
        else:
            children = [value['config'], *value['layers']]
        cache[digest] = any(missing(child) for child in children)
        return cache[digest]
    roots = {row[2] for row in entries if missing({'digest': row[2], 'mediaType': row[1]})}
    result = {}
    for root in sorted(roots):
        rows = [r[:3] for r in entries if r[2] == root]
        named = next((r[0] for r in rows if r[0].startswith(('docker.io/', 'ghcr.io/'))), None)
        fs.require(named is not None, 'Missing image blobs need a supported public registry reference')
        registry, name = named.split('/', 1)
        repository = name.split('@', 1)[0].split(':', 1)[0]
        result[root] = {'entries': rows, 'registry': registry, 'repository': repository}
    return result


def archive(entries, target, repository=REPOSITORY, registry='docker.io'):
    fs.require(not target.exists(), 'Image archive target already exists')
    fs.require(registry in ['docker.io', 'ghcr.io'] and re.fullmatch(r'[a-z0-9._/-]+', repository), 'Unsupported public registry repository')
    token = None
    blobs, descriptors = {}, []

    def content(descriptor):
        nonlocal token
        digest = descriptor['digest']
        fs.require(digest.startswith('sha256:') and len(digest) == 71, 'Invalid image blob digest')
        if digest in blobs:
            return blobs[digest]
        result = subprocess.run(['k3s', 'ctr', 'content', 'get', digest], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        data = result.stdout if result.returncode == 0 else None
        if data is None:
            if token is None:
                url = ('https://auth.docker.io/token?service=registry.docker.io' if registry == 'docker.io'
                       else 'https://ghcr.io/token?service=ghcr.io') + '&scope=repository:' + repository + ':pull'
                with urllib.request.urlopen(url, timeout=30) as response:
                    token = json.load(response)['token']
            kind = 'manifests' if 'manifest' in descriptor['mediaType'] or 'index' in descriptor['mediaType'] else 'blobs'
            host = 'registry-1.docker.io' if registry == 'docker.io' else registry
            url = 'https://' + host + '/v2/' + repository + '/' + kind + '/' + digest
            request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token,
                'Accept': descriptor['mediaType']})
            with urllib.request.urlopen(request, timeout=120) as response:
                data = response.read()
        fs.require(hashlib.sha256(data).hexdigest() == digest[7:], 'Image blob SHA-256 mismatch')
        if 'size' in descriptor:
            fs.require(len(data) == descriptor['size'], 'Image blob size mismatch')
        blobs[digest] = data
        return data

    visited = set()
    def visit(descriptor):
        data = content(descriptor)
        if descriptor['digest'] in visited:
            return
        visited.add(descriptor['digest'])
        media = descriptor['mediaType']
        if 'manifest' not in media and 'index' not in media:
            return
        value = json.loads(data)
        if 'manifests' in value:
            selected = [d for d in value['manifests'] if d.get('platform', {}).get('os') == 'linux'
                        and d.get('platform', {}).get('architecture') == 'amd64']
            fs.require(len(selected) == 1, 'Expected one Linux/amd64 image manifest')
            visit(selected[0])
        else:
            fs.require('config' in value and 'layers' in value, 'Malformed OCI manifest')
            content(value['config'])
            for layer in value['layers']:
                content(layer)

    for ref, media, digest in entries:
        root = {'mediaType': media, 'digest': digest}
        data = content(root)
        root['size'] = len(data)
        visit(root)
        descriptors.append({**root, 'annotations': {'io.containerd.image.name': ref,
                                                   'org.opencontainers.image.ref.name': ref}})
    index = json.dumps({'schemaVersion': 2, 'mediaType': 'application/vnd.oci.image.index.v1+json',
                        'manifests': descriptors}).encode()
    with tarfile.open(target, 'x') as output:
        def add(name, data):
            info = tarfile.TarInfo(name)
            info.mode, info.size = 0o600, len(data)
            output.addfile(info, io.BytesIO(data))
        add('oci-layout', b'{"imageLayoutVersion":"1.0.0"}')
        add('index.json', index)
        for digest, data in sorted(blobs.items()):
            add('blobs/sha256/' + digest[7:], data)
    return {'sha256': fs.digest_file(target), 'images': [r[0] for r in entries], 'blobs': len(blobs),
            'platform': 'linux/amd64', 'registry_repository': registry + '/' + repository,
            'all_blob_digests_verified': True, 'production_runtime_modified': False}
