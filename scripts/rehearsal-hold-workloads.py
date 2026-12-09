#!/usr/bin/env python3
"""Quiesce restored Kubernetes objects before allowing the offline guest's kubelet to start."""
import argparse
import json
from pathlib import Path
import subprocess
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('guest_uuid', type=uuid.UUID)
    args = parser.parse_args()
    if uuid.UUID(Path('/sys/class/dmi/id/product_uuid').read_text().strip()) != args.guest_uuid:
        raise RuntimeError('Rehearsal guest identity mismatch')
    if {p.name for p in Path('/sys/class/net').iterdir()} != {'lo', 'rehearsal0'}:
        raise RuntimeError('Unexpected network interface in offline guest')
    kubectl = ['/opt/homelab-rehearsal/k3s', 'kubectl', '--kubeconfig', '/run/homelab-rehearsal-kubeconfig',
               '--context', 'default', '--request-timeout=45s']

    def items(kind):
        return json.loads(subprocess.check_output(kubectl + ['get', kind, '-A', '-o', 'json']))['items']

    def change(kind, obj, *action):
        meta = obj['metadata']
        command = [*kubectl, '-n', meta['namespace'], action[0], kind, meta['name'], *action[1:]]
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)

    for kind, patch in [
        ('cronjob', {'spec': {'suspend': True}}),
        ('daemonset', {'spec': {'template': {'spec': {'nodeSelector': {'homelab.invalid/disabled': 'true'}}}}}),
    ]:
        for obj in items(kind):
            change(kind, obj, 'patch', '--type=merge', '-p', json.dumps(patch))
    for kind in ['horizontalpodautoscaler', 'job']:
        for obj in items(kind):
            change(kind, obj, 'delete', '--wait=false')
    for kind in ['deployment', 'statefulset', 'replicaset', 'replicationcontroller']:
        for obj in items(kind):
            change(kind, obj, 'scale', '--replicas=0')
    for pod in items('pod'):
        change('pod', pod, 'delete', '--force', '--grace-period=0', '--wait=false')
    for kind in ['deployment', 'statefulset', 'replicaset', 'replicationcontroller']:
        if any(obj['spec']['replicas'] for obj in items(kind)):
            raise RuntimeError('Replica intent changed in isolated guest')
    if not all(c['spec'].get('suspend') is True for c in items('cronjob')):
        raise RuntimeError('Restored CronJob is active')
    if any(d['spec']['template']['spec'].get('nodeSelector', {}).get('homelab.invalid/disabled') != 'true'
           for d in items('daemonset')):
        raise RuntimeError('Restored DaemonSet is eligible')
    if any(items(kind) for kind in ['pod', 'job', 'horizontalpodautoscaler']):
        raise RuntimeError('Restored workload still eligible to run')
    print('All restored workloads held before agent startup')


if __name__ == '__main__':
    main()
