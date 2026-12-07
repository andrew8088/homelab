# Questionable

Personal five-clue trivia app, available on the tailnet at
[questionable.twin-barley.ts.net](https://questionable.twin-barley.ts.net).

Source: `/Users/andrew/code/questionable` (a sibling of the homelab repo).
This directory is the canonical Kubernetes configuration.

## Release

Install the browser test dependency once in the application checkout:

```sh
cd /Users/andrew/code/questionable
npm ci
npx playwright install chromium
```

Then build, import, deploy, and verify:

```sh
cd /Users/andrew/code/homelab
./scripts/build-questionable.sh
```

The script installs locked development dependencies, runs the default checks,
builds `linux/amd64`, imports `questionable:latest` into `k3s-prod`, updates the
verified digest pin, applies these manifests, and restarts the Deployment. It
verifies the running image ID, both health endpoints, and a five-clue category from inside the pod. It does not
change application versions or create commits. Commit the updated homelab image
pin with the release. Local source changes are included in the
build; inspect them before releasing.

Overrides: `QUESTIONABLE_APP_DIR`, `K3S_NODE`, and `KUBE_CONTEXT` (defaults:
sibling `questionable` directory, `k3s-prod`, `default`). Import the image on
every eligible node if the cluster expands beyond one node.

## Runtime

One non-root container, port 3000, local image pinned by digest with
`imagePullPolicy: Never`, ClusterIP Service, and Tailscale operator Ingress with short hostname
`questionable`. The operator supplies the `twin-barley.ts.net` suffix and TLS.
Access is restricted by the existing tailnet controls; the app has no sign-in.

The catalogue is baked into the image and opened read-only. There is no saved
progress, writable volume, secret, database migration, or backup job. The
container filesystem is read-only and all Linux capabilities are dropped.

`/healthz` checks liveness; `/readyz` also reads the catalogue. For an ingress
check from a tailnet-connected device:

```sh
curl --fail https://questionable.twin-barley.ts.net/readyz
```

To apply configuration alone without rebuilding or syncing secrets:

```sh
kubectl --context default apply -k apps/questionable
```

Importing a new `:latest` image alone leaves the pinned Deployment unchanged.
The release script registers a verified digest alias and updates the manifest.
Preserve older images or their backup archives so earlier digest pins remain
available for rollback and recovery.
