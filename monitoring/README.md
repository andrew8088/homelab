# Homelab health checks

The K3s node runs heartbeat, workloads, root, primary, backup, and vault.
Run application on a separate always-on tailnet device. The sample target is
Questionable's catalogue readiness endpoint. It checks direct HTTPS status,
response content and at least 14 days of certificate validity.

Create a dedicated simple Healthchecks.io check per name in the existing
homelab project. Use a one-minute period and two-minute grace and attach
the verified email integration. Store ping UUIDs in 1Password. Install
/etc/homelab-healthchecks.json mode 0600 on each reporter with a JSON
object named `checks` mapping its local check names to UUID strings.
On the probe also include the url and expected fields from probe.example.json.
Keep backup check IDs and management credentials off the probe.

On Linux install check.py at /usr/local/lib/homelab-monitoring/check.py
and both unit templates in /etc/systemd/system. After installing the private
configuration run:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now homelab-health@{heartbeat,workloads,root,primary,backup,vault}.timer
```

On a separate Linux probe enable only homelab-health@application.timer.
Other schedulers can call python3 check.py application --config PATH every
minute. Verify the script independently with --dry-run.

## Responding to alerts

- Heartbeat late: check node power, network, DNS and the timer from another device.
- Application down: check probe connectivity, TLS expiry, Tailscale ingress
  and the application's readiness. A missed ping can also mean the probe is offline.
- Workloads down: inspect the reported pod in the service journal. Check events
  for scheduling failures and previous container logs for crash loops.
- Volume down: inspect the mount and filesystem UUID first. For capacity check
  the journal for free bytes and percentage over time. Warning starts at 80%
  and critical at 90%. Both report down to the same volume check. A severity
  change while down is recorded in the journal. A detached Vault is expected;
  its weekly backup check monitors sync freshness.

Use journalctl -u 'homelab-health@primary.service' to inspect historical
samples within journal retention. Existing backup checks own schedule and
artifact verification for app, bulk, Vault, verification and restore jobs.

For delivery acceptance use a dedicated test check with the same integration.
Send success then failure then success, wait past the grace period without a
ping, then send success again. Confirm receipt of both outage/recovery pairs.

## Studio probe

The macOS probe runs as the local.homelab.questionable-probe LaunchAgent
in Andrew's GUI login session on studio.local. Its interval is 60 seconds.
The installed check.py and mode-0600 probe.json are in
`~/Library/Application Support/HomelabMonitoring/`. The installed plist
is in `~/Library/LaunchAgents/`. After logout, sleep, or shutdown, missing
probe pings will trigger the application alert even if the application is up.

Check the launch agent with
`launchctl print gui/$(id -u)/local.homelab.questionable-probe`.
For a diagnostic run, execute the installed check.py with
`application --dry-run --config` followed by the installed probe.json path.
Inspect probe-errors.log in the same directory if the check fails.

## AB-4 coverage review · December 10, 2026

Studio's application check opens TCP port 6443 on the node from the LAN, then validates Questionable's HTTPS response and certificate over Tailscale. For an application alert, check Studio's error log and test each path independently. The hosted heartbeat detects a silent node even while Studio is offline.

The workload check also checks the host's backup pause-recovery timer every minute. It alerts if the timer is inactive, its service failed, or its last completed run is more than five minutes old. Inspect the timer, service journal and backup pause journal before intervening in an active backup.

The live inventory contained zero Kubernetes CronJobs and no user crontabs. Habits backup, Lira-to-Habits sync and Current backup were retired. Central verified snapshots cover Bible. The scheduled homelab data operations are nightly app and bulk backup, monthly scrub and restore, plus the minute-level pause-recovery service. Weekly Vault freshness tracks manual sync even when Vault is disconnected. The December 10 nightly and latest Vault app markers matched passing recovery receipts. The four independent disk journals contained fresh free-byte samples. Primary was critical at 92.66%. Both a missed-ping outage and an explicit failure previously delivered down and recovery emails.
