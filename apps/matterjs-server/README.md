# Matter with Home Assistant

## Architecture

```text
iPhone Companion app -- commissioning over Bluetooth --> BILRESA
Home Assistant -- ws://127.0.0.1:5580/ws --> Matter.js controller
Matter.js -- eth0 IPv6 / mDNS --> Apple TV border router -- Thread --> BILRESA
```

The Apple TV remains the Thread Border Router for `MyHome434832125`.
Home Assistant's preferred Thread network and imported credentials are preserved.
Matter fabric credentials are separate from Thread credentials. This controller
does not create a Thread network, run OTBR, or need a local Bluetooth/Thread radio.
The iPhone performs Bluetooth commissioning.

Deployment follows the repository's Kustomize, dedicated namespace, hostPath,
resource limit, and health probe conventions. One replica with `Recreate` prevents
two controllers opening the same fabric store. The image is the upstream OHF
`ghcr.io/matter-js/matterjs-server:1.6.0`, pinned by its multi-architecture digest:
`sha256:9eb98c839d0b4b07f9230b96ad52de570f7f2a7c286c5992b4c04b6b26c08a3f`.

Both HA and Matter use the host network. Matter is pinned to `k3s-prod`, where HA
currently runs. The API/dashboard binds only `127.0.0.1:5580`; there is deliberately
no Service or Ingress for this unauthenticated management API. This is an internal
dependency, not a new externally exposed app. LAN discovery/operational traffic
uses `eth0` independently of the API listen address. No privileged container,
host D-Bus, USB device, or radio access is granted. A restricted root init container
sets the data directory owner/mode; the server runs as UID/GID 1000.

If this becomes a multi-node cluster, explicitly colocate HA on `k3s-prod` (its
current manifest is not node-pinned) before deploying additional nodes. Moving
either app also requires moving its hostPath data. Loopback addresses cannot
connect apps running on different nodes.

## Deploy and verify

From the repository:

```bash
kubectl apply -k apps/matterjs-server
kubectl -n matterjs-server rollout status deploy/matterjs-server --timeout=180s
bash scripts/verify-matter.sh
```

The verification uses HA's installed Matter client to validate the server schema
and subscribe to initial state. It prints a non-secret fabric fingerprint and
node count. It does not create a persistent HA integration or commission a device.
For a persistence check, record the fingerprint, replace the Matter pod, and rerun:

```bash
kubectl -n matterjs-server rollout restart deploy/matterjs-server
bash scripts/verify-matter.sh
```

The fingerprint and paired nodes must remain unchanged. Do not run this while
commissioning or updating firmware.

## Host networking

The node is an Ubuntu 24.04 VM with an interface on the Apple TV's LAN. K3s pod
networking is IPv4-only; host networking gives Matter the node's real IPv6 and
multicast access without changing cluster address families.

On 2026-11-17, systemd-networkd was already learning these RA routes on `eth0`:

- LAN: `fd33:440d:e847:4285::/64`
- Thread OMR: `fdb1:3485:22f5::/64` via Apple TV `fe80::1842:4cb4:61cd:545`

IPv6 was enabled and IPv6 forwarding disabled. Kernel `accept_ra=0` and
`accept_ra_rt_info_max_plen=0` are expected here because networkd handles RA in
userspace; the installed RA route is the relevant evidence. Do not blindly
override these sysctls or turn off K3s's IPv4 forwarding.

UFW is active. Its existing IPv6 rules already allow mDNS multicast, neighbor
discovery, and router advertisements. The host setup below adds inbound UDP
scoped to the current Thread OMR prefix and LAN interface, and persists a 3600s
UDP stream conntrack timeout for sleepy-device reports. Matter uses advertised
and ephemeral UDP ports, so a UDP/5540-only rule is insufficient. The loopback
management API remains closed to the LAN.

```bash
# Recheck the OMR route before using this example; prefixes can change.
ssh k3s-prod 'ip -6 route show'
ssh k3s-prod 'sudo bash -s -- eth0 fdb1:3485:22f5::/64' < scripts/setup-matter-network.sh
```

