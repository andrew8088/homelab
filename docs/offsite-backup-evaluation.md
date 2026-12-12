# Backblaze B2 evaluation for homelab recovery

Use a dedicated private Backblaze B2 bucket as a third destination for selected
data after a small independent restore trial. Keep the existing Backup and Vault
jobs. The drives share the Proxmox host, so the proposed copy covers a site loss.
Budget **US$4.52–5.56 per month** for an initial 0.65–0.80 TB of stored data,
including retained versions. This is an estimate before tax. The bucket and
production upload are outside this evaluation.

## Data to recover

| Priority | Source checked December 12, 2026 | Uncompressed size |
| --- | --- | ---: |
| Restore service first | Verified encrypted app snapshot `0deaa672`, including database dumps, K3s datastore, server token, configuration, deployment manifests, exact images and utilities | 43.7 GB |
| Restore personal files next | Primary photos, family videos, database exports, the iCloud Drive export and work archives | 326.6 GB |
| Preserve Vault-only candidates | Entire Vault iPhone photo tree until content checks establish which files are redundant | 230.5 GB |
| Review before expanding | Vault media library, historical file tree and older VM exports. Keep original media, one-off documents or source, and recovery material only where no current equivalent is verified. | See findings below |

The first three rows total about 601 GB before Restic compression and
deduplication. The verified bulk manifests from December 7–12 recorded 35.7 MB
of new or changed content across the selected Primary folders. The December 12
app job added 1.12 GB of compressed Restic data to its existing local repository.
Budget 0.5–2 GB per day for the incremental app and file sets until the pilot has
its own measurements. Treat the older Vault folders as one-time imports unless
their use changes. Re-estimate after major photo imports or image updates.

The Vault size comparison used the entire December 12 verified bulk manifest.
One iPhone video (46.7 MB), 619 media library files (49.7 GB), 4,053 files in the
historical tree (2.3 GB), and 17,287 files in the older VM export tree (183.9 GB)
had no same-size counterpart there. Files of equal size still need SHA-256
comparison before deduplication. Some of the unmatched historical and VM data
will be replaceable software or build output. Include the phone tree in the
initial scope. Have the data owner identify original recordings, custom assets,
and older databases or Pi-hole exports among the other candidates before
expanding. If all the unmatched candidates from those three trees prove
necessary, budget 0.9–1.1 TB with headroom, about US$6.26–7.65 monthly. If the
owner wants to import whole historical trees pending review, size them
separately. Exclude replaceable downloads and commercial media from the initial
off-site copy.

## Cost and time

Backblaze lists pay-as-you-go B2 at US$6.95 per decimal TB-month, with free
egress up to three times average monthly storage and US$0.01/GB beyond that.
One full 601 GB download normally fits under the allowance once the bucket
holds the baseline through the month. If all 601 GB were billable, egress would
be about US$6.01. Allow for repeated trial transfers and lower prorated average
storage during month one. [Backblaze B2 pricing](https://www.backblaze.com/cloud-storage/pricing)

| Recovery data | Upload at sustained 20 Mbps | Upload at sustained 50 Mbps | Download at sustained 200 Mbps |
| --- | ---: | ---: | ---: |
| App recovery snapshot (43.7 GB) | 4.9 h | 1.9 h | 29 min |
| App and selected Primary files (370 GB) | 41 h | 16.5 h | 4.1 h |
| Full first phase including Vault photos (601 GB) | 67 h | 27 h | 6.7 h |

These are transfer times based on assumed sustained payload throughput. Measure
the actual throughput from the trial. Recovery also needs a clean host,
repository verification, application database restores and app checks. Reserve
at least half a day after the app data download for the service recovery drill
and a full day for the initial set. Record the measured times in the drill.

## Repository, credentials and deletion protection

Use Restic's S3-compatible B2 backend with a new repository password. Copy
selected verified app snapshots from the local Restic repository into a
dedicated prefix. Back up only the selected bulk and Vault paths into a second
Restic prefix, using completed read-only backup points where available. Start
with 14 daily, 8 weekly and 6 monthly recovery points. Recheck repository size
before extending retention. Keep the production host's upload credentials out
of retention and account administration. Verify which scoped key permissions
Restic requires for object reads, writes and lock cleanup in the trial. Keep
restore and maintenance keys separate, enable MFA, and retain the B2 endpoint,
bucket and prefix identifiers, password, recovery key instructions and account
MFA recovery material in 1Password and an independently accessible recovery
record. [Restic B2 repository setup](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html#backblaze-b2) · [Backblaze S3 app key permissions](https://www.backblaze.com/docs/cloud-storage-s3-compatible-app-keys)

Test deletion resistance explicitly. Restic creates and removes lock objects and
repack/maintenance operations delete obsolete objects. Avoid default Object
Lock or automatic age deletion on the active Restic repository until those
operations have been tested. One independent option is to generate periodic,
self-contained encrypted recovery packs with a manifest, upload them into a
separate Object Lock-enabled bucket using a write-scoped key, and put at least
one verified pack under a tested 30-day retention period. Account management
and any retention bypass stay off the node. Budget locked copies separately at
US$0.70 per additional 100 GB-month. Verify reads and deletion protection with
the actual trial credentials. [Backblaze Object Lock](https://www.backblaze.com/docs/cloud-storage-object-lock)

## Trial from another machine

1. Start with 2–5 GB of owner-approved files and a sanitized application export
   in a private trial bucket. Save an authenticated filename, size and SHA-256
   inventory locally. Record upload rate, daily changed-object volume and B2
   billable storage. Add a separate small immutable test object.
2. On a second machine without the node's credentials, retrieve the recovery
   instructions and password independently. Use the scoped restore key to run
   Restic with `--no-lock`, check the test repository, and `restore --verify`
   the exact snapshot into an empty encrypted disk or directory. Compare SHA-256
   against the inventory and open a photo and the restored application export.
   Record restore duration and any configuration needed to start the app.
3. Verify that the day-to-day key cannot delete the immutable trial object.
   Confirm the separate maintenance key can manage the regular test repository.
   Use the actual transfer data to agree on the production scope, time and
   spending limits before transferring live recovery material.
