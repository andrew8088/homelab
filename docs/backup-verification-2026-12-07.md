# Initial recovery backup — 2026-12-07

Run: `20261207T135159Z`, node `k3s-prod` (Proxmox VM 201).
Both independently encrypted repositories passed full readback and restore
verification. Completed at **10:10 a.m. EST** (15:10 UTC) on 2026-12-07.

## Contents and locations

The main snapshot contains **8,220 files / 28.28 GiB** of application and cluster
recovery material. A separate **1.06 GiB** supplement preserves three original
application images, the image-version comparison, and the updated backup helper.
Each repository occupies approximately 27.4 GiB including both snapshots.

| Destination | Repository | Main snapshot | Image supplement |
| --- | --- | --- | --- |
| Backup | `/mnt/backup/homelab-restic` | `8c406835` | `90b1e36f` |
| Vault | `/mnt/vault/homelab-restic` | `cbe3285f` | `26fd3c57` |

The repositories have independent encryption passwords saved in 1Password,
**homelab → homelab-restic-recovery**. The `password` field unlocks Backup;
`vault_password` unlocks Vault. Matching node files are root-owned with mode
`0600` under `/etc/homelab-backup/`. No passwords or database contents are in Git.

Included:

- Persistent application configuration and data for Audiobookshelf, Bible,
  Calibre-Web, Copyparty, Current, FreshRSS, Home Assistant, Jellyfin, Lira, and
  the Matter controller; Calibre ebooks are included.
- Immich uploads/library, Kept configuration/uploads, and logical PostgreSQL
  exports for Habits, Metabase, Immich, and Kept, including database roles.
- A consistent K3s SQLite datastore copy, matching tokens/TLS/credentials, live
  Kubernetes resources including Secrets, and node configuration.
- Repository source, backup tooling, VM 201's Proxmox configuration, exact local
  Bible/Lira/Questionable images, and existing standalone database export archives.

The snapshot's private `capture.json` and `file-manifest.json` contain the exact
inventory. The image supplement is a separate snapshot and must also be retained.

## Verification

| Check | Backup | Vault |
| --- | --- | --- |
| Full encrypted repository readback | Passed for both snapshots | Passed for both snapshots |
| Complete main restore; hashes, ownership, modes and symlinks | Passed (14,520 entries) | Passed (14,520 entries) |
| SQLite integrity and table counts | Passed (31 databases) | Passed (31 databases) |
| PostgreSQL restore and table row counts | Passed (7 databases) | Passed (7 databases) |
| Image supplement restore and file manifest | Passed | Passed |

PostgreSQL verification restores into uniquely named temporary databases on the
matching existing PostgreSQL servers. Production databases are not overwritten;
the temporary databases are dropped after each test. The source application
clients were paused during capture to make dumps and row counts consistent.

| PostgreSQL server | Database | Tables compared |
| --- | --- | ---: |
| Habits | `habits` | 21 |
| Habits | `mbapp` | 186 |
| Habits | `postgres` | 0 |
| Immich | `immich` | 71 |
| Immich | `postgres` | 0 |
| Kept | `kept` | 167 |
| Kept | `postgres` | 0 |

Calibre's notes database requires its custom SQLite tokenizer. A separately
downloaded, checksum-verified Calibre utility performed its read-only checks;
the utility archive and checksum metadata are included for offline recovery.
Kept's existing native backup also passed its own full-data verification.

## Operational findings

Restarting applications during capture caused **Calibre-Web, Copyparty, and
Metabase to pull newer images** under their existing mutable `latest` / Always
pull policy. This was unintended. All three deployments subsequently became
Ready. Their exact original images are preserved in the supplement alongside
the before/after image IDs. No automatic rollback was attempted because newer
applications may have migrated their databases. The backup helper now refuses
to pause/restart applications with unpinned Always-pull images. Resolve image
pinning or use an online backup method before another capture.

An initial path-filter error also copied bulk media into private staging. The
capture was stopped, applications were resumed, and only that partial staging
copy was removed. Live media was untouched. The filter now excludes descendants
of bulk directories, and a separate backup guard rejects those paths.

Current remains unavailable because its application image was already missing
before this work. Its SQLite data is backed up; restoring the application still
requires recovering or rebuilding that image.

## Limits and next steps

This is the initial recovery set, **not a backup of all Primary data**. General
Copyparty documents/media, audiobooks, existing unique Vault contents, and
unreferenced retired application directories remain outside these snapshots.
Immich ML cache and Redis/Valkey transient state are excluded.

A complete replacement VM/K3s rebuild has not been tested. These checks prove
file restoration and database recovery on matching running database engines;
they do not yet prove a clean-machine bootstrap with restored roles/extensions.

No backup schedules, notifications, retention/pruning, drive resizing, or
automatic Vault disconnection were introduced. Existing backups and other Vault
contents were retained. Before automation, resolve image pinning, extend coverage
to bulk data and unique Vault files, choose failure/missed-run notifications,
agree retention, and rehearse recovery in a disposable VM.

Private verification receipts are stored under
`/mnt/backup/homelab-backup-reports/` and mirrored to
`/mnt/vault/homelab-backup-reports/`. Each filename begins with the run ID above.
Both `*-verified.json` pairs, `*-backup-final-check.json`, and
`*-completion.json` record successful checks and exact snapshot IDs.

After all checks passed, **88 GiB** of this run's private capture/restore
copies were removed. No test databases or paused workloads remain. All 23 other
deployments are Ready; Current remains the pre-existing exception. Available
space after cleanup is approximately **477 GiB on Primary, 3.43 TiB on Backup,
and 4.79 TiB on Vault**. No live application data was removed.

Vault remains mounted; use a reviewed unmount/detach procedure before physical
disconnection. Backup tooling and documentation remain uncommitted.

See [manual operation and recovery](manual-recovery-backups.md) for key retrieval,
snapshot restoration, and the safeguards required before another capture.
