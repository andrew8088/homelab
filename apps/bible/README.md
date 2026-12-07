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

`bible-backup` creates a transactionally consistent, compressed SQLite backup
each night in `/mnt/primary/k3s-storage/files/backups/bible` and retains 30
days.

To restore, scale the Deployment to zero, verify the selected gzip archive,
decompress it to a temporary file, run
`sqlite3 temporary.sqlite 'PRAGMA integrity_check;'`, replace `bible.sqlite`, preserve ownership
`1001:1001`, and scale back to one. Keep the replaced database until the app's
readiness and a saved Study entry have both been verified.
