# Manual recovery backups

This describes the initial manual procedure. For the approved recurring
workflow and its activation status, use the [automation runbook](automated-backups.md).

This is the initial application/cluster recovery backup, not the full bulk-file
backup. There are no new timers, retention policies, pruning jobs, or automatic
drive disconnection. Existing backups and Vault files remain untouched.

The [2026-12-07 verification report](backup-verification-2026-12-07.md) records
the initial snapshots, checks, operational findings, and remaining coverage.

## Repositories and keys

| Destination | Repository | Required filesystem UUID |
| --- | --- | --- |
| Backup | `/mnt/backup/homelab-restic` | `0a9b9252-ee36-4fd4-94f9-72c2de8e49e8` |
| Vault | `/mnt/vault/homelab-restic` | `c74c20bf-0406-4e09-9280-443c249aae6b` |

Restic 0.20.0 was installed from the official release after verifying the
download's SHA-256 checksum. The repositories use separate encryption passwords.
The recovery item is **`homelab / homelab-restic-recovery`** in 1Password:

- `password`: Backup repository.
- `vault_password`: Vault repository.

The setup helper saves the item, reads it back, and installs matching root-only
files under `/etc/homelab-backup/`. It refuses to replace a different existing
key. The item is tagged `homelab-backup`, not an application namespace, so the
normal application secret-sync script does not import it.

Run from a terminal where `op vault list` works:

```sh
python3 scripts/setup-backup-keys.py
```

Keep access to 1Password independent of this server. Never put passwords,
decrypted Kubernetes exports, or database contents in Git or Copyparty.

## Capture and verification

Applications were subsequently pinned to their running image digests; see the
[image pinning procedure and exceptions](image-pinning.md). Scaling an
application using mutable Always-pull images down/up can pull a newer image.
The helper refuses that operation for both main and startup containers. The
initial run discovered this after Calibre-Web, Copyparty, and Metabase pulled
newer images; original recovery image references and an additional image archive
are preserved in its recovery supplement. Recheck image policies before each
capture, especially after deploying a new application.

The node helper is installed at
`/usr/local/lib/homelab-backup/manual-recovery-backup.py`. Use a new UTC run ID
in `YYYYMMDDTHHMMSSZ` format. Each phase is an explicit manual invocation:

```sh
ssh k 'sudo python3 /usr/local/lib/homelab-backup/manual-recovery-backup.py capture --run RUN_ID'
ssh k 'sudo python3 /usr/local/lib/homelab-backup/manual-recovery-backup.py backup --run RUN_ID'
ssh k 'sudo python3 /usr/local/lib/homelab-backup/manual-recovery-backup.py verify-backup --run RUN_ID'
ssh k 'sudo python3 /usr/local/lib/homelab-backup/manual-recovery-backup.py copy-vault --run RUN_ID'
ssh k 'sudo python3 /usr/local/lib/homelab-backup/manual-recovery-backup.py verify-vault --run RUN_ID'
```

The initial run also adds repository source, this backup tooling, VM 201's
Proxmox configuration, and exact local application images before the backup
phase seals a SHA-256/ownership/permissions manifest. Repeat runs must arrange
those extra artifacts explicitly; the helper does not fetch them automatically.

Capture pauses ready stateful applications long enough to export their
PostgreSQL databases and copy their persistent files. Clients are restored to
their original replica counts and checked with rollout status. An interruption
journal is saved before each pause at
`/mnt/backup/homelab-backup-reports/RUN_ID-paused.json`. If a process or host
fails, inspect that journal and recover its listed deployments before retrying;
the helper refuses a new capture while an old journal lists paused workloads.
Completed namespaces are checkpointed in `capture-progress.json` and can be
reused after an interruption. Partial copies for an unfinished namespace require
operator review; existing capture paths are not silently overwritten.

The pre-existing unavailable Current deployment is left unchanged. Its SQLite
data is included, but its missing application image is a recovery gap.

Each destination is verified independently by:

1. Reading all encrypted repository data with `restic check --read-data`.
2. Restoring the complete snapshot into a new private verification directory.
3. Checking file hashes, symlink targets, Unix ownership, and permissions.
4. Running integrity checks and comparing table counts for captured SQLite files.
5. Restoring every PostgreSQL dump into a uniquely named temporary database on
   the matching PostgreSQL server, then comparing table counts and dropping only
   the temporary test database. Production databases are never overwritten.

Kept's existing native backup is also checked with its full-data verification
command before its current application/database state is captured centrally.

The Calibre notes database uses a custom SQLite tokenizer. Its read-only
integrity/count checks use a checksum-verified, isolated Calibre 9.20.0 utility
under `/var/tmp/homelab-calibre-verify/bin/`, not a replacement for the production
application. The utility archive and SHA-512 metadata are included under the
snapshot's `extras/` directory so it can be extracted for offline verification.

Private staging is under `/mnt/primary/.homelab-backup-staging/RUN_ID`.
Private restore tests are under `/mnt/primary/.homelab-backup-verification/RUN_ID`.
Receipts and verification results are under
`/mnt/backup/homelab-backup-reports/`. These directories contain sensitive
recovery material and must remain root-only. Temporary capture/restore files
may be removed only after both destination verification receipts pass.

## Scope and remaining work

Included: active applications' small persistent directories, ebooks, Immich
uploads/library, PostgreSQL logical exports and roles, cold application SQLite
files, a consistent K3s SQLite datastore snapshot, K3s tokens/TLS/credentials,
live manifests including Secrets, VM recovery configuration, and local images
available on the node. Exact scope is recorded in each snapshot's `capture.json`.

Deferred: general Copyparty documents/media, audiobooks, existing Vault data,
unreferenced retired application directories, and rebuildable Immich ML cache.
The explicit standalone database export archives in Copyparty are included.
Redis/Valkey transient queue/cache state is not captured.

Application availability after capture is checked, but a new disposable K3s VM
has not been rebuilt from the datastore. That disaster-recovery exercise remains
separate work. Database and file verification does not replace it.

## Recovery outline

On an isolated Linux recovery machine, retrieve the appropriate password from
1Password into a private file, then list and restore the snapshot into an empty
target. For example, using the Backup drive:

```sh
restic --repo /mnt/backup/homelab-restic --password-file /secure/backup.password snapshots
restic --repo /mnt/backup/homelab-restic --password-file /secure/backup.password \
  restore SNAPSHOT_ID --target /mnt/recovery --verify
```

The snapshot preserves the absolute private staging path inside the restore
target. Consult `capture.json`, `file-manifest.json`, the PostgreSQL records,
and image inventory there. For Vault use its repository and password instead;
the Backup repository is not required to decrypt a completed Vault copy.

For the initial run, also restore the image supplement listed in the verification
report (tag `parent-run=20261207T135159Z`). Its `image-continuity.json` records
the original Calibre-Web, Copyparty, and Metabase references; its image archive
preserves those versions. Before starting applications against this run's data,
load the matching original images and override their restored mutable image
references with the recorded digests. The captured manifests still use mutable
tags and would otherwise allow newer application versions to start.

Plan a cluster rebuild before applying restored state: restore files and
credentials, recreate compatible PostgreSQL servers and extensions, load roles
and logical dumps, and hold application clients stopped until their data is
ready. Restoring K3s state can recreate workloads automatically; isolate the
recovery environment and prevent clients starting against empty databases.
Restore K3s's matching server token with its datastore and protect its TLS keys.
Do not run a disaster restore over the production server as a verification test.
