#!/usr/bin/env bash
# Read-only checks using the actual Home Assistant client, not just a TCP probe.
set -euo pipefail
kubectl -n matterjs-server rollout status deployment/matterjs-server --timeout=120s
kubectl -n homeassistant exec -i deployment/homeassistant -- python - <<'PY'
import asyncio
import hashlib
from dataclasses import asdict
import aiohttp
from matter_server.client import MatterClient

async def main():
    async with aiohttp.ClientSession() as session:
        client = MatterClient('ws://127.0.0.1:5580/ws', session)
        await asyncio.wait_for(client.connect(), 15)
        info = asdict(client.server_info)
        identity = ':'.join(str(info[k]) for k in ('fabric_id', 'compressed_fabric_id'))
        print('Fabric fingerprint:', hashlib.sha256(identity.encode()).hexdigest()[:16])
        print('SDK:', info['sdk_version'], 'schema:', info['schema_version'])
        ready = asyncio.Event()
        listener = asyncio.create_task(client.start_listening(ready))
        try:
            done, _ = await asyncio.wait(
                [listener, asyncio.create_task(ready.wait())],
                timeout=15, return_when=asyncio.FIRST_COMPLETED)
            if listener in done:
                await listener
            assert ready.is_set(), 'Matter client initial state failed'
            print('HA client subscribed; paired nodes:', len(client.get_nodes()))
        finally:
            await client.disconnect()
            await listener

asyncio.run(main())
PY
