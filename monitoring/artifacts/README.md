# Artifacts monitoring

These dedicated checks preserve the existing monitoring work. They never request
artifact source, names, saved keys or values. No machine token is needed: run the
service probe on the owner's always-on Tailscale device, through the real HTTPS
proxy. Run the node probe as root on K3s.

The service probe checks both origins, TLS expiry, 70/90% storage warnings,
Primary reserve, WAL above 128 MiB, unreferenced blobs above 10% of budget,
read-only/draining state and new durable-save/busy failures. Counter baselines
advance only after a successful monitoring ping. They rearm on the next sample;
the status endpoint's counters reset when the service restarts. Transport failures
are retried for the 90-second warning window to allow a normal cold capture.

The node probe runs every 30 seconds. It checks active Artifacts pause journals
against the 90-second warning budget, the latest measured capture, a verified app
backup no older than 30 hours, and captured synthetic KV/checkpoint coverage. Pause
duration is retained in the verified receipt, so scratch cleanup cannot remove it.
Existing independent nightly, Vault, verification and restore checks remain in use.

Create two dedicated simple Healthchecks.io checks in the existing homelab
project, each with period 60 seconds, grace 120 seconds and the verified email
integration. A management API credential or signed-in browser is required for
provisioning. Never reuse another check's ping ID: independent successful reporters
would mask failures. Keep both ping IDs in 1Password, or protected plaintext outside
Git until the owner can migrate them. Real delivery and missed-ping acceptance
require the owner's check configuration; no new checks or schedules are assumed.

Create a private mode-0700 directory and mode-0600 `service.json`:

```json
{
  "viewer_origin": "https://artifacts.twin-barley.ts.net",
  "renderer_origin": "https://artifacts-render.twin-barley.ts.net",
  "check_id": "REPLACE_WITH_DEDICATED_SERVICE_CHECK_UUID"
}
```

On the node use `/etc/homelab-artifacts-monitoring/node.json`, containing only a
different `check_id`. Install `probe.py` in
`/usr/local/lib/homelab-monitoring/artifacts/` and the node unit/timer in
`/etc/systemd/system/`. Verify both probes with `--dry-run` before enabling them.
Then enable `homelab-artifacts-node.timer`. On Studio copy `probe.py` into a
private directory, replace all `REPLACE_PRIVATE_DIRECTORY` strings in the plist,
install the plist in `~/Library/LaunchAgents/` and bootstrap it for the GUI user.
Keep the existing monitoring scripts and schedules intact.

Both probes print aggregate samples only. Check script/input failures, TLS and
Tailscale identity, current pod/proxy addresses, backup receipts and pause journals
before intervening. A long capture requires investigation; never release its lock
or start a second writer to clear an alert. Test success/failure/recovery and a
missed ping using temporary dedicated checks before relying on notification delivery.
