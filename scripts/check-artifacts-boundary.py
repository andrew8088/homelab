#!/usr/bin/env python3
"""Test direct spoofed-header callers with disposable non-root pods, then remove them.

Uses the existing pinned Questionable image for Node's HTTP client. The actual
Host header must be preserved; fetch implementations can silently replace it.
Only status/connection results are printed, never headers or response bodies.
"""
import argparse
import json
from pathlib import Path
import subprocess
import uuid

K = ['/opt/homebrew/bin/kubectl', '--context', 'default']


def get(*args):
    return json.loads(subprocess.check_output([*K, *args, '-o', 'json']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials', type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.credentials.read_text())
    pods = get('get', 'pods', '-n', 'artifacts', '-l', 'app=artifacts')['items']
    ready = [p for p in pods if not p['metadata'].get('deletionTimestamp')
             and any(c['type'] == 'Ready' and c['status'] == 'True' for c in p['status'].get('conditions', []))]
    pod, = ready
    ip = pod['status']['podIP']
    image = get('get', 'deployment', 'questionable', '-n', 'questionable')['spec']['template']['spec']['containers'][0]['image']
    if '@sha256:' not in image:
        raise RuntimeError('Boundary test requires an existing pinned Node image')
    for host in [False, True]:
        name = 'artifacts-boundary-' + uuid.uuid4().hex[:8]
        options = {'host': ip, 'port': 8080, 'path': '/',
                   'headers': {'Host': config['viewer_origin'][8:], 'Tailscale-User-Login': config['owner_login']}}
        script = ('const http=require("node:http");const r=http.request(' + json.dumps(options) + ',res=>{'
                  'console.log(JSON.stringify({status:res.statusCode}));res.resume()});'
                  'r.setTimeout(3000,()=>r.destroy(new Error("timeout")));'
                  'r.on("error",()=>console.log(JSON.stringify({blocked:true})));r.end();')
        resource = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': name, 'namespace': 'default'},
                    'spec': {'restartPolicy': 'Never', 'automountServiceAccountToken': False, 'hostNetwork': host,
                             'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001,
                                                 'seccompProfile': {'type': 'RuntimeDefault'}},
                             'containers': [{'name': 'test', 'image': image, 'imagePullPolicy': 'Never',
                                             'command': ['node', '-e', script],
                                             'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}},
                                             'resources': {'requests': {'cpu': '5m', 'memory': '16Mi'},
                                                           'limits': {'cpu': '100m', 'memory': '96Mi'}}}]}}
        try:
            subprocess.run([*K, 'apply', '-f', '-'], input=json.dumps(resource), text=True, stdout=subprocess.DEVNULL, check=True)
            subprocess.run([*K, 'wait', '-n', 'default', 'pod/' + name,
                            '--for=jsonpath={.status.phase}=Succeeded', '--timeout=45s'], stdout=subprocess.DEVNULL, check=True)
            result = json.loads(subprocess.check_output([*K, 'logs', '-n', 'default', name], text=True))
            if host:
                if result.get('status') != 401 and result.get('blocked') is not True:
                    raise RuntimeError('Host-network caller reached a private route: HTTP ' + str(result.get('status')))
                print('Host-network spoofed identity denied')
            else:
                if result.get('blocked') is not True:
                    raise RuntimeError('Unrelated pod bypassed NetworkPolicy: HTTP ' + str(result.get('status')))
                print('Unrelated pod connection blocked')
        finally:
            subprocess.run([*K, 'delete', 'pod', '-n', 'default', name, '--ignore-not-found',
                            '--wait=true', '--timeout=30s'], stdout=subprocess.DEVNULL, check=True)
    print('Boundary checks passed; disposable pods removed')


if __name__ == '__main__':
    main()
