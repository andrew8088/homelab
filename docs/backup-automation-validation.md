# Backup automation validation

## Verified recovery points

| Run (UTC) | Destination | Verification |
| --- | --- | --- |
| 20261207T160553Z | Backup plaintext | Full source and destination verification of 285,955 files, about 3.56 TB |
| 20261208T144729Z | Backup plaintext | Incremental trial reused 285,953 files and copied three. Independent comparison confirmed the original manifest and metadata were preserved. |
| 20261208T151441Z | Backup encrypted | Fresh restore passed file and metadata comparison, 31 SQLite checks and seven PostgreSQL archive checks. Separate offline containers restored all seven databases and started Lira against its restored files. |
| 20261208T205231Z | Backup encrypted and plaintext | Manual coordinator completed at 21:35:37 UTC. Encrypted snapshot `ae0e27cf` passed readback. Bulk reused 285,956 files and copied zero. The ownership receipt matched the published manifest. |

After the coordinator trial the OS-disk pause journal had zero outstanding
entries. All 23 previously available deployments reported a ready replica.
Current remained unavailable because its image is missing.

## Rehearsal and activation

The incremental, isolated container restore, clean-VM and alert-delivery
gates passed. Activation and first scheduled run verification follow the
first successful dedicated Vault sync. The earlier independent encrypted Vault recovery points are
documented in the [initial recovery report](backup-verification-2026-12-07.md).

The trial used the installed release `automation-da7548bf05089b1f`. All 15
manifest entries and all eight installed unit files matched, and systemd unit
verification passed. The updated development tree passed 96 Linux fixture
tests in a transient service with production mounts and networking inaccessible.


The isolated VM recovered the original K3s node and all 24 captured
deployment UIDs. It used a signature-verified clean Ubuntu image after
read-only inspection found stale K3s state in the local template. The initial
API attempt failed because archived TLS configuration used the native
K3s data path. A fresh copy at that path recovered the API. The first worker
runtime used a restrictive file creation mask and blocked CoreDNS. Rebuilding
that runtime with the default K3s mask brought CoreDNS up. The worker restored
20 offline application digest aliases. All four restored CronJobs and Tailscale
were held, and the Current image exception was confirmed inside the guest.

The updated release `automation-cf52529574f610d6` passed the same hash and
systemd checks. The runner refused to acquire a competing lock while the
rehearsal held it.


The completed rehearsal used Backup snapshot `10689d14`. All 13 app groups
passed, covering 18 deployments and 13 local HTTP checks. PostgreSQL roles,
extensions and row counts matched across all seven databases. All 15 Lira
SQLite databases matched and Lira returned HTTP 200. Jellyfin's first HTTP
probe arrived before the server opened its port. A bounded HTTP retry passed
and is included in the rehearsal helper. The guest had no hardware NIC or
default route and verified its recovery media against the encrypted
snapshot's authenticated manifest.

VM201 returned to 30 GiB, the API reported ready, and 23 of 24 deployments
reported their expected ready replica counts. Current was the existing
exception. The automatic rollback timer was armed with a script on `/run`,
which is mounted `noexec`. Direct invocation was blocked. Explicit
invocation through Bash restored RAM and verified the live balloon target.
The runbook now specifies interpreter invocation for the watchdog. VM102,
its volumes and the associated rehearsal media were removed.

## Vault seed

Vault independently restored the encrypted app copy for run `20261208T205231Z`.
The receipt recorded 14,549 matching file and metadata entries, 31 SQLite
checks and seven PostgreSQL archive checks.

The first plaintext attempt, `20261209T004006Z`, was interrupted after copying
3.35 TB and before destination readback. A later attempt could not fit a fresh
copy with the required reserve. The original incomplete tree was preserved.
The Vault-only retry can reuse whole matching files from that tree and copies
missing or unfinished files. Publication requires a fresh readback against
the verified Backup manifest for every distinct destination file. Schedules
and retention remain disabled pending the overall Vault completion receipt.
