# Homelab K8s Apps

## Host health

The Proxmox host records temperatures, resource pressure, disk power-loss
counters, and boot evidence. See the [shutdown investigation and recovery
commands](docs/host-shutdown-investigation.md).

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
bump, imports `lira:latest` into `k3s-prod`, restarts the deployment, and verifies
the running image, `/healthz`, and Settings version. Override the defaults with
`LIRA_APP_DIR` or `K3S_NODE` when needed. The script refuses to release a dirty
app worktree unless `ALLOW_DIRTY=1` is set explicitly; the package manifests
must always start clean because their version bump is committed automatically.

## Bible

Bible is a locally built Next.js application deployed from `bible:latest` with
`imagePullPolicy: Never`, following the same local-image and Tailscale Ingress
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
