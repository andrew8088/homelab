#!/usr/bin/env python3
"""Save/read back restic keys in 1Password, then install them over SSH.

Run from a terminal with working `op vault list` access. Secrets stay in memory
and SSH stdin; they are never command arguments or printed to the terminal.
"""
import argparse
import json
import secrets
import shlex
import subprocess


def op(*args, payload=None):
    result = subprocess.run(
        ["op", *args], input=json.dumps(payload) if payload else None,
        text=True, capture_output=True, timeout=120,
    )
    if result.returncode:
        raise SystemExit("1Password command failed; no secret output was printed.")
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="k")
    parser.add_argument("--vault", default="homelab")
    args = parser.parse_args()
    title = "homelab-restic-recovery"
    items = op("item", "list", "--vault", args.vault, "--format=json")
    matches = [item for item in items if item["title"] == title]
    if len(matches) > 1:
        raise SystemExit("Multiple recovery items have the same title; refusing ambiguity.")
    if matches:
        item_id = matches[0]["id"]
    else:
        template = op("item", "template", "get", "Password", "--format=json")
        for field in template["fields"]:
            if field.get("id") == "password":
                field["value"] = secrets.token_urlsafe(48)
        template["fields"].append({
            "id": "vault_password", "label": "vault_password", "type": "CONCEALED",
            "value": secrets.token_urlsafe(48),
        })
        template["fields"].append({
            "id": "recovery_notes", "label": "Recovery notes", "type": "STRING",
            "value": "password unlocks /mnt/backup/homelab-restic; vault_password unlocks "
                     "/mnt/vault/homelab-restic. Keep access to this item independent of "
                     "the homelab. Node key files are root-only under /etc/homelab-backup.",
        })
        created = op("item", "create", "--vault", args.vault, "--title", title,
                     "--tags", "homelab-backup", "--format=json", payload=template)
        item_id = created["id"]
    item = op("item", "get", item_id, "--vault", args.vault, "--format=json")
    fields = {field["id"]: field.get("value", "") for field in item["fields"]}
    if not all(len(fields.get(key, "")) >= 40 for key in ["password", "vault_password"]):
        raise SystemExit("Recovery item is missing sufficiently long repository passwords.")
    payload = {
        "backup.password": fields["password"], "vault.password": fields["vault_password"],
        "item_id": item_id, "vault": args.vault, "title": title,
    }
    remote = r'''
import json,os,pathlib,sys
d=json.load(sys.stdin);root=pathlib.Path('/etc/homelab-backup')
root.mkdir(mode=0o700,exist_ok=True);os.chmod(root,0o700)
for name in ['backup.password','vault.password']:
 p=root/name;value=(d[name]+chr(10)).encode()
 if p.exists():
  if p.read_bytes()!=value:raise SystemExit('Existing key differs; refusing rotation.')
 else:
  fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
  with os.fdopen(fd,'wb') as f:f.write(value);f.flush();os.fsync(f.fileno())
 os.chmod(p,0o600)
metadata={key:d[key] for key in ['item_id','vault','title']}
path=root/'recovery.json'
fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
with os.fdopen(fd,'w') as f:json.dump(metadata,f)
print('Installed matching root-only key files; passwords were not printed.')
'''
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.host,
         "sudo -n python3 -c " + shlex.quote(remote)],
        input=json.dumps(payload), text=True, capture_output=True, timeout=45,
    )
    if result.returncode:
        raise SystemExit("Node key installation failed. Recovery item is safely saved in 1Password.")
    print(result.stdout.strip())
    print(f"Saved and read back 1Password item: {args.vault}/{title} ({item_id}).")


if __name__ == "__main__":
    main()
