#!/usr/bin/env python3
"""Allow the bridge ports of pods with approved Kubernetes API identities."""
import json
from pathlib import Path
import subprocess
import time


ACCOUNTS = {
    "kube-system": {"coredns", "local-path-provisioner-service-account",
                    "metrics-server", "traefik", "helm-traefik", "helm-traefik-crd"},
    "tailscale": {"operator", "proxies"},
    "metrics": {"incident-history"},
}


def allowed_uids():
    fields = r'{range .items[*]}{.metadata.uid}{" "}{.metadata.namespace}{" "}{.spec.serviceAccountName}{"\n"}{end}'
    rows = subprocess.check_output(
        ["/usr/local/bin/k3s", "kubectl", "--context", "default", "get", "pods",
         "-A", "--request-timeout=8s", "-o", "jsonpath=" + fields], text=True, timeout=15)
    return {uid for uid, namespace, account in (row.split() for row in rows.splitlines())
            if account in ACCOUNTS.get(namespace, ())}


def bridge_ports(uids):
    ports = set()
    for path in Path("/var/lib/cni/results").glob("cbr0-*-eth0"):
        try:
            data = json.loads(path.read_bytes())
            if dict(data["cniArgs"]).get("K8S_POD_UID") not in uids:
                continue
            # The host can assign a different MAC after CNI writes its result.
            # Verify the live peer index in the sandbox network namespace.
            peer = subprocess.run(["/usr/bin/nsenter", "--net=" + data["netns"],
                                   "/usr/sbin/ip", "-j", "link", "show", "dev", "eth0"],
                                  capture_output=True, text=True, timeout=3)
            if peer.returncode:
                continue
            peer_index = json.loads(peer.stdout)[0]["link_index"]
            for interface in data["result"]["interfaces"]:
                name = interface["name"]
                if "sandbox" in interface or name == "cni0":
                    continue
                link = Path("/sys/class/net") / name
                index = int((link / "ifindex").read_text())
                if (link / "master").resolve().name == "cni0" and index == peer_index:
                    ports.add(index)
        except FileNotFoundError:
            continue  # CNI deleted the sandbox during this pass.
    return ports


def main():
    # CNI adds/removes a result file for each attachment. Most timer ticks
    # need only a stat. Reconcile periodically even if a change was missed.
    stamp = Path("/run/homelab-api-clients.stamp")
    generation = str(Path("/var/lib/cni/results").stat().st_mtime_ns)
    try:
        if stamp.read_text() == generation and 0 <= time.time() - stamp.stat().st_mtime < 120:
            return
    except FileNotFoundError:
        pass
    # A replacement pod gets a new interface index, even if it reuses an IP.
    ports = sorted(bridge_ports(allowed_uids()))
    rules = ["flush set bridge homelab_api clients", "flush set inet homelab_api host_sessions"]
    if ports:
        elements = ", ".join(map(str, ports))
        rules.append(f"add element bridge homelab_api clients {{ {elements} }}")
    for group in ("user.slice", "init.scope"):
        if (Path("/sys/fs/cgroup") / group).is_dir():
            rules.append(f'add element inet homelab_api host_sessions {{ "{group}" }}')
    subprocess.run(["/usr/sbin/nft", "-f", "-"], input="\n".join(rules) + "\n",
                   text=True, check=True)
    stamp.write_text(generation)


if __name__ == "__main__":
    main()
