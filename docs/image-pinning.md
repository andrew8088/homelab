# Application image pinning

Application manifests pin images by SHA-256 digest, including initialization
containers, backup/sync CronJobs, and the PostgreSQL bootstrap Job template.
Registry images use `IfNotPresent`; local applications keep `Never`. Digests
were resolved from the running containers on 2026-12-07, with cached, previously
used images supplying scheduled-job dependencies. Pinning selects the existing
code and does not request application upgrades.

The Tailscale chart is fixed at 1.96.5. Its operator and generated app proxies
have explicit image digests in `apps/tailscale-operator/values.yaml`. Live pins
are applied to the operator image and its `PROXY_IMAGE` setting; it reconciles
the generated StatefulSets. The installer reproduces these settings on a future
Helm install/upgrade. K3s-managed `kube-system` components remain managed by K3s.

## Local application releases

`build-lira.sh` and `build-questionable.sh` import their built image, verify its
configuration ID, register a matching manifest-digest alias on the node, and
update their deployment manifest before applying it. Include the manifest pin
change in the release's homelab commit. Bible uses the same helper explicitly:

```sh
python3 scripts/pin-local-image.py bible --host k \
  --expected-image-id sha256:FULL_IMAGE_CONFIGURATION_DIGEST
```

This helper expects the imported `docker.io/library/APP:latest` tag to resolve
to the exact image just built. It refuses a mismatch before tagging or editing
the manifest. The resulting image reference uses the image **manifest digest**,
which differs from Docker's image **configuration ID**. Both are verified.

During disaster recovery, import the preserved local image archive, then run the
helper with its verified original configuration ID to recreate the digest alias
before starting a `Never`-pull pod. Verify that the resulting reference matches
the restored manifest. The backup retains the local images even when their
archive originally contained only the `latest` tag.

## Updates and exceptions

For a registry upgrade, review the new release and digest, change the manifest
(or Kept's Kustomize image entry / Tailscale's Helm values), deploy, verify image
IDs and readiness, and commit. Rebuilding a local image without refreshing its
digest pin deliberately leaves the current deployment on its previous version.
An image policy alone does not make a moving tag immutable; see the
[Kubernetes image documentation](https://kubernetes.io/docs/concepts/containers/images/).

Current's application image is missing from the node and no verified manifest
digest is available. Its application container remains `current:latest` with
`Never`, and it remains unavailable. Its BusyBox startup and Alpine backup
containers are pinned. Recover or rebuild the application before pinning that
remaining image; a historical configuration ID is insufficient to invent a
working manifest reference.

Completed Jobs retain their historical Pod specifications. Only their source
templates and future CronJob executions receive new pins. Existing Secrets,
application configuration, schedules, and database contents are not changed by
the pinning patches.

The rollout uses `Recreate` temporarily for each changed application to prevent
concurrent writers sharing host paths, then restores its original strategy.
Image contents are compared with the pre-rollout running versions and readiness
is checked after each healthy application's restart. Current is a pre-existing
availability exception. Existing unready Tailscale proxies are recorded
separately from application deployment health.

## Verification on 2026-12-07

All 35 image references rendered from the application's Kustomize manifests
were checked: 34 are pinned, with Current's missing application image as the
sole exception. Live Deployment and CronJob image references/policies match the
repository. All 23 previously healthy deployments are Ready and their original
rollout strategies were restored. Restarted app and startup-container image
contents match their pre-rollout versions, including Lira.

The Tailscale operator is Ready and all 14 generated proxy StatefulSets have
pinned images. Three proxies were unready before and after this work:
`ts-freshrss-n9n27-0`, `ts-habits-cgv9b-0`, and
`ts-postgres-tailscale-z55hl-0`. These existing availability issues need separate
investigation; pinning did not introduce additional unavailable proxies.

Validation included rendering every application, server-side validation of all
image patches, the Lira release tests, local-image verification/refusal tests,
and a check that an unsafe startup image is rejected before backup changes any
workload. The updated startup-container backup guard is installed on the node.
