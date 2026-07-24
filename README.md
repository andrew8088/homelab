# Homelab K8s Apps

## Setup
```bash
make setup    # Create namespaces and secrets
make deploy   # Deploy applications
make status   # Check deployment status
```

## Home Assistant

Access at http://<node-ip>:8123
Config persisted in PVC
Uses host network for device discovery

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
