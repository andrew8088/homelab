# Artifacts stage 1 pilot

Source lives in the sibling `artifacts` repository. The current pilot supports
private Markdown and five scoped MCP tools. HTML, media uploads and saved state
are still disabled. See its `docs/implementation.md` for the phased checklist.

One token-free, non-root, read-only-root pod holds an exclusive flock on
`/mnt/primary/k3s-storage/artifacts-data/.artifacts.lock`. `Recreate` and the
required `Directory` hostPath prevent overlapping writers and empty-volume
fallback. The hostPath is the documented Restricted-profile exception; namespace
audit/warn labels remain enabled. The node must provision mode 0700 ownership
10001:10001 and explicitly run the pinned binary's `init` once before startup.

The Tailscale operator is the only network ingress. Default deny covers both
directions; the combined namespace/pod selector admits only this Ingress's proxy
on 8080. Service configuration must require the exact owner login and allow only
the selected proxy's exact `/32` or `/128` pod address as `trusted_proxy_cidrs`.
Broad pod subnets also trust the host's CNI gateway and are unsafe. A replacement
proxy with a new IP fails closed until its labels/UID are checked and the
configuration is updated, followed by a compatible application restart.
The service checks the actual
socket peer before trusting headers, rejecting direct node, host-network and LAN
peers even when NetworkPolicy has an exception. Do not allow node/LAN CIDRs,
trust X-Forwarded-For, or expose this listener publicly. Verify the actual proxy
source and identity forwarding after any CNI/operator change.

The `artifacts-config` Secret mounts `service.json`, containing the viewer
origin, stable owner mapping, proxy networks and scoped SHA-256 credential
verifiers. It contains no raw machine credential. Normally manage it through
namespace-tagged 1Password items. The owner has authorized a temporary protected
plaintext credential file outside both repositories until they can move it.

## Release

1. Commit and review the application source. Record the initial numeric ceiling
   independently of the database. Keep real content out of this pilot.
2. Run `K3S_NODE=k ./scripts/build-artifacts.sh`. It tests an exact `git archive`,
   cross-compiles the static binary, packages a scratch OCI image, imports it,
   checks its configuration ID, pins the manifest digest and stages the exact
   source with an image/Git/hash receipt. Untracked app files are excluded. It
   neither applies manifests nor makes version commits.
3. Verify Primary/Backup mounts and reserves, latest recovery receipts, the common
   backup lock and pause journals. Require an initialized data directory and
   current configuration. Apply namespace and deny policies before any listeners.
4. Render, server dry-run and diff using `kubectl --context default`. Apply this
   Kustomization, watch rollout, verify the running image and real tailnet path.
   Test denied identities, missing/wrong credentials, unrelated pods, host-network
   peers and egress. Verify restart and immutable old links with synthetic data.
5. Commit the resulting digest pin and aggregate verification evidence. Roll back
   with a compatible prior digest and current policies; preserve data. Incompatible
   migrations require a verified matching image/data restore with writes stopped.

Stage 3 will add the separate 8081 renderer, Service and Ingress. No render
hostname or public/tunnel connection is exposed in stage 1.

## Recovery integration

The coordinator cold-copies the complete data directory while holding the same
flock, and pauses Artifacts even when it is unready. A lock timeout fails capture
and restores the original replica intent. Restored SQLite is checked on disposable
copies for integrity, foreign keys, pointers, publication receipts and immutable
digests. New app snapshots require the captured revision inventory and exact
released source. Historical snapshots without Artifacts remain valid. Future
media schema revisions fail closed until the corresponding blob verifier ships.

Use `scripts/install-backup-automation.py --source-ref HEAD` after committing the
backup changes. It verifies installed tooling against the reviewed commit and
archives that exact commit, excluding unrelated local/untracked work. Review the
installed release, retained timers and a real capture/restore before relying on
the pilot. Keep `artifacts-required.json` in the node's private backup artifact
cache once onboarded so a later missing deployment cannot silently drop coverage.

After potential database rollback, use the independently stored numeric ceiling
and the application's offline `reserve-after-restore` command before reopening
writes. Never initialize an empty database in place of a missing library.
