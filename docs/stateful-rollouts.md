# Stateful storage and workload rollouts

On December 10, 2026 the live cluster used host directories for persistent application data. All 21 distinct live hostPath directories existed and resolved to the intended filesystem UUID. There were no PVs or PVCs. Primary is ext4 UUID `d086f758-5c91-41d4-84a6-0aa7d89a411d`. Backup is ext4 UUID `0a9b9252-ee36-4fd4-94f9-72c2de8e49e8`. Kept mounts Backup directly. Vault has no workload mounts.

| Workload | Directories under /mnt/primary/k3s-storage | Other storage |
| --- | --- | --- |
| Audiobookshelf | audiobookshelf-config, audiobookshelf-metadata, audiobooks | |
| Bible | bible-data | |
| Calibre-Web | calibre-web-config, ebooks | |
| Copyparty | files, audiobooks, ebooks, copyparty-config | |
| Samba | files | |
| Home Assistant | homeassistant-config | |
| Immich | immich/upload, immich/library, immich/ml-cache | |
| Immich PostgreSQL | immich-postgres | |
| Jellyfin | jellyfin-config, files/media | Disposable cache |
| Kept | kept-data, kept-config | /mnt/backup/kept |
| Kept PostgreSQL | kept-postgres | |
| Lira | lira-data | |
| Matter.js Server | matterjs-server-data | |

## Startup and recovery

Install [20-homelab-storage.conf](../systemd/k3s.service.d/20-homelab-storage.conf) as `/etc/rancher/k3s/homelab-storage.systemd.conf` and link `/etc/systemd/system/k3s.service.d/20-homelab-storage.conf` to it. The encrypted host recovery set captures the source under `/etc/rancher/k3s`. On a rebuilt node, recreate the link before starting K3s. Run `systemctl daemon-reload`, inspect `systemctl cat k3s` locally, and verify both `findmnt` commands before a controlled start. The unit orders K3s after both mounts, ties its lifetime to the mount units, and checks the exact mountpoint, ext4 type and filesystem UUID before each start. Losing either required disk can take the single-node API offline. Diagnose and restore the correct mount through SSH or the Proxmox console. For a disk replacement, validate restored data and update the expected UUID in the drop-in and the repository. This guard applies at service start. A device I/O failure while a filesystem remains mounted requires separate host monitoring.

Immich PostgreSQL and Jellyfin require their existing durable data directories. Pre-create or restore those directories with their original ownership on a verified volume during recovery. Other applications with DirectoryOrCreate can still create directories on the verified filesystem during initial provisioning. This includes Immich's disposable ML cache. Before recovering an existing application, restore its data before allowing the controller to start. Never use an empty directory as a substitute for a missing database.

## Deployment and rollback

Coordinate with the host backup operation. Check a completed, verified recovery receipt, API readiness, application readiness and disk identities first. Apply one workload at a time. Both PostgreSQL Deployments need one replica and Recreate. For a pod template change, expect database downtime from old pod termination through new pod readiness. A strategy-only edit does not restart the pod. Keep the prior image digest and compatible data layout. Use `kubectl --context default -n immich rollout undo deployment/postgres --to-revision=<verified-compatible-revision>` for a compatible pod-template rollback. Check the Deployment still uses Recreate. For a database major-version change or incompatible schema migration, restore a compatible verified backup in isolation before switching traffic.

Samba startup and readiness perform an anonymous SMB handshake on the local IPC share. Liveness checks the listening SMB port. Validate authenticated access through the files share independently. Jellyfin startup, readiness and liveness call the server's HTTP health endpoint on port 8096. Both startup probes allow five minutes. Check Jellyfin playback separately from HTTP health. Jellyfin uses Recreate to keep overlapping revisions from opening the same configuration database. FreshRSS was retired December 9 and has no live workload.

## Isolated validation, December 10

The rehearsal used K3s v1.36.7+k3s1, the three production image digests and synthetic data on a NIC-free guest. For each required mount, a missing mount unit blocked K3s startup. Substituting a directory from a different ext4 filesystem also blocked startup and left the directory empty. With both expected filesystems mounted, the node became Ready.

During an Immich PostgreSQL rollout, the old pod reached its terminal phase before the replacement ran. An existing SQL row survived a compatible rollback and reapplication. The initial forward rollout and query took eight seconds in the guest. Samba accepted an authenticated share listing after rollout and rollback. Jellyfin returned Healthy after rollback and reapplication. Temporarily suspending each application process made its Service endpoint unready. Both endpoints recovered with the original pod and unchanged restart count after the process resumed.

A second test shut down the populated rehearsal VM, detached only its Backup disk, and cold-booted it. K3s and its workload containers stayed down, the Backup mountpoint remained empty, and an explicit K3s start failed on the missing dependency. After reattaching the same scratch disk and cold-booting again, the existing database row, authenticated SMB listing and Jellyfin health check all passed.

## Production verification, December 10

Fresh Backup run `20261210T161512Z`, encrypted snapshot `545d906a3b3e`, passed restored-file, SQLite and PostgreSQL archive checks before deployment. K3s restarted with both mount dependencies and the UUID checks active. The node became Ready, and all 31 workload controllers met their desired counts.

Immich's old PostgreSQL pod reached Succeeded before the replacement ran. A separate database client observed about six seconds of unsuccessful readiness samples. The new pod became Ready at 16:53:34 UTC. The sampling process ended before its next successful sample, so this is a lower bound on the Service interruption. A new connection through the PostgreSQL Service committed no persistent test data and passed a transactional write/read check. Through the signed-in tailnet client, Immich created, read back and deleted an empty test album. A subsequent list confirmed it was gone.

Samba passed authenticated share listing through LAN port 30445, and Studio reached that port. Jellyfin reported Healthy through both the Kubernetes Service and tailnet HTTPS. Safari played a movie from the signed-in library, advanced from 6.7 to 14.8 seconds with decoded video dimensions and no player error, then paused. An immediate Service check for each application briefly failed after Kubernetes reported the rollout complete. Rechecking after endpoint propagation passed. Allow for that interval when verifying future rollouts.

The deployed manifests had no diff against the three repository files. K3s and the nightly backup timer were active and the backup operation lock was available. The disposable VM, its disks and its test ISOs were removed. Proxmox reported production VM201 back at 30,720 MiB actual and maximum RAM.
