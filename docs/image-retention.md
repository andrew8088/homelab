# Image retention and rollback

## Retained releases, 2026-12-10

Retain these Linux/amd64 image digests for active application controllers, including init containers, the Tailscale operator and its generated proxies. K3s system images follow the K3s release. The live controller inventory was matched by manifest digest to `extras/image-inventory.json` in the readback-verified Backup snapshot `3e679c18` (run `20261210T070021Z`). The receipt for this snapshot records four verified OCI archive hashes. The inventory identifies any digest packaged in a supplemental registry archive.

| Workload namespace | Retained image |
| --- | --- |
| bible | `busybox:1.37@sha256:9db7b59979c38555a39def84a31fb98b5296952f9e3afd4f6f11f05b07adfab0` |
| copyparty | `copyparty/ac:latest@sha256:ffcff10d6af531bc237ab09a2df6e591fb46bfd580366e956f8c964f138d2a1c` |
| bible | `docker.io/library/bible@sha256:0e586cf602e4a458b590f59465c1f5563bc3a5e5b95151cd076582736e85feac` |
| lira | `docker.io/library/lira@sha256:755bf8661a61e3fe0fe2dd2ea3c7824b9051b5984eeae1df4de099a346f2e2fa` |
| questionable | `docker.io/library/questionable@sha256:64d8976b3cad2af7b99b7d05078d4f5ea231d372138597f56e9f75aff941cc75` |
| immich | `docker.io/valkey/valkey:8-bookworm@sha256:fea8b3e67b15729d4bb70589eb03367bab9ad1ee89c876f54327fc7c6e618571` |
| copyparty | `dperson/samba:latest@sha256:66088b78a19810dd1457a8f39340e95e663c728083efa5fe7dc0d40b2478e869` |
| audiobookshelf | `ghcr.io/advplyr/audiobookshelf:latest@sha256:60064c23f32fd9099fd39e82c5132c51701d1221135bbca04cd099b589e1edc3` |
| homeassistant | `ghcr.io/home-assistant/home-assistant:stable@sha256:493a07e8f6530fc640223f4a0a5248f20a61ca2f718bb1d31efbf08a2c5ea28f` |
| immich | `ghcr.io/immich-app/immich-machine-learning:release@sha256:60dfcf266a9ef3b7376f5678e8c980d4fb61db5fc48c078fe8a326ab1535d60d` |
| immich | `ghcr.io/immich-app/immich-server:release@sha256:79cc1623323d5894922686d8743b4780181428f98eecbfb58ce12c41ef02d1ea` |
| immich | `ghcr.io/immich-app/postgres:14-vectorchord0.4.3-pgvectors0.2.0@sha256:c44be5f2871c59362966d71eab4268170eb6f5653c0e6170184e72b38ffdf107` |
| kept | `ghcr.io/keptinventory/kept:1.14.7@sha256:e346925dc007d16e2eaab91a20e1c5313734957acb54eeec456d40d5cf813ab3` |
| matterjs-server | `ghcr.io/matter-js/matterjs-server:1.6.0@sha256:9eb98c839d0b4b07f9230b96ad52de570f7f2a7c286c5992b4c04b6b26c08a3f` |
| jellyfin | `jellyfin/jellyfin:latest@sha256:fea863d0cd9ec445985d9c75fc6ed64e38a1d2766cf0c250a33d553f4fc1b771` |
| calibre-web | `lscr.io/linuxserver/calibre-web:latest@sha256:1b7f45f085134ffef3e64213a0a63d4f904919ea5c45bb556be5287ee6fa9134` |
| kept | `pgvector/pgvector:0.8.6-pg18-bookworm@sha256:2ba9ca5f2e7daa0f0e7723cba1ee9167bab54efd3640516a44ac1a928dd67e7a` |
| immich | `postgres:16@sha256:4215dcdd33f3e863e4a30e50f421f271c5a7d9d4374731d8d4c6a6d212dd973c` |
| tailscale | `tailscale/k8s-operator@sha256:7ea50edd505a7e5502f9f424e7d1670151ea97cc0e2d2b7c1772c53a158434a3` |
| tailscale | `tailscale/tailscale@sha256:dbeff02d2337344b351afac203427218c4d0a06c43fc10a865184063498472a6` |

Also retain Lira `docker.io/library/lira@sha256:f86fbae760382ccd398927373a8a2aef9f3748508eece1c440d1c872986420c5` (archive tag `rollback-0.24.0-20261127`). For other active apps, the current pin and its matching data snapshot are the recovery baseline. Historical ReplicaSets with moving tags do not establish a distinct recoverable version. Current, Habits, Metabase and FreshRSS have no deliberately retained rollback release. Historical backups can contain additional images.

## Recovery and rehearsal

Restore the chosen snapshot's `extras/container-images.tar`, supplemental `extras/registry-image-*.tar`, image inventory, archive proof files and matching application data. Verify the restored archives against the authenticated snapshot manifest. Look up the desired digest in the inventory. Import its archive with `k3s ctr -n k8s.io images import --local --platform linux/amd64 ARCHIVE` on an isolated recovery node. If necessary, recreate a local alias with `k3s ctr -n k8s.io images tag ARCHIVED_TAG REPOSITORY@sha256:DIGEST` after verifying the source tag's manifest digest in `images ls`. Check the alias's digest before starting the pinned workload. A public image can also be pulled by its exact digest. Restore stateful apps with their compatible database snapshot when migrations preclude an image-only rollback.

On December 10 the Lira rehearsal restored and verified 159 MiB of Lira files from this snapshot. It extracted both Lira releases from the matching OCI archive, checked each referenced blob by SHA-256, imported them into a new containerd namespace and recreated both manifest-digest aliases. The active pin ran first and 0.24.0 ran second against the same private copy of the data. Each container had only loopback networking and returned HTTP 200 at the root. After each run all 15 SQLite databases passed integrity checks and matched the initial table definitions and row counts. This exercises startup and schema compatibility. Application write paths were outside the rehearsal. The temporary containers, namespace and restored files were removed.

## Release and cleanup policy

1. Before an upgrade, record the current immutable pin, matching manifest revision, database version and verified backup snapshot. Preserve the previous known-good release and compatible data through the rollout and rollback rehearsal. Review release notes for migrations.
2. For each new release, update pins using the [release procedure](image-pinning.md). Verify readiness, the running digest and the next backup's archive coverage. Rehearse a representative downgrade against restored data before retiring the former rollback point. Keep a recovery point containing every required image and compatible database across backup rotation.
3. Leave routine disk reclamation to kubelet image garbage collection. Review locally produced tags against the retained digests, live Pods, init containers, scheduled workloads, release manifests and recovery archives before any targeted removal. Bible and Questionable's local latest tags resolve to active pins. Lira's twelve rollback tags preceding 0.24.0 are outside the selected set. Recheck references and backup recoverability at removal time. Avoid blanket containerd or CRI pruning.
