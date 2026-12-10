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
