# Homelab cluster management

This repository manages the homelab K3s cluster. Read `CLAUDE.md` for the
established deployment, storage, secrets, and Tailscale exposure patterns.

## Cluster access

- Local Kubernetes CLI: `/opt/homebrew/bin/kubectl`.
- Kubeconfig: `~/.kube/config`; context: `default`.
- API endpoint: `https://192.168.0.30:6443`.
- Node: `k3s-prod`, a single control-plane node at `192.168.0.30`.
- Use `kubectl --context default ...` explicitly to target this cluster.
- Credentials support cluster-wide administration. Keep credentials in the
  local kubeconfig; never copy them or Secret values into the repository.
- If the execution sandbox reports `connect: operation not permitted`, use
  the tool's network permission escalation for the required cluster command.
  This error alone does not indicate a broken cluster or kubeconfig.

## Node access and releases

- Working local SSH alias: `k` (`k3s@192.168.0.30`).
- `ssh -o BatchMode=yes -o ConnectTimeout=10 k 'sudo -n k3s ctr version'`
  verifies noninteractive container runtime access.
- Release scripts default to SSH hostname `k3s-prod`, which does not currently
  resolve from this workstation. Set `K3S_NODE=k` when invoking those scripts,
  for example `K3S_NODE=k ./scripts/build-lira.sh`.
- Follow each application's README for deployment and verification. Inspect
  release scripts before running them; some also commit application versions.

## Verified access

On 2026-12-06, API readiness, node and workload reads, cluster-wide admin
authorization, pod logs, pod exec, and temporary ConfigMap create/update/read/
delete all succeeded. The temporary ConfigMap was removed. SSH and passwordless
`sudo k3s ctr` access also succeeded through `k`. Recheck live state as needed;
these results are a baseline, not a guarantee of future availability.
