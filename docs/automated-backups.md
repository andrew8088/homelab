# Backup operations

The automation runs on **k3s-prod**, with data copied directly between its
mounted drives. This workstation installs releases and inspects status; it does
not relay backup data. Scheduling and retention are gated until manual
validation, isolated restores, a clean-VM rehearsal, and notification tests pass.

## Coverage

| Data | Backup | Vault | Encryption |
| --- | --- | --- | --- |
| Active app persistent files, including Lira and Immich uploads | Restic recovery set | Independently decryptable Restic copy | Encrypted |
| PostgreSQL roles, databases and extension inventory | Consistent logical exports in recovery set | Same sealed recovery set | Encrypted |
| SQLite application files | Cold copies, integrity and table-count checks | Same sealed recovery set | Encrypted |
| K3s SQLite datastore, matching token, node password, TLS, live manifests and Secrets | Recovery set | Same sealed recovery set | Encrypted |
| VM201 Proxmox config, node config, K3s binary, source archive and exact cached images | Included inside each recovery set | Same sealed recovery set | Encrypted |
| Copyparty `/home`, `/audiobooks`, `/ebooks`, including hidden files, personal documents/photos and export archives | `homelab-bulk/RUN/data/{files,audiobooks,ebooks}` | Only dedicated `homelab-bulk/` | Plaintext |
| Existing unique Vault contents | Excluded | Left untouched | Existing format |
| Retired unreferenced app data and rebuildable Immich ML cache | Excluded | Excluded | — |

