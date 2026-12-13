#!/usr/bin/env python3
"""Test direct spoofed-header callers with disposable non-root pods, then remove them.

Uses the existing pinned Questionable image for Node's HTTP client. The actual
Host header must be preserved; fetch implementations can silently replace it.
Only status/connection results are printed, never headers or response bodies.
"""
import argparse
import json
import shlex
from pathlib import Path
import subprocess
import uuid

K = ['/opt/homebrew/bin/kubectl', '--context', 'default']


def get(*args):
    return json.loads(subprocess.check_output([*K, *args, '-o', 'json']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials', type=Path, required=True)
    parser.add_argument('--host', default='k', help='SSH alias for proxy-network and egress checks')
    args = parser.parse_args()
    config = json.loads(args.credentials.read_text())
    pods = get('get', 'pods', '-n', 'artifacts', '-l', 'app=artifacts')['items']
    ready = [p for p in pods if not p['metadata'].get('deletionTimestamp')
             and any(c['type'] == 'Ready' and c['status'] == 'True' for c in p['status'].get('conditions', []))]
    pod, = ready
    ip = pod['status']['podIP']
    targets = [(8080, config['viewer_origin'][8:])]
    deployment = get('get', 'deployment', 'artifacts', '-n', 'artifacts')
    ports = {p['containerPort'] for c in deployment['spec']['template']['spec']['containers'] for p in c.get('ports', [])}
    if 8081 in ports:
        if not config.get('renderer_origin', '').startswith('https://'):
            raise RuntimeError('The deployed renderer requires its origin in the private configuration')
        targets.append((8081, config['renderer_origin'][8:]))
    image = get('get', 'deployment', 'questionable', '-n', 'questionable')['spec']['template']['spec']['containers'][0]['image']
    if '@sha256:' not in image:
        raise RuntimeError('Boundary test requires an existing pinned Node image')
    for host in [False, True]:
        name = 'artifacts-boundary-' + uuid.uuid4().hex[:8]
        options = [{'host': ip, 'port': port, 'path': '/',
                    'headers': {'Host': host_name, 'Tailscale-User-Login': config['owner_login']}} for port, host_name in targets]
        script = ('const http=require("node:http");Promise.all(' + json.dumps(options) + '.map(o=>new Promise(resolve=>{'
                  'const r=http.request(o,res=>{resolve({port:o.port,status:res.statusCode});res.resume()});'
                  'r.setTimeout(3000,()=>r.destroy(new Error("timeout")));'
                  'r.on("error",()=>resolve({port:o.port,blocked:true}));r.end();}))).then(r=>console.log(JSON.stringify(r)));')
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
            results = json.loads(subprocess.check_output([*K, 'logs', '-n', 'default', name], text=True))
            if len(results) != len(targets):
                raise RuntimeError('Incomplete backend boundary results')
            for result in results:
                if host:
                    if result.get('status') != 401 and result.get('blocked') is not True:
                        raise RuntimeError('Host-network caller reached a private route: HTTP ' + str(result.get('status')))
                elif result.get('blocked') is not True:
                    raise RuntimeError('Unrelated pod bypassed NetworkPolicy: HTTP ' + str(result.get('status')))
            print(('Host-network spoofed identity denied' if host else 'Unrelated pod connection blocked') + ' on all backend ports')
        finally:
            subprocess.run([*K, 'delete', 'pod', '-n', 'default', name, '--ignore-not-found',
                            '--wait=true', '--timeout=30s'], stdout=subprocess.DEVNULL, check=True)
    proxies = []
    for index, (port, host_name) in enumerate(targets):
        parent = 'artifacts' if index == 0 else 'artifacts-render'
        proxy, = get('get', 'pods', '-n', 'tailscale', '-l', 'tailscale.com/parent-resource=' + parent + ',tailscale.com/parent-resource-ns=artifacts,tailscale.com/parent-resource-type=ingress')['items']
        proxies.append({'name': proxy['metadata']['name'], 'uid': proxy['metadata']['uid'], 'ip': proxy['status']['podIP'], 'port': port})
    payload = {'ip': ip, 'targets': targets, 'proxies': proxies, 'login': config['owner_login'],
               'container': pod['status']['containerStatuses'][0]['containerID']}
    remote = r'''
import json,subprocess,sys
c=json.load(sys.stdin)
def pid(container):
 return int(json.loads(subprocess.check_output(['k3s','crictl','inspect',container.removeprefix('containerd://')]))['info']['pid'])
probe="""import http.client,json,sys
c=json.loads(sys.argv[1]);results=[]
for port,host in c['targets']:
 connection=http.client.HTTPConnection(c['ip'],port,timeout=3)
 try:
  connection.request('GET','/',headers={'Host':host,'Tailscale-User-Login':c['login']});response=connection.getresponse();response.read(4096);results.append({'port':port,'status':response.status})
 except OSError:results.append({'port':port,'blocked':True})
 finally:connection.close()
print(json.dumps(results))"""
for proxy in c['proxies']:
 live=json.loads(subprocess.check_output(['k3s','kubectl','--context','default','get','pod','-n','tailscale',proxy['name'],'-o','json']))
 assert live['metadata']['uid']==proxy['uid'] and live['status']['podIP']==proxy['ip']
 statuses=live['status']['containerStatuses'];container,=statuses
 results=json.loads(subprocess.check_output(['nsenter','-t',str(pid(container['containerID'])),'-n','python3','-c',probe,json.dumps(c)]))
 for result in results:
  if result['port']==proxy['port']:assert result.get('status')==(200 if proxy['port']==8080 else 404),'selected proxy failed its own listener'
  else:assert result.get('blocked') is True or result.get('status')==401,'proxy crossed backend ports'
print('Selected proxies reach only their own authenticated listener')
egress="""import socket
for address,port in [('192.168.0.30',6443),('1.1.1.1',443),('1.1.1.1',53)]:
 try:
  connection=socket.create_connection((address,port),3);connection.close()
 except OSError:continue
 raise RuntimeError('application egress bypassed deny policy')
print('Application API, internet and DNS egress denied')"""
subprocess.run(['nsenter','-t',str(pid(c['container'])),'-n','python3','-c',egress],check=True)
'''
    subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', args.host,
                    'sudo -n python3 -c ' + shlex.quote(remote)], input=json.dumps(payload), text=True, check=True)
    print('Boundary checks passed; disposable pods removed')


if __name__ == '__main__':
    main()
