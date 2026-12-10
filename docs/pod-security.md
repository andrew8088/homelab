# Application Pod Security

The 11 application namespaces use Pod Security Admission's Restricted audit and warn modes pinned to v1.36. Review the version alongside each K3s minor upgrade. The reviewed scope is the 15 application Deployments. The Tailscale operator, its proxy StatefulSets and Kubernetes system workloads have separate infrastructure requirements.

## Reviewing admission findings

For each live Deployment, submit its current Pod template to the API as a Pod with `kubectl --context default create --dry-run=server`. Preserve the namespace, containers, init containers, security contexts, host networking and volumes. Admission warnings identify the controls that would prevent a replacement Pod from starting under enforcement. Pod Security labels do not evict existing Pods. No audit policy, log path or webhook sink was found in the checked K3s service configuration. The review evidence below comes from admission responses.

## Exceptions and follow-up

| Workloads | Reason and remaining work |
| --- | --- |
| Stateful apps using hostPath | Their data lives on specific verified host filesystems. Replacing these mounts requires a storage migration and restore test. The [storage inventory](stateful-rollouts.md) lists each workload and directory. |
| Home Assistant and Matter.js Server | Host networking supports LAN discovery and the host-loopback Matter API. Home Assistant also exposes port 8123 on the host. Verify multicast and the real HA Matter subscription before changing network isolation. |
| Hardware access | The reviewed application templates have no explicit host device mounts or device-plugin resource requests. Samba previously received device access through privileged mode. Its new context removes that mode. |
| Samba | The image starts as root to provision its local SMB user, manage file ownership and switch identity for client operations. It drops all capabilities and adds back CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID, KILL and NET_BIND_SERVICE. The allowlist was tested as a set. Its individual entries have not each been proven necessary. |
| Bible and Matter.js permission init containers | They prepare ownership of persistent directories before the non-root server starts. Their capabilities are explicitly limited. Pre-provisioning owner and mode during storage recovery would allow further reduction. |
| Other root-starting images | Audiobookshelf, Calibre-Web, Copyparty, Home Assistant, Immich server/ML, Immich PostgreSQL and Lira still lack an enforced non-root identity or an explicit drop of all capabilities. Validate each image's entrypoint and existing volume ownership before assigning a UID. Lira also reads a mode-0400 Secret file. Treat these as remaining findings. |

To roll back a workload security-context change, use its compatible prior Pod template and preserve the storage and service-account settings documented for AB-11 and AB-8. Keep changes to database-backed workloads single-writer during replacement. Recheck actual client operations after rollback.

## December 10, 2026 verification

Before the workload changes, 14 of 15 Pod templates warned. Afterward, Questionable and Immich Valkey passed Restricted admission cleanly. All 13 remaining warnings included a hostPath volume. Ten templates also warned about capabilities and non-root settings, and two used host networking. Every running application container and init container had privilege escalation disabled and inherited or specified RuntimeDefault seccomp. No application container ran privileged. Keep enforcement deferred while these exceptions remain.

The first disposable Samba test used the live security context. A second isolated test asserted the proposed context before creating the scratch Pod and passed authenticated directory creation, write, rename, byte-for-byte readback and deletion. The same operations passed on production LAN port 30445. The production Samba process reported capability mask 0x4eb, NoNewPrivs 1 and seccomp mode 2.

Other checks included a private Copyparty listing, a signed-in Immich album create/read/delete, SQL and Valkey responses, signed-in Jellyfin video playback and per-application HTTPS checks. Home Assistant subscribed to the Matter server and saw both paired nodes after each relevant rollout. The final API and all 31 controllers were ready, and the backup lock was free.