This setup was applied. It created `/etc/sysctl.d/90-matter-udp.conf` and the UFW
rule labelled `Matter Thread reports`. It changes no RA, netplan, Thread, or
forwarding configuration. If the OMR prefix changes, add the new prefix after
checking the route and remove the stale UFW rule. Rules on a hypervisor/router
are separate; their configuration was not inspected or changed.

## Connect Home Assistant

Matter uses a UI config flow; adding `matter:` to `configuration.yaml` does not
configure the WebSocket connection. No live `.storage` files were edited.

1. Open Home Assistant, **Settings → Devices & services → Add integration → Matter**.
2. For a self-managed server, enter **`ws://127.0.0.1:5580/ws`**. If asked whether
   to use the Supervisor app, choose the existing/custom server path.
3. Confirm the integration loads. There is no Supervisor app to install on this
   Home Assistant Container deployment.

This final UI step was not performed: computer-control permission was unavailable
and no authenticated HA API session was supplied. Native client connectivity
and schema compatibility were verified from the running HA container instead.
Home Assistant itself was neither upgraded nor restarted.

## Pair BILRESA using the iPhone

1. Keep iPhone, Apple TV, and node on the same LAN; enable Bluetooth and local
   network permission for the Companion app. Use the home Wi-Fi for commissioning.
   Keep the existing `MyHome434832125` network preferred. No credentials need to
   be pasted into manifests or sent to the Matter server for phone commissioning.
2. For a new switch, insert batteries. For the **dual-button** model, a single
   press of the system button inside the battery compartment opens its 15-minute
   Matter pairing window. Follow the manual for other BILRESA variants.
3. In the iPhone Companion app, go to **Settings → Devices & services → Add device
   → Add Matter device**, choose a new device, and scan its Matter QR code. Keep
   the switch near the phone and within Thread coverage until setup finishes.
4. If already commissioned into Apple Home, use that ecosystem's Matter sharing
   function to open a commissioning window and generate a new sharing code;
   choose the already-in-use device path in HA. Do not rely on the original QR
   code to share an already commissioned device.
5. Confirm the device and its button/event entities appear in HA. Press each
   button and inspect **Developer tools → States** to identify actual entity IDs
   and `event_type` values. Verify single, double, and hold actions separately.