Current was retired on 2026-12-09. Its SQLite data remains on `k3s-prod` at
`/mnt/primary/k3s-storage/current-data` and falls outside new app recovery sets.
Existing SQLite backup files under `/mnt/primary/k3s-storage/files/backups/current`
remain part of the Copyparty bulk-file backup. Current's nightly SQLite backup
job was removed with the app. [Linear AB-5](https://linear.app/andrew-burgess/issue/AB-5/restore-current-and-archive-its-pinned-image)

Habits and Metabase were retired on 2026-12-09. Their PostgreSQL files remain
on `k3s-prod` at `/mnt/primary/k3s-storage/habits-postgres`. New app recovery
sets omit their logical exports. Any existing native dumps under
`/mnt/primary/k3s-storage/files/backups/habits-postgres` remain in scope for
the Copyparty bulk-file backup. Retirement stopped the native backup job and
the job that mirrored Lira's SQLite data into Habits.

FreshRSS was retired on 2026-12-09. Its data remains on `k3s-prod` at
`/mnt/primary/k3s-storage/freshrss-data` and falls outside new app recovery
sets. Existing recovery points containing FreshRSS follow normal retention.

Redis/Valkey queues and caches are excluded from durable recovery coverage.
New deployments must be checked for volume coverage and digest pinning before
relying on this policy.

Artifacts stage 1 adds an exclusive directory lock to its cold capture, semantic
revision/receipt/digest verification and an image-bound archive of the sibling
application source. See [its operator runbook](../apps/artifacts/README.md).
Later media schemas are refused until their blob verification is implemented.
`install-backup-automation.py --source-ref HEAD` installs reviewed committed tools
and archives that exact commit, excluding unrelated local/untracked changes.

Restic keys remain in `homelab / homelab-restic-recovery` in 1Password and
root-only files under `/etc/homelab-backup`. Monitoring identifiers are separate
in `homelab / homelab-backup-monitoring`. No secrets or private path inventories
belong in Git. Reports under the workstation's `reports/` directory are ignored.

## Operation and safety

`scripts/install-backup-automation.py` installs a content-addressed release and
the repository source archive. Each running process resolves its own release;
installing another release does not change code inside an active job. Updating
the Git repository alone does not update the server's recovery source archive:
rerun the installer after committing/deploying repository changes.

If a completed app capture fails only during packaging, review its empty pause
journal and private error, then use `app --run RUN --finish-captured`. This
repackages that completed capture without pausing apps again and refuses a run
that already has an encrypted snapshot. Never retry an unfinished namespace's
partial file copy this way.

Some running images have unpacked files but lack compressed blobs required for
export. The image helper inventories the actual Linux/amd64 closure. When a
public Docker Hub or GHCR image has this gap, it retrieves only that existing
image's SHA-256 objects into private backup scratch and verifies every blob.
It never pulls an image into the production runtime or changes deployed tags.
Cached and supplemental OCI archives, original image references and proof files
are all included in the encrypted recovery set. Import `container-images.tar`
and each `registry-image-*.tar` when rebuilding offline.

`scripts/setup-backup-host-access.py` installs a dedicated VM-generated SSH key
with a Proxmox forced command and `restrict`. It can export only VM201 config,
storage status and block-device metadata. It cannot open a shell, forward ports,
or alter VM configuration. The Proxmox host key is pinned through the trusted
workstation connection. The VM private key never leaves the VM.

The command installed on the node is `/usr/local/sbin/homelab-backup`:

```sh
ssh k 'sudo -n /usr/local/sbin/homelab-backup status'
ssh k 'sudo -n /usr/local/sbin/homelab-backup app'
ssh k 'sudo -n /usr/local/sbin/homelab-backup bulk'
ssh k 'sudo -n /usr/local/sbin/homelab-backup nightly'
ssh k 'sudo -n /usr/local/sbin/homelab-backup vault'
ssh k 'sudo -n /usr/local/sbin/homelab-backup restore-test'
ssh k 'sudo -n /usr/local/sbin/homelab-backup scrub'
ssh k 'sudo -n /usr/local/sbin/homelab-backup scrub --destination vault'
ssh k 'sudo -n /usr/local/sbin/homelab-backup retention'
```

Run long manual jobs in a root systemd transient service, rather than leaving
their lifetime dependent on this workstation. A stable common lock serializes
bulk, Restic, Vault, verification and retention operations. An overlapping job
fails without writing a second backup; the missed-run monitor must detect it.

All operations check the actual mount UUID, not just whether a directory exists:

| Mount | Required UUID |
| --- | --- |
| Primary | `d086f758-5c91-41d4-84a6-0aa7d89a411d` |
| Backup | `0a9b9252-ee36-4fd4-94f9-72c2de8e49e8` |
| Vault | `c74c20bf-0406-4e09-9280-443c249aae6b` |

Backup warns below 500 GiB available and new writes require a 200 GiB reserve,
including an estimate of new data. Primary scratch needs 100 GiB reserve.
There is no emergency deletion to make a new run fit. Unexpected filesystem
identity, symlink ancestors, nested filesystems or special files stop bulk jobs.

App capture journals original replica intent **before** pausing a ready app.
It refuses unpinned main/init images, bounds capture to 45 minutes, and verifies
each resumed workload. The authoritative interruption journal lives on the OS
disk at `/var/lib/homelab-backup/recovery/`, independent of Backup availability.
Recovery verifies deployment UID, template and replica intent before restoring
replicas. It never overrides a changed deployment or a still-live capture.
The recovery watchdog runs at boot and every minute once enabled. Logs are
private under `/var/lib/homelab-backup/logs/`.

New plaintext snapshots never reconcile into an older snapshot. Unchanged
verified files are hard-linked into a new tree; changed data **or metadata**
gets a separate inode. New copies are SHA-256 hashed during copying and then
read back independently after a filesystem flush. Reused hashes require stable
inode/content/metadata proofs. Link/unlink operations advance proofs only from
a previously valid proof. Source changes prevent publication. Completion
requires metadata, path-set and hard-link topology checks and an atomic rename.
This is a stable live-file capture window, not an atomic database snapshot.

Progress is in `.incomplete-RUN/progress.json`; only published `RUN/COMPLETE.json`
with `passed: true` is a successful bulk backup. Failed/partial new incremental
runs require review; they are never silently overwritten or counted for
retention. The incremental tool does not resume partially copied files.
Retry with a new run ID after reviewing the failed tree and free space.
For the first plaintext Vault seed, use
`homelab-backup vault --reuse-incomplete FAILED_RUN` when the failed run
used the same verified Backup snapshot. This retry creates a fresh work tree,
hard-links whole files whose metadata matches, copies missing or unfinished
files, and independently reads back every distinct destination inode against
the sealed Backup manifest. A mismatch prevents publication. Treat the
preserved failed tree as read-only because the retry can share its inodes.

## Verification and retention gates

Daily app verification restores the entire encrypted set, compares SHA-256,
ownership, modes, nanosecond mtimes, symlinks and xattrs, checks all SQLite
databases, and parses PostgreSQL archives in no-network utility containers.
Monthly restore tests actually load PostgreSQL roles and databases, preserve
ownership, compare extension versions and per-table row counts, and start Lira
against a private restored copy. No production PostgreSQL service or production
volume is mounted into those test containers. A successful archive listing
alone is **not** recorded as a full database restore.

Monthly scrubs read each distinct retained plaintext inode once, compare its
hash against every referring snapshot, and run a full Restic data read. An
isolated replacement-VM rehearsal is still required initially and quarterly;
container database checks do not satisfy the clean-VM gate.

Gates under `/mnt/backup/homelab-backup-state/` are:

- `incremental-trial.json`: independently checked live trial and original metadata.
- `isolated-restore.json`: real PostgreSQL and Lira restore results.
- `clean-vm-rehearsal.json`: reviewed clean-machine recovery evidence.
- `alerts-tested.json`: received failure, recovery and missed-run notifications.

Do not create a passing gate to bypass unfinished work. `activate` requires
all four, root-only monitoring config, and passing nightly and Vault completion
receipts tied to owned app and bulk points. Activation records the explicit
retention enablement on the OS disk. Completing a manual Vault sync before
activation leaves pruning disabled. Only actual jobs send success pings.

Proposed installed timers (disabled until activation):

| Job | Toronto schedule |
| --- | --- |
| Apps, then bulk, then gated retention | Nightly 02:00; 03:00 fallback for spring DST, with completed-local-day skip |
| Full Backup scrub | 1st of each month, 12:00 |
| Isolated app/database restore | 15th of each month, 12:00 |
| Pause recovery | Boot + every minute |

Existing app-native CronJobs remain in place. The central capture is the
authoritative recovery set. Their exports inside Copyparty are also bulk data.

| Destination/type | Retain |
| --- | --- |
| Backup apps | 14 daily, 8 weekly, 12 monthly |
| Backup bulk | 7 daily, 4 weekly, 3 monthly |
| Vault apps and bulk | 4 recent successful points and 3 monthly |

Policies are a union of populated calendar buckets in Toronto, with at least
two verified owned points retained once available. Restic deletion uses exact
verified snapshot IDs and validates automation tags, run tag and stored path;
dated staging paths cannot split the retention grouping. Bulk deletion needs
the automation ownership receipt and matching sealed manifest. Legacy encrypted
sets, their original image supplement and all unknown paths stay protected.
The plaintext baseline `20261207T160553Z` remains pinned until all gates pass
and at least two verified replacements exist. Then only that baseline and the
fingerprinted successful setup trial may enter the normal bulk retention
policy. Their original manifest hashes are checked before adoption; adoption
does not immediately delete them. No other legacy folder is adopted.

`retention` without `--execute` is a read-only candidate report. Automatic
retention never selects failed snapshots or unpublished trees. A failed full
scrub or restore test holds
deletion while fresh nightly backups continue. A passing restore does not clear
an unrelated scrub failure, or vice versa. Private scratch may be removed after
independent full Backup restore/readback passes: every
dependency is inside that encrypted snapshot, and later Vault copy uses Restic
repository-to-repository copy. Vault completion is not needed to retain scratch
indefinitely. Legacy manual-run scratch follows its original two-copy rules.
Image scratch keeps two recent archives per kind plus anything linked to a
capture. Older archives are eligible for cleanup only when their exact hash is
inside a verified encrypted recovery set. Unknown files and partial exports
are left for review; image-cache growth cannot silently consume Primary.

## Vault and alerts

Connect Vault manually, verify its UUID, then run `homelab-backup vault`.
The job copies the newest verified encrypted app snapshot, restores it for
independent checks, then seeds/increments only the dedicated plaintext target.
The first bulk copy reads about 3.56 TB and then independently reads it back.
Existing files elsewhere on Vault are not scanned, copied, removed or pruned.
Aim for a successful Vault sync weekly. Disconnect only after the unit exits,
the completion receipts pass, and the filesystem has been cleanly unmounted.

Use a hosted Healthchecks.io project with an email integration so server or
Internet failure can still generate a missed-run alert. Set up separate checks:

| Helper name | Expected interval | Grace |
| --- | --- | --- |
| `app`, `bulk`, `backup-space` | 26 hours | 3 hours |
| `verification` | Monthly on day 1, 12:00 Toronto | 36 hours |
| `restore` | Monthly on day 15, 12:00 Toronto | 3 hours |
| `vault` | 7 days | 1 day |

Assign the verified email integration to every check. Then run
`python3 scripts/setup-backup-monitoring.py` in a Terminal with working
1Password access. It saves identifiers in 1Password, verifies readback and
installs root-only config. The VM never needs the Healthchecks management API
key or the user's mailbox password. Ping requests carry no backup logs.

Test a deliberate failure and recovery, then a short-lived dedicated
missed-run check with no ping. Confirm the messages arrive before recording
`alerts-tested.json`; clean up only the temporary check. Receiving HTTP 200
does not establish email delivery. The external service's [monitoring
model](https://healthchecks.io/docs/) is independent of the server's timers.

## Capacity and clean-VM rehearsal

On 2026-12-10, VM201's Primary disk (`scsi1`) grew online from 4 TiB to
**5.5 TiB**. After the partition and ext4 filesystem grew, `/mnt/primary`
had **1.7 TiB available** (68% used). Backup and Vault each use a separate
roughly 8 TB drive.

Primary shares the Proxmox host's 7.13 TiB LVM thin pool on an 8 TB SSD.
Immediately after the resize, the pool was 52.23% used, with **3.41 TiB
physically free**. If Primary fills and other pool usage stays flat, about
1.56 TiB would remain. Other VM writes and retained snapshots can reduce
that margin. Reassess capacity when pool free space approaches 2 TiB to
preserve the planned 1.5 TiB reserve. Pool auto-extension is disabled.

VM201 normally has 30 GiB. For the initial rehearsal the operator approved
a temporary runtime balloon target of 24 GiB. Leave its persistent maximum
at 30 GiB. Before taking memory, confirm a bound virtio balloon driver in the
guest, guest available memory, host available memory and swap activity. Record
the actual balloon size through Proxmox. Arm a host-side rollback before changing the target. On a host where
`/run` is mounted `noexec`, have the transient rollback service invoke
`/bin/bash /run/PATH/rollback` and verify the service command and external
watchdog before borrowing RAM. Verify the actual balloon returns to 30 GiB after stopping
the rehearsal guest, including on failure. If the target does not take effect
or host pressure persists, leave the rehearsal guest stopped.

The December 8 preflight found 1.2 GiB available on the host and about 23 GiB
available inside VM201. The production cluster requested about 7.3 GiB for
scheduled pods. Exercise application groups in stages on the smaller recovery
VM. Record which groups were healthy and which dependencies were running for
each check.

VM200 contains an existing K3s binary, datastore and node password. Its
cloud-init configuration also specifies a production bridge, gateway and DNS.
Use a signature-verified clean Ubuntu image on a newly allocated guest disk. Before first boot remove inherited NICs and all cloud-init
production networking, disable autostart, and inspect the complete device list.
Use the Proxmox guest agent or serial console for control. Use only
rehearsal-owned storage. Production disks and host directory shares must
never be attached.

Hold the common operation lock while preparing recovery media and running the
rehearsal. Transfer a verified recovery set directly on the private hosts.
Treat the media as secret-bearing. Use the matching K3s binary, SQLite
datastore, server token, TLS material and node password. Before enabling the
agent or starting workloads, suspend restored CronJobs, hold application
clients at zero and prevent existing pods, Jobs, DaemonSets and Tailscale
controllers from starting. Keep the guest isolated throughout. Restore app
files with ownership and metadata, import all archived images and digest
aliases, and restore PostgreSQL roles and databases before releasing clients.
Record database comparisons, application readiness, functional probes, and any
exceptions in the selected recovery set. Remove only positively identified
rehearsal resources. Repeat the evidence collection quarterly. The [validation report](backup-automation-validation.md) records the first
clean-VM rehearsal and the evidence required for future runs.

### Repeatable offline procedure

1. On VM201, acquire the common `/run/lock/homelab-backup-operation.lock`
   for the entire rehearsal. Choose a verified app receipt and use Restic to
   restore that exact snapshot. Obtain the SHA-256 of `file-manifest.json`
   directly from `restic dump` against the same snapshot ID. That authenticated
   checksum binds the guest's later verification to the encrypted repository.
2. On Proxmox allocate a fresh VM ID, unique name and SMBIOS UUID. Import a
   clean Ubuntu cloud disk verified against Canonical's signed manifest.
   Provision the QEMU guest agent using an offline NoCloud ISO and official
   Ubuntu packages. Remove every virtual NIC, disable autostart and use only
   the guest agent or serial console. Check both the Proxmox configuration and
   the effective QEMU command before boot. Provide enough disposable storage
   for two copies of the app data plus image unpacking and SQL recovery.
3. With the guest stopped, stream a PAX tar archive of the verified recovery
   set directly from VM201 to a positively identified rehearsal-owned disk.
   Preserve numeric owners, ACLs, xattrs and nanosecond mtimes. Attach it
   read-only. Boot the guest after checking host and guest usage and arming
   host-side RAM rollback. Verify loopback-only networking and a clean K3s
   state. Extract into a root-only directory on the disposable OS disk.
4. Copy the `rehearsal-*` helpers, `backup_image_archive.py` and
   `backup_fs.py` from the reviewed repository to
   `/opt/homelab-rehearsal-tools` in the guest, including
   `manual-recovery-backup.py` for the disposable-copy SQLite checker. Run
   `rehearsal-guest-bootstrap.py UUID STAGE MANIFEST_SHA256`. This verifies the
   recovery tree and starts only the restored API. Keep the datastore at
   `/var/lib/rancher/k3s` because archived configuration references absolute
   TLS paths. For a Secret-encrypted recovery point, keep the captured
   `server/cred/encryption-config.json` with the datastore and token. Both
   rehearsal startup helpers enable Secret encryption when that file is
   present. Check the restored node and deployment UIDs against the capture
   and verify that the API can read Secrets without printing their contents.
   See [K3s Secret encryption recovery](k3s-secret-encryption.md).
5. Run `rehearsal-prepare-apps.py UUID STAGE files` to restore the files and
   create the empty guest-only directories for excluded bulk volumes and
   scratch. Run `rehearsal-start-worker.sh UUID` to hold restored workloads
   before starting the agent. Start the runtime with the normal K3s file
   creation mask, `0022`, so non-root workloads can traverse container
   layers. Run `rehearsal-prepare-apps.py UUID STAGE images` and wait for both
   preparation phases to succeed. Verify node readiness. In the rehearsal
   CoreDNS ConfigMap keep internal Kubernetes DNS and remove forward, loop and
   custom imports. Scale CoreDNS to one and wait for its rollout. Keep
   Tailscale workloads, CronJobs and production ingress controllers held.
6. Run `rehearsal-restore-db-group.sh UUID NAMESPACE` serially for Kept and
   Immich. Include Habits when the selected recovery set contains it. The
   script starts only PostgreSQL until roles, extensions and table counts
   match, then checks client startup. Run
   `rehearsal-check-apps.py UUID GROUP` for each remaining protected
   application group in the selected recovery set, including FreshRSS for
   pre-retirement snapshots that contain it. Matter's local test binds to the
   guest's dummy network interface. Check each group's exit status and HTTP
   result. Keep Current held when testing a recovery point from before its
   retirement. Bulk mount paths excluded from the encrypted set use empty
   fixtures. Full plaintext verification uses the independent Backup and Vault
   readback.
7. Save only aggregate recovery evidence outside the disposable guest. Stop
   the guest, restore VM201 to the original memory target and verify both
   QEMU's balloon telemetry and production readiness. Remove only the
   positively identified disposable VM, disks and media, and release the
   common lock. Record the passing gate only after reviewing all evidence.
   Repeat quarterly with a recent verified recovery point during a reviewed
   maintenance window. Record the tested snapshot, app results and any
   exception before updating the rehearsal receipt.
