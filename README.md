# Homelab K8s Apps

## Cluster access

This project manages the single-node K3s cluster `k3s-prod` at `192.168.0.30`.
Use the local `~/.kube/config` with context `default`:

```bash
kubectl --context default get nodes -o wide
kubectl --context default get pods --all-namespaces
kubectl --context default auth can-i '*' '*' --all-namespaces
```

Read access and administrative control were verified on 2026-12-06, including
pod logs, pod exec, and creating, updating, reading, and deleting a temporary
ConfigMap. Credentials remain in the local kubeconfig.

For node-level commands and local image imports, use the existing SSH alias `k`:

```bash
ssh k 'sudo -n k3s ctr version'
K3S_NODE=k ./scripts/build-lira.sh
```

Release scripts default to `k3s-prod`, which currently does not resolve from this
workstation; `K3S_NODE=k` selects the working SSH alias. See [AGENTS.md](AGENTS.md)
for agent access instructions and [CLAUDE.md](CLAUDE.md) for deployment patterns.

## Host health

The Proxmox host records temperatures, resource pressure, disk power-loss
counters, and boot evidence. See the [shutdown investigation and recovery
commands](docs/host-shutdown-investigation.md).

## Recovery backups

The [backup automation runbook](docs/automated-backups.md) describes nightly
encrypted recovery sets, incremental plaintext files, offline Vault copies,
restore checks, alerts and guarded retention. New schedules remain disabled
until the validation and notification gates pass. The [automation validation
report](docs/backup-automation-validation.md) tracks completed trials and live
acceptance checks.

The initial application and cluster recovery backups use encrypted repositories
on Backup and Vault, with full readback and isolated database restore checks.
See [manual operation, scope, keys, and recovery](docs/manual-recovery-backups.md).
The [2026-12-07 verification report](docs/backup-verification-2026-12-07.md)
records the snapshots, restore checks, and remaining work.
The [manual plaintext bulk snapshot](docs/plaintext-bulk-backups.md) covers
Copyparty's files, audiobooks, and ebooks separately.

Application images are [pinned by digest](docs/image-pinning.md), including
startup containers and scheduled-job templates. Local application release
scripts update their verified digest pins after importing each new build.

## Setup
```bash
make setup    # Create namespaces and secrets
make deploy   # Deploy applications
make status   # Check deployment status
```

## Home Assistant

Access at http://<node-ip>:8123
Config persisted at `/mnt/primary/k3s-storage/homeassistant-config` on the node
Uses host network for device discovery

Matter support runs in a separate, pinned Open Home Foundation Matter.js server.
See [architecture, deployment, iPhone pairing, and troubleshooting](apps/matterjs-server/README.md).

## Secrets

See secrets/secret-refs.md for 1Password setup requirements.

## Lira

Build, import, redeploy, and verify the latest Lira release:

```bash
./scripts/build-lira.sh
```

The script runs the Lira test suite, increments the app's minor version, builds
for `linux/amd64`, commits the `package.json` and `package-lock.json` version
bump, imports `lira:latest` into `k3s-prod`, pins the deployment to its digest,
and verifies the running image, `/healthz`, and Settings version. Override the defaults with
`LIRA_APP_DIR` or `K3S_NODE` when needed. The script refuses to release a dirty
app worktree unless `ALLOW_DIRTY=1` is set explicitly; the package manifests
must always start clean because their version bump is committed automatically.

## Bible

Bible is a locally built Next.js application deployed by a verified image digest
with `imagePullPolicy: Never`, following the same local-image and Tailscale Ingress
pattern as Lira. Its manifests, optional ESV secret contract, SQLite backup, and
release commands are documented in [`apps/bible/README.md`](apps/bible/README.md).

After deployment it is available only on the tailnet at
`https://bible.twin-barley.ts.net`.

## Questionable

Personal trivia app, available on the tailnet at
[questionable.twin-barley.ts.net](https://questionable.twin-barley.ts.net).
Build, import, deploy, and verify with `./scripts/build-questionable.sh`.
The read-only question catalogue is included in `questionable:latest`; no
persistent volume or secrets are needed. See
[`apps/questionable/README.md`](apps/questionable/README.md) for setup and
release details.

## Kept

Self-hosted home inventory configured for the tailnet at
[kept.twin-barley.ts.net](https://kept.twin-barley.ts.net). Its pinned release,
PostgreSQL database, persistent storage, encrypted backups, and deployment
instructions are documented in [`apps/kept/README.md`](apps/kept/README.md).
