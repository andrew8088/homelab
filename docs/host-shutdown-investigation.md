# Proxmox sudden power-offs

Investigated 2026-11-20 over `ssh pm` (192.168.0.100). The user reports
the host physically powers off and requires manually switching it back on.
It is connected directly to the wall; the router/modem in the same outlet
continues running. There is no UPS.

## Findings

- Retained journals span 50 boots, September 2025 through November 2026.
  Recent boot tails end in ordinary activity without an orderly shutdown.
  `last -x` labels recent previous boots as `crash`; that alone does not
  distinguish electrical power loss from a forced reset or a kernel crash.
- Most recent previous boot: November 6 16:58 to November 20 12:17:01 EST
  (last retained entry). Current boot starts November 20 13:07:08 EST.
  The last entry is hourly cron, so 12:17 is not a precise failure timestamp.
- Other examples: October 27's boot ended logging November 2 09:17 EST,
  before the November 6 boot; October 25's boot ended logging October 27
  10:53 EDT before the 15:41 boot. These are log boundaries, not proven
  outage durations.
- Search of retained kernel logs found no kernel panic, Oops, lockup,
  machine-check/hardware error, OOM kill, critical-temperature event,
  EDAC error, or disk I/O error matching the investigated signatures.
  Absence of a persisted error does not exclude those faults.
- Current CPU temperature was 42–43°C, with a reported 100°C critical
  threshold. Current package throttle counters and ECC error counters were
  zero. These are current-boot observations, not historical guarantees.
- All three drives pass their SMART health assessment. No logged SMART
  errors, reallocated sectors, pending sectors, or interface CRC errors.
  No SMART self-tests have been logged; health assessment is not a surface test.
- Both Samsung 870 QVO SSDs report `POR_Recovery_Count=73`. Samsung
  describes attribute 235 as a count of sudden power-offs in its SMART
  application note. This supports repeated unclean power removal but does
  not prove the PSU caused it, or associate all 73 events with these boots.
  Baseline: sda power cycles 102, sdb 101; Seagate sdc power cycles 62,
  power-off retract count 6.
- Root filesystem had 83 GiB available; swap was unused and available
  memory was about 6 GiB. No imported ZFS pools.
- Board: Gigabyte C246-WU4-CF, BIOS F7 (2022-01-18); CPU i3-8100.
  Software watchdog runs through Proxmox watchdog-mux. No HA resources
  were configured. No IPMI device was exposed.
- Journald was already persistent, with the default five-minute sync
  interval. No pstore artifacts or crash dump directory were available;
  pstore reported no registered backend. No kernel crash dump capture was
  configured or added in this investigation.

## Working hypotheses

1. PSU, power cable, or server-side power connection fault. Physically
   powering off and staying off, while the router remains up, fits this best.
   A known-good cable/PSU substitution during planned downtime can test it.
2. Motherboard/VRM protection or intermittent board fault. Still plausible
   if cable and PSU substitutions do not stop the failures.
3. Thermal cutoff. Less supported by current readings and retained logs;
   the recorder can establish whether CPU/chipset temperatures rise before
   the next event. PSU/VRM hot spots may have no exposed temperature sensor.
4. Brief mains disturbance. The router remaining on makes a sustained
   shared-outlet outage less likely, but does not exclude a short dip that
   affects different power supplies differently.
5. Kernel or software fault. No retained fault signature, and a hang or
   watchdog reboot is a poorer match for a host that stays physically off.
   It remains possible; no disruptive reproduction or stress test was run.

## Installed recording

Deploy or update from this repository:

```bash
bash scripts/setup-host-health.sh pm
```

The installer copies `scripts/host-health.py` to
`/usr/local/lib/homelab-health/host-health.py` and installs:

- `homelab-health.timer`: every 30 seconds records UTC time, boot ID,
  uptime, memory, load, CPU/memory/I/O pressure, exposed temperatures,
  thermal throttling counters, and ECC counters. Fan/voltage readings are
  included if exposed, but this host currently exposes neither.