For the dual-button model, four quick system-button presses are direct IKEA
product pairing, not the Matter commissioning sequence. Factory reset is a
10-second system-button hold until the red LED stops blinking; only use it when
intentionally removing existing pairing. See the [IKEA manual](https://www.ikea.com/gb/en/manuals/bilresa-remote-control-kit-dual-button-multicolour__AA-2664471-2-100.pdf).

## Automations and scenes

Select the actual button event entity in the automation editor. If no suitable
device trigger is offered, use a **state change of the event entity's timestamp**
and a condition on its `event_type`. Triggering only on a change of the
`event_type` attribute misses repeated identical presses.

Example only: replace both entity IDs and confirm the actual event type before
adding this through HA's automation editor. Nothing was appended to existing
automations or scenes because no switch has been paired yet.

```yaml
alias: BILRESA single press scene
triggers:
  - trigger: state
    entity_id: event.replace_with_actual_button
    not_from: [unknown, unavailable]
    not_to: [unknown, unavailable]
conditions:
  - condition: template
    value_template: >-
      {{ trigger.from_state is not none and trigger.to_state is not none and
         trigger.to_state.state != trigger.from_state.state and
         trigger.to_state.attributes.get('event_type') == 'multi_press_1' }}
actions:
  - action: scene.turn_on
    target:
      entity_id: scene.replace_with_existing_scene
mode: queued
```

HA 2026.11.1's installed Matter event code maps multi-press completion to
`multi_press_1`, `multi_press_2`, etc., and supports long-press/release when the
device advertises them. Inspect the paired device rather than assuming every
button exposes every event. Validate repeated presses, automation traces, and
scene activation, including after the switch has slept for several minutes.

## Persistence, backup, and rollback

The complete `/data` tree is stored at
`/mnt/primary/k3s-storage/matterjs-server-data`, mode 0700, owned by UID/GID 1000.
It contains fabric keys, node information, and certificate/vendor stores. Treat
backups as secrets. Losing it normally requires recommissioning devices.
HA's own config remains at `/mnt/primary/k3s-storage/homeassistant-config`.

The repository's `scripts/backup.sh` includes the parent storage tree, but a
scheduled homelab backup was not verified on the node. For a consistent manual
backup, scale only Matter to zero, wait for its pod to terminate, archive the
whole data directory to secure backup storage preserving numeric ownership, and
scale back to one. Back up HA config separately with its own supported backup
mechanism. A pod replacement is not a backup test.

Before changing the pinned image, take a stopped-server backup. Rolling back a
deployment does not undo data migrations; restore the matching backup with the
server stopped if an older release cannot read the store. To disable this
installation, scale Matter to zero and remove its HA integration. Preserve data
unless intentionally abandoning the fabric. To reverse host setup:

```bash
sudo ufw delete allow in on eth0 proto udp from fdb1:3485:22f5::/64 to any
sudo rm /etc/sysctl.d/90-matter-udp.conf
sudo sysctl -w net.netfilter.nf_conntrack_udp_timeout_stream=120
```

120 was the pre-install value on this node. Do not restore it if another service
has since established a different requirement.

## Troubleshooting and observed validation

- **Integration cannot connect:** run `bash scripts/verify-matter.sh`; check
  `kubectl -n matterjs-server logs deploy/matterjs-server -c matterjs-server`.
  Both deployments must run on the same node. Use `ws`, port 5580, path `/ws`.
- **Crash/permission errors:** check init logs, directory ownership, disk space,
  and whether another controller has opened the data. Never run two replicas.
- **Discovery/commissioning fails:** check `ip -6 addr show dev eth0`,
  `ip -6 route`, `sudo tcpdump -ni eth0 udp port 5353`, and IPv6 ping to the
  Apple TV. Check guest Wi-Fi isolation, multicast filtering, and VM bridge
  firewall. Avoid adding reflectors or a second Thread network as a workaround.
- **Pairs but buttons stop after sleeping:** check the Thread-prefix UFW rule,
  `net.netfilter.nf_conntrack_udp_timeout_stream`, and filtering on the hypervisor.
  Wake the switch and inspect HA event states and automation traces.
- **Thread route disappears after reboot:** investigate systemd-networkd RA/RIO
  handling on eth0; do not treat kernel RA sysctls as authoritative when a
  userspace network manager owns discovery.

Validated on 2026-11-17: Kustomize rendering and server-side dry run; successful
deployment and readiness; localhost-only API; installed HA 2026.11.1 client
connection and initial-state subscription (schema 15); identical fabric
fingerprint across pod replacement; persistent files and mode/owner; successful
IPv6 ping to Apple TV link-local and ULA addresses; LAN IPv4/IPv6 multicast
capture; IPv6-only mDNS discovery of the Matter controller and `_meshcop._udp`
Entertainment Room / `MyHome434832125` with matching IPv6 next hop; scoped UFW
rule and persisted timeout.

Not yet validated: persistent HA integration setup, actual BILRESA commissioning,
Thread-device unicast reachability, button events/automations, long-sleep
reliability, host reboot recovery, or backup restore. Zero nodes are paired.
The checks establish controller readiness, not completed device pairing.

Sources: [upstream release](https://github.com/matter-js/matterjs-server/releases/tag/v1.6.0),
[container setup](https://github.com/matter-js/matterjs-server/blob/v1.6.0/docs/docker.md),
[OS/network requirements](https://github.com/matter-js/matterjs-server/blob/v1.6.0/docs/os_requirements.md),
[Home Assistant Matter](https://www.home-assistant.io/integrations/matter/).
Self-managed Kubernetes/container installations are outside HA's officially
supported HA OS setup.
