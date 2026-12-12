# K3s LAN exposure

## December 10 baseline

VM201 is a single IPv4 K3s node with an IPv6 LAN address. UFW's incoming and routed defaults were deny, but wildcard IPv4 and IPv6 allows admitted TCP 22, 6443, 10250, 80 and 443. From a disposable routed network on the node, new TCP connections reached SSH, the API and kubelet on **both** node address families. Proxmox's guest agent independently executed a command on VM201, providing a recovery path independent of its network.

| Surface | Observed dependency |
| --- | --- |
| Calibre-Web TCP 30083 | The LAN NodePort was added for OPDS e-readers in commit `6e2989a`. The tailnet Ingress is independent. |
| Samba TCP 30445 and 30139 | The 30445 NodePort passed authenticated SMB file operations in AB-12. Port 30139 maps to NetBIOS session service. |
| Traefik TCP 80 and 443, NodePorts 32318 and 30123 | K3s Helm manages the LoadBalancer. All ten application Ingresses select Tailscale. No Traefik IngressRoute, Gateway or HTTP/TCP/UDP/TLS/gRPC route was present at review time. |
| SSH and API | Studio was observed at 192.168.0.132. Recent successful SSH logins also came from .100 (Proxmox) and .165. |
| Kubelet | The metrics-server pod connects to the node on 10250. Pods also connect to the API on 6443. The assigned IPv4 pod subnet is 10.42.1.0/24. |
| Home Assistant and Matter | Host-networked listeners and IPv6 Thread reports support LAN discovery and integrations. Preserve the existing Thread UDP rule. |
| Habits PostgreSQL | Retired. No live NodePort. |

Evaluate Kubernetes-published ports through Service and packet-filter state as well as host sockets. NodePort and ServiceLB traffic can be translated before the host INPUT chain. A UFW INPUT rule alone does not establish that a published Service is inaccessible.

## Kubelet firewall change

Removed the wildcard IPv4 and IPv6 allows for TCP 10250. Loopback retains access through UFW's existing local rule. IPv4 traffic arriving on cni0 from the assigned pod subnet can reach 192.168.0.30:10250. This preserves the metrics-server path across pod address changes. The scope is the pod subnet, not an individual pod identity.

The same disposable network that connected before the change timed out on 10250 for both node addresses afterward. SSH and API connections from that test network still succeeded at this checkpoint. A fresh connection from a running pod to kubelet succeeded, pod exec worked and the Metrics API returned node usage. The automatic rollback timer was stopped after verification. Root-only pre-change UFW files and their recovery script are in `/var/backups/ab10-kubelet-20261210` on VM201. Use the Proxmox console to recover if network access is unavailable. Restoring this snapshot also restores the other UFW rules of that date.

## Giga Hub inspection

The authenticated IPv4 forwarding table showed seven UPnP-created Tailscale UDP mappings to internal port 41641. None listed VM201's MAC address or any of the TCP ports under review. DMZ was off with no active device selected. The UPnP and IPv6 toggles were on. The forwarding page is explicitly IPv4-only, so these observations do not establish IPv6 WAN reachability. No router setting was changed.

## Applied port retirements and reversal

- **Samba 30139/TCP** previously published NetBIOS session service. Direct SMB on 30445/TCP has passed authenticated client file operations. To restore NetBIOS for a legacy client, add a port named `netbios` with `port: 139`, `targetPort: 139` and `nodePort: 30139` to `apps/copyparty/samba-service.yaml`, then run `kubectl --context default apply -f apps/copyparty/samba-service.yaml`. Verify both ports from a LAN client. This change only needs a Service update.
- **Traefik LAN 80/443 and NodePorts 32318/30123** previously exposed a controller with no configured application routes. Keep the controller and cluster-internal Service for future use. To restore the exact previous ports after conversion to ClusterIP, set the `kube-system/traefik` HelmChartConfig values to `service.spec.type: LoadBalancer`, `ports.web.nodePort: 32318` and `ports.websecure.nodePort: 30123`, after checking those NodePorts are available. Edit and apply `apps/traefik/helmchartconfig.yaml` with `kubectl --context default apply -f apps/traefik/helmchartconfig.yaml`, wait for the packaged Helm release to reconcile, and verify the LoadBalancer address, ServiceLB pods and both LAN listeners. Restore any removed host firewall permissions only for the intended clients.

On December 10 both changes were applied. The packaged chart uses `service.spec.type`; the legacy `service.type` value alone did not change the live Service. Traefik reconciled to ClusterIP and its ServiceLB DaemonSet disappeared. Removed wildcard UFW allowances for TCP 80 and 443 in both address families. Studio could no longer connect to 30139, 80, 443, 32318 or 30123 on the IPv4 LAN address. Authenticated SMB listing on 30445, Calibre-Web HTTP on 30083, and HTTPS on all ten Tailscale Ingresses passed. SSH and API source restrictions remain pending confirmation of management devices.

## December 11 SSH source attribution (AB-20)

Andrew confirmed two Pi-hole DHCP reservations and designated these Macs as the only SSH clients for Proxmox and k3s-prod. SSH key authentication remains necessary. The reservations stabilize their IPv4 addresses.

| Source | Evidence on k3s-prod | Intended access |
| --- | --- | --- |
| Studio, Mac Studio (`192.168.0.132`) | Accepted logins to `k3s` matched Studio's configured public key and its current lease. | SSH to both hosts. Studio also administers Kubernetes and runs the LAN API health probe. |
| Stratos, MacBook Air (`192.168.0.165`) | Accepted logins to `k3s` used a distinct authorized key labeled for Stratos. The owner confirmed the device and reservation. | SSH to both hosts and direct Kubernetes API access, confirmed during AB-10. |
| Proxmox (`192.168.0.100`) | The key accepted for `k3s` matched a public key on Proxmox. | Historical source only. Exclude from the incoming SSH allowlist on k3s-prod. Use the independent guest console for recovery. |

