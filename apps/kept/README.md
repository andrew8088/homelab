# Kept

Self-hosted home inventory at [kept.twin-barley.ts.net](https://kept.twin-barley.ts.net),
available on the tailnet through the existing Tailscale Kubernetes operator.

Upstream: [keptinventory/kept](https://github.com/keptinventory/kept), release
[1.14.7](https://github.com/keptinventory/kept/releases/tag/v1.14.7).
The application and PostgreSQL images are pinned by digest. The PostgreSQL role
initializer is copied unchanged from that release's `charts/kept/files/roles.sh`.

## Runtime and storage

One Kept replica and a dedicated PostgreSQL 18 database with pgvector run on
`k3s-prod`. Both use `Recreate`, resource limits, health checks, non-root users,
read-only container filesystems, and no Linux capabilities or Kubernetes API
token. The application waits for PostgreSQL and runs `kept migrate` before it
starts serving. Public registration is closed; first-run setup still creates
the first administrator.

CPU requests are 25m each for the app/migration and PostgreSQL, with a one-core
limit each. The node already reserved 3,940m of its 4,000m CPU at installation,
despite using only about 330m; these small reservations let this household app
schedule and burst into the otherwise idle capacity.

| Host path | Purpose | UID:GID |
| --- | --- | --- |
| `/mnt/primary/k3s-storage/kept-postgres` | PostgreSQL data, including inventory and accounts | `999:999` |
| `/mnt/primary/k3s-storage/kept-data` | Uploaded photos/documents and backup scratch/cache | `10001:10001` |
| `/mnt/primary/k3s-storage/kept-config` | Persistent runtime configuration, including generated push keys | `10001:10001` |
| `/mnt/backup/kept` | Encrypted restic backups, on a separate disk | `10001:10001` |

The directories must already exist. `hostPath: Directory` makes a missing data
mount fail instead of silently initializing replacement storage on the root disk.
Temporary files use memory-backed `emptyDir` volumes.

## First deployment

The VM must expose SSE4.2 / x86-64-v2 CPU instructions. Kept's sharp/libvips
prebuilt binary requires them even during migrations. On this physical
i3-8100 host they exist, but the VM's original default KVM CPU profile hides
them. Check the actual image, without needing a ready app:

```sh
./scripts/verify-kept-cpu.sh
```

Before pulling images, check root-disk capacity: containerd stores both image
blobs and their unpacked files on `/`. These two images add approximately
1.3 GB before filesystem overhead. Keep adequate free space above the node's
5% eviction threshold. Disk expansion requires the user's approval.

Provision three 1Password items in vault `homelab`, each tagged `kept`, with
exactly these titles and field labels. These become Kubernetes Secrets through
the repository's existing `scripts/secrets.sh` integration:

| Item/Secret | Fields |
| --- | --- |
| `kept-postgres` | `POSTGRES_PASSWORD` |
| `kept-db` | `KEPT_DB_OWNER_PASSWORD`, `KEPT_DB_APP_PASSWORD`, `KEPT_DB_AUTH_PASSWORD`, `KEPT_DB_SYSTEM_PASSWORD` |
| `kept-secrets` | `KEPT_SECRET_KEY`, `KEPT_AUTH_SECRET`, `KEPT_BACKUP_PASSWORD`, `KEPT_SETUP_CODE` |

Use independently generated 32-byte hex values for passwords and keys. The
setup code is six Crockford base32 characters (`0123456789ABCDEFGHJKMNPQRSTVWXYZ`).
Preserve these values on later deployments: changing database password Secrets
does not update existing PostgreSQL role passwords. The app never receives the
PostgreSQL superuser credential.

After checking the two filesystems are mounted, prepare only Kept's directories:

```sh
ssh k3s-prod 'sudo bash -s' <<'REMOTE'
set -eu
mountpoint -q /mnt/primary
mountpoint -q /mnt/backup
install -d -m 0700 -o 999 -g 999 /mnt/primary/k3s-storage/kept-postgres
install -d -m 0700 -o 10001 -g 10001 \
  /mnt/primary/k3s-storage/kept-data \
  /mnt/primary/k3s-storage/kept-config \
  /mnt/backup/kept
REMOTE
./scripts/deploy.sh kept
kubectl --context default -n kept rollout status deployment/kept-postgres --timeout=300s
kubectl --context default -n kept rollout status deployment/kept --timeout=600s
```

Open the HTTPS address, enter `KEPT_SETUP_CODE` from `kept-secrets` in 1Password,
and choose your administrator account's email and password. The setup code
stops working after the first administrator exists. SMTP and AI are optional
and are not configured by this deployment.

Deployed and verified on 2026-11-23. The first administrator account is left
for the owner to create through the setup page.

## Backups and recovery

Kept's own worker makes nightly encrypted restic snapshots at **07:30 UTC**
(02:30 EST / 03:30 EDT), retaining 7 daily, 4 weekly, and 6 monthly snapshots.
It also takes a snapshot before migrating a populated database. Backups include
the database, local files, and a readable inventory export; the encryption keys
must be kept separately in 1Password and the recovery kit.

Save the kit in 1Password or another private location off the cluster. Its
output contains secrets; do not commit it or paste it into logs:

```sh
umask 077
kubectl --context default -n kept exec deployment/kept -- \
  kept admin recovery-kit > /private/tmp/kept-recovery-kit.txt
```

The initial complete recovery kit was saved and read back successfully in
the `homelab` vault as **`kept-recovery-kit`**, tagged `kept-recovery`. That
separate tag keeps the recovery note out of `scripts/secrets.sh`'s item list.
Generate and save a fresh kit after changing encryption keys or backup settings.

After saving the kit, use Admin → Backups to inspect the configuration and
Admin → Status to confirm backup health. Operator checks:

```sh
kubectl --context default -n kept exec deployment/kept -- kept admin backup
kubectl --context default -n kept exec deployment/kept -- kept admin backup --list
kubectl --context default -n kept exec deployment/kept -- kept admin backup verify --read-data 100%
```

Initial backup validation on 2026-11-23 created snapshot `7b1ccbbd`
(4 files, 1,766,678 bytes added) in `/mnt/backup/kept/restic`. The snapshot was
listed successfully, and `restic check` read 100% of the repository's data and
reported it sound. This is the initial empty instance, before account setup.

Restore uses `kept admin restore <snapshot-id>` with the owner database login,
matching keys and backup configuration. Stop serving first and follow the
[upstream restore guide](https://keptinventory.info/admin/restore/). A manifest
rollback does not reverse database migrations; PostgreSQL major upgrades need
a dump and restore.

## Updating and verification

Update the application tag/digest in `kustomization.yaml`, review the release
notes, and apply the directory. The changed image starts a new pod, whose
migration init container takes the pre-upgrade snapshot. ConfigMap changes also
roll pods because their generated names include a content hash. When only
Secrets change, restart the application after syncing them.

```sh
kubectl --context default apply -k apps/kept
kubectl --context default -n kept rollout status deployment/kept --timeout=600s
kubectl --context default -n kept get pods,service,ingress
curl --fail https://kept.twin-barley.ts.net/healthz
curl --fail https://kept.twin-barley.ts.net/readyz
curl --fail https://kept.twin-barley.ts.net/version
```

Initial tailnet verification returned HTTP 200 for `/`, `/healthz`, `/readyz`,
`/version`, and `/api/v1/setup`, with trusted TLS. `/version` reported 1.14.7
at revision `f74f2f39161ab8caa5992978a5ac0aa2580e0672`. The browser loaded the
setup-code screen, and the setup API confirmed that the first admin was needed.

`KEPT_TRUSTED_PROXIES` matches this node's current pod CIDR (`10.42.1.0/24`),
where the operator's proxy runs. Review it if the cluster network changes.

## Root-disk expansion (2026-11-23)

Preflight found `/dev/sda1` in `k3s-prod` 92% full, with 2,645,684,224 bytes free.
The image budget would leave approximately 1.3 GB, below the node's 5% cutoff
(approximately 1.6 GB).

With the user's explicit approval, Proxmox VM **201**'s **`scsi0`** was grown
from **32 GiB to 64 GiB**, then guest partition 1 and its ext4 filesystem were
grown online. The disk is `local-lvm:vm-201-disk-0` (`/dev/pve/vm-201-disk-0`)
on `pm`'s `local-lvm` thin pool, which has approximately 3.8 TiB available.
This was a one-way increase in disk size. No reboot, file deletion, or change
to the data/backup disks was needed. Commands run:

```sh
ssh pm 'qm resize 201 scsi0 64G'
ssh k3s-prod 'sudo growpart /dev/sda 1 && sudo resize2fs /dev/sda1'
ssh k3s-prod 'df -h /; lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS'
```

After expansion, `/` reported 61 GiB usable, 28 GiB used, and 34 GiB available
(45% used). The node remained Ready, with DiskPressure, MemoryPressure, and
PIDPressure all false.

## CPU compatibility fix (2026-11-23)

The minimal PNG-conversion probe fails in the VM with `Unsupported CPU:
Prebuilt binaries for Linux x64 require v2 microarchitecture`. The same image
and probe work in local Docker. Host CPU flags include SSE4.2, SSSE3, SSE4.1,
POPCNT and AES; the guest's original default KVM CPU profile omitted them.

With the user's explicit approval, VM 201's CPU type was set to
`x86-64-v2-AES`, then **only that VM** was gracefully shut down and started so
the new QEMU CPU model took effect. This temporarily interrupted every app on
`k3s-prod`. The Proxmox host and separate Pi-hole VM stayed running.

```sh
ssh pm 'qm set 201 --cpu x86-64-v2-AES'
ssh pm 'qm shutdown 201 --timeout 120'
ssh pm 'qm start 201'
./scripts/verify-kept-cpu.sh
```

If graceful shutdown times out, inspect the VM and stop; do not force it off.
After startup, the guest exposed the required instructions and the native
PNG-conversion probe passed (90-byte PNG). Kept's migration init container
exited successfully, both Deployments became ready, and the node was Ready
without disk, memory, or PID pressure. Every pod that was ready before the
restart recovered. Pre-existing unhealthy workloads were left unchanged.

The original VM configuration had no explicit `cpu` setting (Proxmox's
`kvm64` default). Rollback would remove the setting with `qm set 201 --delete
cpu` and require another graceful shutdown/start; Kept's native dependency
would then fail again.
