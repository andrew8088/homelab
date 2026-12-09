# Manual plaintext bulk snapshots

This records the original one-time snapshot. The subsequently approved
[incremental automation](automated-backups.md) has separate safety gates,
retention and a dedicated Vault destination.

The user approved one dated, unencrypted snapshot of the following Copyparty
volumes on Backup, followed by full content and metadata verification:

| Copyparty volume | Source on Primary | Snapshot directory |
| --- | --- | --- |
| `/home` | `/mnt/primary/k3s-storage/files` | `data/files` |
| `/audiobooks` | `/mnt/primary/k3s-storage/audiobooks` | `data/audiobooks` |
| `/ebooks` | `/mnt/primary/k3s-storage/ebooks` | `data/ebooks` |

This includes personal documents/photos, hidden files, trash, historical
archives, and standalone exports within those directories. No content filters
are applied. The initial inventory contained 285,955 files / 3.242 TiB logical
data. A full copy was estimated to leave approximately 190 GiB usable space on
Backup, preserving its filesystem reserve and all existing backup data.

Vault is excluded as both a source and destination for this operation. Its
existing contents are untouched. Data moved into the Copyparty directories can
enter future snapshots after those runs receive their own approval.

Application/cluster recovery backups remain separately encrypted. Immich
uploads are covered there; their app directory is outside this plaintext set.

## Execution and completion

`scripts/plaintext-bulk-snapshot.py` is installed on the node at
`/usr/local/lib/homelab-backup/plaintext-bulk-snapshot.py`. It requires root,
verifies Primary/Backup mount UUIDs, and copies directly between drives using
rsync with ownership, permissions, nanosecond modification times, hard links,
ACLs, extended attributes, sparse files and symlinks preserved. Symlink targets
are never followed. Nested filesystems and special files are refused.

The dedicated destination root is `/mnt/backup/homelab-bulk/`, private to root.
The initial run is `20261207T160553Z`, executed by the one-time transient service
`homelab-bulk-20261207t160553z.service`. There is no timer or pruning policy.

During work the run is stored at `.incomplete-RUN_ID/`. It contains:

- `data/`: the three directly browsable plaintext directory trees.
- `progress.json`: phase, byte/file counts, timestamps, and any failure.
- `copy-N.log`: rsync progress and results for each copy pass.
- `verified.sqlite`: verification checkpoint cache for safe resumptions.
- `file-manifest.jsonl`: final per-path metadata and SHA-256 file hashes.
- `snapshot-tool.py`: the exact tool used for the run.

The job checks every source/destination file with SHA-256. Both hashes must
match. It also compares types, sizes, modes, numeric owners/groups, nanosecond
modification times, xattrs/ACLs, symlink targets and hard-link relationships.
The destination filesystem is flushed before readback, and verification asks
the kernel to discard each file's cached contents before hashing. Access times
and inode change times are not expected to match across drives.

Source-change detection records inode identities, sizes, modification/change
times and metadata before/after verification. A changed tree triggers another
copy pass; already verified, unchanged files can reuse their verification cache.
An unexplained content mismatch fails the run. Sources must pass a final
consistency check before publication. This is a verified live-file copy across
a capture window, not an atomic filesystem or application-database snapshot.

Only a successful run receives `COMPLETE.json` and is renamed atomically to
`/mnt/backup/homelab-bulk/RUN_ID/`. A 100 GiB available-space guard stops a run
before exhausting Backup. Errors/interruption leave it marked incomplete.

To inspect the initial run:

```sh
ssh k 'sudo systemctl status homelab-bulk-20261207t160553z.service --no-pager'
ssh k 'sudo cat /mnt/backup/homelab-bulk/.incomplete-20261207T160553Z/progress.json'
# After successful publication:
ssh k 'sudo cat /mnt/backup/homelab-bulk/20261207T160553Z/COMPLETE.json'
```

If interrupted, inspect the service and private logs before resuming the same
incomplete run with `--run RUN_ID --resume`. Do not run two jobs simultaneously;
the helper holds a stable lock file. Existing completed snapshots cannot be
overwritten. It may reconcile removed source files only inside this run's own
unpublished `data/` tree; old backups, Vault and source files are never deleted.

The older `scripts/backup.sh` has automatic retention and copies a broader
application tree. Do not use it for this approved operation.
