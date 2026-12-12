# Application NetworkPolicies

K3s enforces ingress and egress isolation in the ten namespaces below. Each
application's Kustomization includes its policies. An application ingress
allows the TCP backend port only from managed Tailscale Ingress pods whose
parent labels match that application. The owning namespace is part of the
selector, so a pod in another namespace cannot match by copying those labels.

| Namespace | Additional ingress | Egress |
| --- | --- | --- |
| Questionable, Bible, Lira | None | None. These workloads serve local content. |
| Audiobookshelf | None | CoreDNS and public HTTP/HTTPS for feeds and metadata |
| Calibre-Web | IPv4 LAN TCP 8083 through NodePort 30083 for OPDS | CoreDNS and public HTTP/HTTPS for metadata |
| Copyparty | IPv4 LAN TCP 445 through NodePort 30445 to Samba | None. The two workloads share files through host storage. |
| Jellyfin | None | CoreDNS and public HTTP/HTTPS for metadata and plugins |
| Immich | PostgreSQL 5432 and Redis 6379 from the Immich app | CoreDNS, those two database connections and public HTTPS for model downloads. The app uses port 3003 over loopback in the same pod. |
| Kept | PostgreSQL 5432 from the Kept app | CoreDNS, PostgreSQL and public HTTPS for web push. The backup worker uses the same DB connection and a local backup mount. |
| Metrics | Prometheus and incident history from Grafana, node exporter from Prometheus | CoreDNS, the documented datasource and scrape endpoints, the kubelet and the in-cluster API for incident history |

The public web allowances exclude the cluster, LAN, loopback, link-local, and
tailnet IPv4 ranges. Change those allowances explicitly when adding an
integration. The API path for incident history also depends on the node's
service-account firewall allowlist. Refer to [LAN exposure](lan-exposure.md)
when changing the node address, the Kubernetes Service IP, or CNI configuration.
Local node traffic and the address translation on NodePort paths follow the
implementation's NetworkPolicy semantics. Keep the LAN firewall rules and
recheck both NodePorts if the service forwarding mode or node count changes.

Home Assistant and Matter use `hostNetwork` for LAN discovery and loopback
communication. Their controls are the node firewall and the Matter loopback
listener. Kubernetes NetworkPolicy coverage does not extend to that traffic.
System and Tailscale namespaces are outside this application rollout.

## Verification and rollback

On December 12, 2026, an unrelated pod first reached Questionable directly with
HTTP 200. After rollout the direct connection and the app's outbound connection
to Prometheus were rejected, while the real tailnet readiness endpoint returned
HTTP 200. Each subsequent namespace retained its deployment readiness and
expected tailnet responses. Calibre-Web returned the expected OPDS auth
challenge over the LAN. Samba accepted a TCP connection from the LAN. Immich
reached PostgreSQL and Redis, and Kept reached PostgreSQL and produced backup
snapshot `93f758ff` when its backup worker was invoked. Grafana reached both
datasources, Prometheus had healthy host and kubelet targets, and incident
history made a fresh authenticated API request successfully. Home Assistant
HTTPS and Matter readiness passed.

Application namespaces have no Kubernetes CronJobs at rollout. The central
backup is a systemd service that runs on the node and uses the API, pod exec,
and local mounts. The Kept backup worker runs inside the app. Check the nightly
receipt and Kept's snapshot list at the next regular backup after a change.

Apply and validate one namespace at a time. On failure, remove only the new
policies in that namespace with `kubectl --context default delete -f
apps/<namespace>/network-policy.yaml`. Metrics keeps its two prior ingress
policies in `access.yaml` and `history.yaml`. Restore or revert the corresponding
Kustomization before running a full deployment. For retests, use the tailnet
endpoint, designated LAN client, and application-specific upstreams in the table.

[Kubernetes NetworkPolicy behavior](https://kubernetes.io/docs/concepts/services-networking/network-policies/)
