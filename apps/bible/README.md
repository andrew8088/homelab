# Bible deployment

The app is exposed only through the Tailscale Kubernetes Operator at
`https://bible.twin-barley.ts.net`. The Ingress uses the short hostname
`bible`, matching the established Lira pattern; Tailscale supplies the tailnet
suffix and certificate.

The app runs as one replica with a SQLite database at
`/mnt/primary/k3s-storage/bible-data/bible.sqlite`. The Tailscale Ingress is the
only external route.

## Build and deploy

Run the application checks, build `/Users/andrew/code/bible` for the k3s node,
and import the exact tag expected by the manifest:

```sh
cd /Users/andrew/code/bible
npm run check
npm run test:e2e
docker build --platform linux/amd64 -t bible:latest .
docker save bible:latest | ssh k "sudo k3s ctr images import -"
IMAGE_ID="$(docker image inspect --format '{{.Id}}' bible:latest)"
python3 /Users/andrew/code/homelab/scripts/pin-local-image.py bible \
  --host k --expected-image-id "$IMAGE_ID"
```

Then apply the manifests and force a rollout:

```sh
cd /Users/andrew/code/homelab
./scripts/deploy.sh bible
kubectl rollout restart deployment/bible -n bible
kubectl rollout status deployment/bible -n bible --timeout=120s
```

The helper verifies the imported image and updates the deployment to its exact
digest before applying it. Keep this manifest change with the release. The
deployment uses `imagePullPolicy: Never`; the digest reference must be registered
on the node, including when recovering its image archive from backup.

Verify both probes after the rollout:

```sh
kubectl get pods -n bible
kubectl get ingress -n bible
kubectl port-forward -n bible service/bible 3000:80
```

With the port-forward running, use a second terminal:

```sh
curl --fail http://127.0.0.1:3000/healthz
curl --fail http://127.0.0.1:3000/readyz
```

## Optional ESV secret

ESV is optional. To enable it, create a 1Password item named `bible-secrets` in
the `homelab` vault, tag it `bible`, and add a field named `ESV_API_TOKEN`.
Without that secret, KJV and all study tools remain available.

## Backup and restore

The central nightly pauses Bible and captures `files/bible-data/bible.sqlite` and its SQLite sidecars in the encrypted app snapshot. Backup keeps 14 daily, 8 weekly and 12 monthly app points. Vault keeps four recent successful points and three monthly points. The legacy gzip exports remain under `/mnt/primary/k3s-storage/files/backups/bible`.

1. Select a passed run from `/mnt/backup/homelab-backup-state/app-backup/<run>.json` or `app-vault/<run>.json`. Use its full snapshot ID and the matching destination’s repository and credential. Follow the [automated backup runbook](../../docs/automated-backups.md) and [recovery instructions](../../docs/manual-recovery-backups.md).
2. Restore to an empty private directory. Include the snapshot’s `files/bible-data`, `file-manifest.json` and `capture.json`. Compare the database and sidecar hashes to the sealed manifest. On a disposable copy run `PRAGMA integrity_check`, compare table counts with the capture, and start the captured pinned Bible image as `1001:1001` on isolated loopback with the copy mounted at `/data`. Check `/healthz`, `/readyz` and a known saved Study entry.
3. For production recovery, check the backup lock and pause journal, then scale Bible to zero and wait for its Pod to exit. Preserve the entire existing database directory, including sidecars. Install a separate verified copy at the original path with ownership `1001:1001`. Scale back to one and verify both probes and the saved entry before disposing of the old files.

For rollback, retrieve the previous CronJob with `git show a35ae21c981c5d75683efd2dfb7ff3eaa1d17751:apps/bible/backup-cronjob.yaml`. Set `spec.suspend: true` before applying it to context `default`. Verify the protected gzip exports and schedule before unsuspending. A catch-up Job can run immediately and resume 30-day pruning.
