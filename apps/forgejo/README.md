# Forgejo

Open [the dashboard](https://git.twin-barley.ts.net/) on a personal device
signed into Andrew's Tailscale account. Use HTTPS clone URLs. Tagged devices
lack the user identity header and cannot use this endpoint.

The git Tailscale Ingress supplies the login. Only its proxy pod can reach
nginx on port 8080 under the namespace network policies. nginx checks the
login, overwrites the Forgejo username header and strips Authorization.
Forgejo listens on loopback. Keep the policies in place and do not publish
either listener directly. Node and cluster admins are trusted. Every process
on an allowed device can act as the Forgejo administrator. SSH, Actions and
outbound network access are disabled.

## Deploy and restore

For a fresh installation only, create /mnt/primary/k3s-storage/forgejo-data
on the mounted Primary filesystem with owner 1000:1000 and mode 0700.
For recovery, restore this whole directory from the same encrypted recovery
set before starting the pod. Preserve ownership and permissions. It contains
repositories, SQLite, LFS, attachments, server keys and the provisioning
marker. The startup script refreshes app.ini from the ConfigMap on each boot.
The first boot creates the local administrator with a discarded random password.

From the repository root run

```sh
kubectl --context default apply -f apps/forgejo/namespace.yaml
kubectl --context default apply -f apps/forgejo/network-policy.yaml
kubectl --context default apply -k apps/forgejo
kubectl --context default -n forgejo rollout status deployment/forgejo
```

Nightly app capture discovers this Deployment's hostPath, pauses both
containers together and copies files/forgejo-data. Check capture.json for
that path and files/forgejo-data/forgejo.db in the SQLite inventory. Verify
a restored repository with git fsck and compare its branch tip to a known
commit. The separate commissioning snapshot tagged forgejo-initial on Backup
contains only the initial Forgejo directory and test repository. It falls
outside scheduled retention. Use the regular recovery sets for ongoing restores.
