# AB-13 · K3s upgrade preflight, 2026-12-10

Proceed to an isolated rehearsal. Production sign-off requires successful forward hops and a timed rollback with restored data. This preflight used read-only observations from Studio, VM201 and Proxmox.

## Release selection

The official K3s stable channel resolved to **v1.37.3+k3s1**. Upstream maintains Kubernetes 1.37 through October 28, 2027. Start the rehearsal on the exact running v1.33.4+k3s1 binary. Use the following consecutive minor releases. Each tag published the amd64 binary, compressed air-gap image bundle and checksum manifest. The hashes below are publisher metadata. Verify the downloaded bytes when staging the offline media. [K3s channels](https://update.k3s.io/v1-release/channels) · [Kubernetes support dates](https://kubernetes.io/releases/) · [K3s manual upgrades](https://docs.k3s.io/upgrades/manual)

| Hop | Pinned K3s release | Published binary SHA-256 |
|---|---|---|
| 1 | [v1.34.13+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.34.13%2Bk3s1) | b9a7c47aab81db66d0253378ddea0d06f8a6dca4dace7a26db3f00fa2f0e3717 |
| 2 | [v1.35.11+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.35.11%2Bk3s1) | d8f79c8c5773ba5ac5709f20e2ad79019f2e61c9674a3a5d60b366f597cb5e97 |
| 3 | [v1.36.7+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.36.7%2Bk3s1) | 4fb5ac92de0e3a374e84120d2b4b593aa70e2b48a15a5f75fe5b609bf056122f |
| 4 | [v1.37.3+k3s1](https://github.com/k3s-io/k3s/releases/tag/v1.37.3%2Bk3s1) | 08ff1663d3e1aa392785c3d8928a33b296ccb6753037e00b490ce35a9810ec3c |

## Live baseline

- VM201 is an amd64 Ubuntu 24.04.3 single server, kernel 6.8.0-151-generic, cgroup v2, containerd 2.0.5-k3s2, SQLite datastore. API readiness passed. Node Ready was true and disk, memory and PID pressure were false. The installed binary SHA-256 is 10da34c350ab8a02e4513a6021046db9e9afecc31bae77419bc6444cbd7b1400.
- All 20 Deployments, 10 Tailscale proxy StatefulSets and the Traefik ServiceLB DaemonSet had their desired ready replicas. Historical failed pod records exist. Use controller readiness and newly created pods to evaluate regressions. There are zero PVCs and zero Kubernetes CronJobs. Check host mounts and systemd timers directly. Studio received the expected healthy JSON from Questionable over tailnet HTTPS.
- CoreDNS 1.12.3, local-path provisioner 0.0.31, metrics-server 0.8.0 and Traefik 3.3.6 are installed. All ten Ingresses use Tailscale. The operator image is pinned to digest 7ea50edd505a7e5502f9f424e7d1670151ea97cc0e2d2b7c1772c53a158434a3. The runtime also has v1.96.5 operator and proxy tags. Seven Tailscale CRDs are present. End-to-end compatibility with each hop requires exercise of the controller and proxies.
- API server metrics showed deprecated requests for core/v1 Endpoints and hub.traefik.io/v1alpha1 APIAccess. Neither metric supplied a removal release. This sample covers requests observed since API server startup. Tracked application YAML uses core/v1, apps/v1 and networking.k8s.io/v1, plus the client-side Kustomization API. Check stored CRD versions against the new charts and confirm EndpointSlice publication and service discovery per hop. Gateway API, Traefik and Traefik Hub CRDs are installed. There are zero HelmChartConfig overrides. The 1.35 line includes a Traefik chart provider-name change affecting ingress-nginx migration. Verify chart jobs and CRD reconciliation even though the applications use Tailscale. [K3s 1.35 release notes](https://docs.k3s.io/release-notes/v1.35.X)
- Studio kubectl is 1.34.1. Use each hop's bundled k3s kubectl on the node for verification, or provide a matching client on Studio before moving beyond 1.35. [Kubernetes version skew policy](https://kubernetes.io/releases/version-skew-policy/)
- The K3s systemd unit has no drop-ins. The standard K3s config directory contained only k3s.yaml, and the containerd config directory contained config.toml. Preserve the service unit, environment files and recovery set privately. Use the pinned binary replacement procedure to retain service configuration. The K3s certificate check reported valid certificates.
- Root had 18 GiB available, with 36 GiB already under /var/lib/rancher/k3s. Primary had 281 GiB available and its 92.66% use already triggers the critical alert. Backup had 1.7 TiB free and Vault 1.6 TiB. Measure peak image-unpack and rollback space on **root** separately from Primary. The latest success markers identified nightly run 20261210T070021Z and Vault run 20261209T100921Z. Take a fresh verified recovery point for the maintenance window.
- Proxmox had 3.9 GiB RAM available and 2.8 GiB swap in use. VM201 had 24 GiB available inside the guest. The local-lvm thin pool was 52.09% used. VMs 101 and 201 were running, templates 100 and 200 stopped. Recheck host memory immediately before booting a disposable guest. Use the documented host-side RAM rollback if ballooning VM201 is necessary.

## Rehearsal and decision

1. Prepare disposable storage and a clean, NIC-free guest following the [offline recovery procedure](automated-backups.md#repeatable-offline-procedure). Stage the original binary and each pinned binary and matching air-gap bundle on rehearsal media. Ensure media includes the pinned application images. Use the backup operation lock and monitor real host RAM and thin-pool use.
2. Restore the original cluster first. Record baseline API, CoreDNS resolution from a workload, representative database and application probes, mount identities and space. Keep restored Tailscale identities and outbound jobs isolated. Mount paths point only to rehearsal data.
3. Before each hop capture a consistent recoverable checkpoint of the previous binary, SQLite datastore, token, node password, TLS, configuration and relevant app state. Upgrade one minor, allow packaged charts to reconcile, then compare node, controllers, DNS, storage, metrics API and application probes to baseline. Record duration and peak storage by filesystem. Stop at the first regression.
4. Restore a prior checkpoint and matching binary together. Demonstrate API recovery, DNS and database-backed application reads and record elapsed time. The earlier clean-VM restore validated the backup mechanism. This rehearsal must also validate downgrade recovery across a K3s minor boundary. [K3s rollback](https://docs.k3s.io/upgrades/roll-back)
5. Before production, resolve the AB-4 coverage review and compare measured peaks plus rollback needs with available space. Provide a maintenance window outside backup and verification timers. Confirm the production-only checks at every hop: Tailscale operator reconciliation, ten ready proxies, HTTPS readiness from Studio, real storage identities and host schedule health. Verify the next scheduled backup and its receipt after the final hop. Keep the previous recovery point until acceptance.

## December 10 rehearsal evidence

- The four pinned amd64 binaries and their offline bundles passed each release's SHA-256 manifest. The Ubuntu Noble cloud disk passed the Canonical cloud-image signature and image checksum.
- Restic restored 38.778 GiB from Backup snapshot `3e679c18`, run `20261210T070021Z`. Restore took 5m56s and readback verified 8,189 files in 1m52s. The signed-image guest received a read-only archive on a rehearsal-owned disk. Its verifier matched the complete extracted tree to the manifest from the encrypted snapshot.
- The guest had no network adapter. Its original-version API came up and the recovered node UID matched the capture. The isolated guest used 3.25 GiB RAM with separate OS and app volumes. VM201's temporary runtime balloon reached 24 GiB, with the host rollback timer armed and its persistent maximum at 30 GiB.

### Forward hops and reversal

Baseline DNS succeeded from a workload. Bible returned HTTP 200. Kept restored two PostgreSQL databases, passed its roles, extensions and table-count checks, and returned HTTP 200. Each hop started from a Proxmox disk-and-memory checkpoint of the isolated guest. Each tested node/API readiness, DNS, Bible and Kept HTTP, mounted storage, the metrics API and packaged Deployment rollouts.

| Version | Elapsed including probes | Sampled peak additional root bytes during hop | Result |
|---|---:|---:|---|
| v1.34.13+k3s1 | 105 s | 1,318,572,032 | Passed after reapplying the bundled Traefik manifest. The rehearsal baseline had disabled Traefik with Helm reconciliation held, leaving a pending deletion when Helm started. |
| v1.35.11+k3s1 | 129 s | 974,602,240 | Passed after retrying cluster DNS during CoreDNS replacement. Subsequent probes used bounded retries. |
| v1.36.7+k3s1 | 100 s | 296,591,360 | Passed. Traefik and its CRD Helm releases also reported deployed after reversal. |
| v1.37.3+k3s1 | 98 s | 322,936,832 | API, DNS, workloads and metrics passed. Gateway API CRD Helm reconciliation failed. |

At 1.37.3 the controller invoked Helm with both `--server-side=false` and `--force-conflicts=true`. Helm rejected that combination. The install Job still reported Complete. Inspect the Helm result and deployed release status at every hop. Two open upstream issues describe this release-specific problem. [K3s issue 15100](https://github.com/k3s-io/k3s/issues/15100) · [K3s issue 15101](https://github.com/k3s-io/k3s/issues/15101)

VM102 rolled back from 1.37.3 to its 1.36.7 disk-and-memory checkpoint in **93 seconds including DNS and both application checks**. The measured forward-hop times exclude creating the checkpoints. Rehearsal root usage grew by about 2.4 GiB from the baseline through 1.36.7, and about 2.7 GiB through 1.37.3. Primary's largest sampled increase within a hop was 20 KiB. Production had 17 GiB available on root and 281 GiB on Primary during this run. Rehearsal checkpoints consumed separate Proxmox thin-pool space.

**Production decision:** target v1.36.7+k3s1 through the first three tested hops, or rehearse a later fixed 1.37 release before targeting that line. Kubernetes 1.36 has upstream maintenance through June 28, 2027. Allow a 60-minute maintenance window as an estimate, with a fresh verified recovery point beforehand and time reserved for storage, proxy and database-backed checks at each hop. The 93-second reversal used a complete rehearsal VM checkpoint. Production's passed-through storage and app writes require a separately consistent recovery point and may take longer. The offline guest exercised representative applications while Tailscale identities stayed held. Validate proxy reconciliation and HTTPS from Studio during production maintenance. AB-4's remaining coverage review is still a production gate per the preflight. [Kubernetes releases](https://kubernetes.io/releases/)

A fresh K3s process start on the restored v1.36.7 datastore also passed the in-pod DNS lookup, Bible readiness and Kept readiness. VM102, its three disks, all four checkpoints, both attached ISOs and the plaintext restore on Backup were removed. The host reported VM201 at 30,720 MiB actual and maximum RAM. The backup-operation lock was available and the nightly timer active. The production API, node, controllers and Studio-to-Questionable HTTPS check passed on the original v1.33.4+k3s1.

### Production execution · December 10, 2026

Andrew moved maintenance to the morning of December 10. VM201 completed the three approved hops and was verified on v1.36.7+k3s1 at 09:20 Toronto. All 31 controllers, ten Tailscale proxies, in-pod DNS, the metrics API, deployed Traefik Helm releases and Studio HTTPS readiness for Questionable, Bible and Kept passed at every hop. The final node was Ready with memory, disk and PID pressure false. Root had 14 GiB available, Primary 281 GiB. All four backup timers were active, the common operation lock was free, and the external Studio probe passed.

Proxmox holds paired read-only thin snapshots of VM201's OS and Primary logical volumes from a clean VM shutdown immediately before each hop. Names follow `pve/ab13_before_TAG_disk_N`, with tags 1334, 13413 and 13511 and disk numbers 0 and 1. Each pair has a matching VM configuration in `/var/tmp/ab13-production-20261210` on Proxmox. Backup and Vault are separately mounted physical volumes. Reverting a pair would roll back application writes since that checkpoint. Thin-pool data use after creating the three pairs was 52.15%. The original maintenance automation was deleted. A one-time 06:00 Toronto check on December 11 will verify the first post-upgrade nightly receipts.