In the opposite direction, the Proxmox journal confirmed that k3s-prod uses the restricted VM201 configuration-export key described in [backup operations](automated-backups.md). A Proxmox firewall rule permitting SSH only from the two Macs would also block that backup step. AB-21 should replace or retire the export path and verify VM201 configuration capture in a fresh recovery set before applying that rule. AB-10 can scope incoming SSH on k3s-prod independently. Test IPv6 separately and preserve required pod and Studio access when scoping the Kubernetes API. This attribution review made no firewall or SSH changes.

## December 11 SSH enforcement on VM201 (AB-10)

UFW permits incoming TCP 22 on eth0 to 192.168.0.30 from Studio and Stratos at their reserved IPv4 addresses. The wildcard SSH allows were removed in both IP families. An application pod could still connect because Kubernetes accepted its traffic earlier in the input chain. The executable UFW startup hook at `/etc/ufw/before.init` now loads a dedicated nftables input chain at priority -10. It drops all other TCP traffic destined for the guest's SSH port, including IPv6. The rule applies only to guest input. The outgoing backup export and the Kubernetes API have separate access paths.

After a UFW reload, fresh authenticated SSH from Studio and Stratos returned `k3s-prod`. New SSH connections from Proxmox over LAN IPv4 and link-local IPv6 timed out; port 6443 was reachable over both paths. The incident-history pod also timed out on SSH and could still connect to the API. Studio's API readiness check passed. The normal restricted backup credential returned VM201 configuration and storage inventory from Proxmox. Both temporary rollback timers were disarmed after validation.

**Maintenance and recovery.** Keep the two UFW allows and the [UFW hook](../config/ufw/before.init) in sync when an approved address changes. Install the hook as root with mode 0750, reload UFW, and inspect both `ufw status` and `nft list table inet homelab_ssh`. The Proxmox guest agent was verified to run as root independently of guest SSH. Use it or the VM console to correct a rule if access is lost. The root-only directory `/var/backups/ab10-ssh-B9dV4Pp4` on VM201 contains the original UFW user rules and hook. Its `revert-hook` restores only the original hook and removes the dedicated table; the two UFW source restrictions remain. The separate API source restriction is still pending.

## December 11 Kubernetes API enforcement on VM201 (AB-10)

Studio and Stratos can reach `192.168.0.30:6443` through eth0 using their reserved IPv4 addresses and existing Kubernetes credentials. Other LAN IPv4 sources and inbound IPv6 are blocked. The Tailscale operator runs with its in-process API proxy disabled on the same pinned chart and image. There are no Kubernetes API ProxyGroups. Application Ingresses retain their own Tailscale endpoints.

**Cluster clients.** Node services and local administrative sessions retain API access. The host output rules cover the local K3s forwarder on port 6444 as well as 6443, including access attempts by host-networked workloads. Ordinary pods must use the Kubernetes Service at `10.43.0.1:443`. The bridge checks their incoming interface before Service address translation; the node checks the original Service destination and the pod subnet after translation. Direct pod connections to the node API are denied. Kubernetes still authenticates and authorizes each request.

The [client list and reconciler](../config/ufw/api-clients.py) permit the CoreDNS, local-path provisioner, metrics-server, Traefik and packaged Traefik installer accounts in kube-system, the operator and proxy accounts in tailscale, and the incident-history account in metrics. The reconciler joins pod UIDs to local CNI assignments and checks the live peer interface index inside each sandbox. Newly created interfaces start blocked. The timer checks for attachment changes every ten seconds and also reconciles periodically. When adding a workload that needs the API, review its service account and RBAC, update the client list, and verify Service access after pod replacement.

**Install and inspect.** The files under [config/ufw](../config/ufw/) are installed on VM201. Put `api-clients.py` in `/usr/local/lib/homelab-firewall/` and the service and timer in `/etc/systemd/system/`. Run `systemctl daemon-reload` before loading the executable UFW hook. Enable `homelab-api-clients.timer` and verify the service result. UFW must also allow the two Macs to the node API on eth0 and `10.42.1.0/24` to the node API on cni0; the early nftables rules narrow the latter to the approved Service path. Inspect `nft list table inet homelab_api` and `nft list table bridge homelab_api` alongside UFW. Review the addresses, cgroups and bridge on any K3s networking or node topology change.

**Verification.** Both Macs returned `ok` from the direct API readiness check. Proxmox timed out over LAN IPv4 and link-local IPv6. Immich could reach neither the API Service nor the node API. Home Assistant was blocked over the Service, the node address and loopback, including 6444. The incident-history watcher made a fresh authenticated pod-list request and received HTTP 200. A disposable pod with its service account gained Service connectivity after 6.6 seconds and its interface disappeared from the allowlist after deletion. All 35 controllers were ready, the Metrics API returned node usage, all six node health checks and Studio's application check passed, all eleven app Ingresses returned valid HTTPS responses, and the two intended LAN service ports remained reachable. The remote operator API listener refused a connection.

**Recovery.** The Proxmox guest agent provided independent root access during rollout. On VM201, `/var/backups/ab10-api-dovEEWCV/revert` restores the preceding SSH-only hook, removes the API filter tables, disables client refresh and reopens the previous broad node API rule. Use it from the console if a targeted correction is insufficient. The temporary rollback timer was disarmed after validation. The Helm proxy setting is separate from this firewall rollback.
