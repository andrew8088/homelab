#!/usr/bin/python3
"""Low-overhead Proxmox flight recorder. Standard library only; no stress tests."""
import datetime
import glob
import json
import os
from pathlib import Path
import subprocess
import sys

LOG = Path('/var/log/homelab-health')


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def command(args, timeout=10):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return {'status': result.returncode, 'stdout': result.stdout,
                'stderr': result.stderr}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {'error': str(error)}


def record(event, **fields):
    LOG.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = {'time': datetime.datetime.now(datetime.timezone.utc).isoformat(),
             'boot_id': read('/proc/sys/kernel/random/boot_id'), 'event': event,
             'uptime': read('/proc/uptime'), **fields}
    # Open for each sample so logrotate can rename the file without copytruncate.
    with (LOG / 'health.jsonl').open('a') as output:
        output.write(json.dumps(entry, separators=(',', ':')) + '\n')
        output.flush()
        os.fsync(output.fileno())


def snapshot():
    hardware = {}
    for directory in sorted(glob.glob('/sys/class/hwmon/hwmon*')):
        values = {}
        for pattern in ('temp*_input', 'temp*_max', 'temp*_crit', 'temp*_alarm',
                        'fan*_input', 'in*_input'):
            for path in sorted(glob.glob(directory + '/' + pattern)):
                values[Path(path).name] = read(path)
                label = str(Path(path).with_name(Path(path).name.rsplit('_', 1)[0] + '_label'))
                if read(label):
                    values[Path(label).name] = read(label)
        hardware[Path(directory).name] = {'name': read(directory + '/name'), **values}
    counters = {}
    for pattern in ('/sys/devices/system/edac/mc/mc*/*count',
                    '/sys/devices/system/cpu/cpu*/thermal_throttle/*_throttle_count'):
        for path in sorted(glob.glob(pattern)):
            counters[path] = read(path)
    record('sample', load=read('/proc/loadavg'), meminfo=read('/proc/meminfo'),
           pressure={kind: read('/proc/pressure/' + kind) for kind in ('cpu', 'memory', 'io')},
           hardware=hardware, counters=counters)


def smart():
    # -n standby avoids spinning up a sleeping HDD merely to collect telemetry.
    devices = {path: command(['/usr/sbin/smartctl', '-n', 'standby', '-a', '-j', path])
               for path in sorted(glob.glob('/dev/sd?'))}
    record('smart', devices=devices)


def boot():
    LOG.mkdir(mode=0o700, parents=True, exist_ok=True)
    boot_id = read('/proc/sys/kernel/random/boot_id')
    result = command(['/usr/bin/journalctl', '-b', '-1', '-n', '2000',
                      '--no-pager', '-o', 'short-iso-precise'], timeout=30)
    target = LOG / ('previous-boot-' + boot_id + '.log')
    with target.open('w') as output:
        output.write(result.get('stdout', '') + result.get('stderr', '') + result.get('error', ''))
        output.flush()
        os.fsync(output.fileno())
    # Retain ten previous-boot tails independently of journal rotation.
    for old in sorted(LOG.glob('previous-boot-*.log'), key=lambda p: p.stat().st_mtime)[:-10]:
        old.unlink()
    record('boot_recorder_started', kernel=read('/proc/version'),
           cmdline=read('/proc/cmdline'), previous_boot_log=str(target))


if __name__ == '__main__':
    mode = sys.argv[1] if len(sys.argv) > 1 else 'sample'
    if mode == 'sample':
        snapshot()
    elif mode == 'smart':
        smart()
    elif mode == 'boot':
        boot()
    elif mode == 'shutdown':
        record('recorder_stopped_cleanly')
    else:
        raise SystemExit('Usage: host-health.py [sample|smart|boot|shutdown]')