- `homelab-smart.timer`: every 30 minutes records SMART status and counters.
  Sleeping disks are skipped to avoid spinning them up for telemetry.
- `homelab-boot-evidence.service`: saves the final 2,000 journal entries
  from the previous boot and writes a recorder start marker. On an orderly
  service stop/shutdown it writes `recorder_stopped_cleanly`. A manual stop
  also creates this marker; it is evidence of a service stop, not proof the
  whole machine completed shutdown.
- `/etc/systemd/journald.conf.d/60-homelab-health.conf`: explicit persistent
  storage and a 15-second sync interval. Existing journals are retained.
- `/etc/logrotate.d/homelab-health`: daily rotation, 30 archives, compression,
  20 MiB maxsize evaluated when logrotate runs (normally daily).

Data is under `/var/log/homelab-health/`, accessible only to root.
Each JSONL write is flushed and fsynced. Previous-boot tails retain the
latest ten files. These records improve the time boundary and context;
they cannot log after power has disappeared, guarantee writes survive a
hardware fault, or identify electrical transients. They provide no alerts
or independent off-host availability monitoring.

Verified live: systemd unit validation and logrotate configuration checks
passed; both timers and the boot evidence service were active; valid sample
and SMART records were written with mode 0600; the previous boot tail was
preserved; repeated timer-driven samples were observed. No reboot, deliberate
crash, shutdown, stress test, or watchdog reconfiguration was performed.

## After the next failure

Before powering back on, note the time and whether fans/lights are off,
whether the router is still up, and whether the case feels unusually hot.
Once the host is back, collect records to your Mac (archive contains host
details; keep it private):

```bash
ssh pm 'tar -C /var/log -czf - homelab-health' > /tmp/proxmox-health.tar.gz
ssh pm 'journalctl -b -1 -n 2000 --no-pager -o short-iso-precise'
ssh pm 'systemctl list-timers "homelab-*" --no-pager'
```

Compare the last samples with the next boot's SMART power-cycle/recovery
counts. A counter increase confirms a new disk power-cycle/recovery event,
but may also reflect the manual recovery action. High pre-failure readings
support a thermal mechanism; normal CPU temperatures do not exclude PSU or
VRM overheating. An independent always-on device or UPS event log would
provide evidence the failing host cannot record itself.

For a controlled hardware investigation, change one component at a time:
start with a known-good AC cable/connection during downtime, then a known-good
compatible PSU. Modular PSU cables must belong to that specific PSU model;
do not reuse the old PSU's modular cables. Offline memory testing and board
inspection are later steps if power-path substitutions do not resolve it.

## Disable recording

On the host, disable timers and the marker service:

```bash
systemctl disable --now homelab-health.timer homelab-smart.timer homelab-boot-evidence.service
```

To restore journald's prior sync policy, remove only
`/etc/systemd/journald.conf.d/60-homelab-health.conf` and restart
`systemd-journald`. Keep the logs until the investigation is complete.

## References

- [Samsung SMART application note, attribute 235](https://semiconductor.samsung.com/resources/others/SSD_Application_Note_SMART_final.pdf)
- [systemd journald storage and sync configuration](https://www.freedesktop.org/software/systemd/man/latest/journald.conf.html)

## December 10 interruption

The final fsynced sample from the previous boot was at 06:06:40 Toronto time.
CPU package temperature was 42°C, all reported critical-temperature alarms
were zero, and the 10-second memory and I/O stall averages were zero. The
memory controller reported zero corrected and uncorrected errors. The kernel
journal contained no warning near the cutoff. There was no clean recorder
stop, shutdown sequence, or retained pstore crash record. Proxmox booted again
at 07:15. This abrupt loss is consistent with a power-path fault. The
available telemetry cannot isolate the PSU, motherboard, or upstream power.
