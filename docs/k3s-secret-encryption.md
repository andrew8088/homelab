# K3s Secret encryption and recovery

Production uses a single K3s v1.36.7+k3s1 server with a Kine SQLite datastore.
The [`config.yaml`](../config/k3s/config.yaml) in this repository enables the
default AES-CBC provider when installed at `/etc/rancher/k3s/config.yaml`.
Merge the setting into that file if it contains other server options.

Install [`30-encryption-log-filter.conf`](../config/k3s/30-encryption-log-filter.conf)
under `/etc/systemd/system/k3s.service.d/` before rotating keys. This K3s
release can log key generation or removal records that contain key material.
Reload systemd and restart K3s to apply the logging filter. Any future key
rotation also requires a new verified backup of the matching datastore and
encryption configuration. [K3s v1.36.7 handler](https://github.com/k3s-io/k3s/blob/v1.36.7%2Bk3s1/pkg/server/handlers/secrets-encrypt.go)

## Enabling encryption on an existing single-server install

Choose a separate maintenance window after the previous upgrade is complete.
Check API and workload readiness and hold the common backup operation lock
through the change. Confirm the backup jobs are inactive, the pause journal
is empty, and a fresh verified recovery point includes the datastore, server
token, configuration and matching K3s binary. Verify the procedure against a
restored copy in an isolated VM before restarting production.

1. On the server, confirm `k3s secrets-encrypt status` reports no encryption
   configuration. Run `k3s secrets-encrypt enable` to initialize the identity
   provider. Install the server setting and systemd drop-in, reload systemd,
   and restart `k3s`. Wait for API readiness and rotation stage `start`.
2. Run `k3s secrets-encrypt rotate-keys`. Wait for `reencrypt_finished`, then
   restart K3s with the same configuration. Wait for the API and node to be
   ready and confirm `Encryption Status: Enabled` and matching hashes.
3. Check the latest nondeleted Kine rows under `/registry/secrets/` using a
   read-only SQLite connection. Check that every value has the `k8s:enc:`
   envelope and report counts only. Check that the API can list Secrets without
   emitting its response, then verify workload readiness and tailnet access.
4. Create a new encrypted recovery point and restore it for verification.
   Verify the generated `server/cred/encryption-config.json` is `0600` and
   root-owned and preserve that metadata. Keep the prior recovery point until
   the new restore has been proved.

The first rotation rewrites current Secret values. Kine also stores an
`old_value` within those current rows, which can still contain data written
before encryption was enabled. Check that column in the latest rows. If any
prior values are plaintext, verify a fresh encrypted recovery point and run a
second supported `rotate-keys`. Then check that both columns in the current
rows are encrypted and back up the matching final configuration and datastore.
Kine removes superseded rows through its normal compaction. Older datastore or
VM recovery points still need protection appropriate to their contents. Keep
the encrypted Restic copies and explicitly retained rollback checkpoints under
their access controls. [Kine SQLite compaction](https://github.com/k3s-io/kine/blob/master/pkg/drivers/sqlite/sqlite.go)

[K3s single-server enable and rotation procedure](https://docs.k3s.io/cli/secrets-encrypt#enable-secrets-encryption-on-an-existing-cluster)

## Recovering an encrypted control plane

Restore the same snapshot's SQLite datastore, server token, TLS, `server/cred`
directory, node password, K3s configuration and matching binary as a set. The
automated Restic app backup already captures these together. The focused
`k3s-encryption-checkpoint` snapshots capture the control plane only. An app
recovery still needs the full verified app and bulk recovery points. The focused
snapshot IDs are recorded as `before.json` and `after.json` under
`/var/backups/ab14-secrets-encryption` on VM201. Keep the Restic password
recoverable through the independent 1Password access documented in the backup
runbook. The Secret encryption key stays in the root-only configuration and
inside encrypted Restic snapshots.

Use the [offline VM procedure](automated-backups.md#repeatable-offline-procedure)
and keep the recovered credentials inside a NIC-free guest. The rehearsal
bootstrap starts the restored API with encryption when the captured encryption
configuration is present. The worker startup preserves that option. Validate
the recovered node and Kubernetes Secret reads before resuming any workload.
Encryption status may require the local K3s agent to publish the node's
encryption-state annotation. Bring up that agent only after holding the restored
workloads, Jobs and ingress controllers.

For recovery after an interrupted rotation, keep the datastore and current
provider configuration together. A configuration mismatch can make Secrets
unreadable. If the server cannot recover from the current state and a full
rollback is required, stop K3s and restore the matching pre-change datastore,
token, configuration and binary together using the Proxmox console if needed.
Confirm which API changes occurred after the checkpoint before rolling back.

## December 12, 2026 rollout evidence

- The NIC-free Proxmox rehearsal started from the control plane in verified
  nightly app snapshot `0deaa672`. After encryption, all 40 live Secret
  values had ciphertext envelopes and matched their original contents
  through the API. Restoring the encrypted datastore, token and configuration
  in the isolated guest reproduced those same 40 Secret contents. The guest
  and its recovery media were removed and VM201 returned to 30 GiB.
- The fresh pre-change control-plane snapshot `1a4d2c45` passed readback. In
  production, all 40 current Secret values became encrypted. The second
  rotation removed plaintext prior values from the latest row for each
  Secret. The key file was root-only and generated key material was absent
  from the service journal. The final systemd filter also passed a separate
  check that ordinary K3s diagnostics remained visible.
- At 09:18 Toronto, Kine's normal compaction removed the last superseded rows
  containing plaintext. A K3s restart ran the built-in SQLite startup vacuum.
  The live audit found 40 encrypted Secret records and zero rows with a
  plaintext value or prior value. Restoring the final checkpoint from Backup
  (`203d97eb`) and Vault (`f0d73fe6`) independently reproduced those counts.
- The API and node were ready after the maintenance.
  All 35 controllers had their expected ready replicas. Tailnet HTTPS,
  Calibre-Web OPDS, Samba TCP, the Metrics API and both Prometheus scrapes
  passed.
