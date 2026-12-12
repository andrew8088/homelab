# Family Jellyfin on Oracle Cloud Always Free

Proposed December 10, 2026. The pilot assumes family members can watch in a browser and that selected copies of home videos can be stored in Canada.

Family opens `streaming.burgess.io` → Caddy checks the viewer's Authelia session → Jellyfin serves a video from the Oracle VM's local disk. The home library stays on K3s. A workstation pushes selected files to Oracle. The VM has no private network path or credentials back to the homelab. Someone who gains control of the VM could still access the uploaded copies and the accounts on it.

## 1. Establish the zero-cost budget

For a new tenancy, choose Toronto (`ca-toronto-1`) if offered at signup. For an existing tenancy, check its home region and remaining free allowance first. The home region is permanent and Always Free compute is allocated there. A standard Free Tier signup requires a verification card. Keep the pilot on the free account and select Always Free resources from day one so it can survive the end of trial credits. [Oracle Free Tier](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier.htm) · [Home region rules](https://docs.oracle.com/en-us/iaas/Content/Identity/regions/managingregions.htm)

| Resource | Pilot allocation | Published free allowance |
| --- | --- | --- |
| Compute | One Ubuntu LTS ARM64 `VM.Standard.A1.Flex`, 2 OCPUs and 6 GB RAM | 1,500 OCPU-hours and 9,000 GB-hours monthly across A1 instances |
| Disk | 50 GB boot plus 100 GB for media | 200 GB combined boot and block volumes in the home region |
| Internet delivery | One public IPv4 address, Caddy serving directly | 10 TB outbound data per month |

Confirm the shape, image, volume performance, IP choice and tenancy totals in the console before creation. Check Cost Analysis after the first usage arrives and again when trial credits expire. If Toronto is out of A1 capacity, stage the media locally and retry later. A paid shape or account upgrade is a separate decision. [Always Free limits and capacity](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) · [Trial expiry](https://www.oracle.com/cloud/free/faq/)

## 2. Build the private administration path first

- Use a dedicated compartment, virtual cloud network and subnet. Keep the VM off the tailnet. Protect the Oracle administrator account with MFA and store recovery material in 1Password.
- Use free OCI Bastion for short-lived, SSH-key-authenticated sessions from the administrator's current public IP. Allow SSH to the VM's private address only from the bastion endpoint. Verify a working admin session before opening the website. [OCI Bastion](https://docs.oracle.com/en-us/iaas/Content/Bastion/Concepts/bastionoverview.htm)
- At launch, allow public TCP 443 to Caddy and TCP 80 for certificate issuance and HTTPS redirects. Inspect both the subnet security lists and the instance's network security groups, especially any default SSH rule. Oracle allows traffic permitted by either. Apply matching host rules. Bind Jellyfin and Authelia to loopback or a private container network. [OCI security rules](https://docs.oracle.com/en-us/iaas/Content/Network/Concepts/securityrules.htm) · [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)

## 3. Configure the family site

- Use a fresh Jellyfin configuration, user database and app-specific secrets. Run the official ARM64 image as a non-root user with a reviewed version and digest. Mount the curated video directory read-only. Finish Jellyfin's setup wizard through private admin access before making the public route available. [Jellyfin container installation](https://jellyfin.org/docs/general/installation/container/)
- At Hover, point `streaming.burgess.io` and `auth.streaming.burgess.io` to the VM. Publish IPv4 A records for the pilot. This uses the existing domain and sends playback directly to Oracle. Set up Caddy to serve only the intended hosts.
- Put Authelia in front of the complete Jellyfin site, including the API, video URLs and WebSocket connections. Create named family accounts, require a password plus a WebAuthn security key or device authenticator, and scope the session cookie to `streaming.burgess.io`. Configure a verified email sender for enrollment and recovery. OCI Email Delivery is an option within the free allowance. Enroll the first test viewer on the final HTTPS hostname. [Authelia with Caddy](https://www.authelia.com/integration/proxies/caddy/) · [WebAuthn settings](https://www.authelia.com/configuration/second-factor/webauthn/) · [OCI email setup](https://docs.oracle.com/en-us/iaas/Content/Email/Reference/gettingstarted.htm)
- Give each viewer a separate playback-only Jellyfin account, with explicit access to the family library. Disable deletion, downloads and remote admin login. Trust only the actual proxy for forwarded client addresses and omit tokens, cookies and URL query strings from request logs. Viewers sign in at the gateway and in Jellyfin. Official TV apps generally cannot complete the gateway login. Native TV support would require a separate access decision. [Jellyfin user permissions](https://jellyfin.org/docs/general/server/users/adding-managing-users/) · [Proxy settings](https://jellyfin.org/docs/general/post-install/networking/reverse-proxy/) · [Official client limitation](https://github.com/jellyfin/jellyfin-androidtv/issues/5875#issuecomment-6064034397)

## 4. Publish and test three videos

1. Pick a short clip, a long recording and a representative 4K or HEVC original. Make 1080p H.264/AAC MP4 viewing copies at home. At 4 Mb/s total, one hour uses about 1.8 GB. Measure actual exports before deciding how much of the collection fits.
2. Push the selected copies by SFTP through Bastion with a dedicated uploader account. Stage incomplete uploads outside Jellyfin's library, verify their checksums, then move the completed files into the library on the same volume. Keep the originals, export list and upload private key at home.
3. From cellular with Tailscale off, test an invited viewer and a signed-out browser. Verify that a copied media URL requires authentication, a remote admin login is rejected, and public connections to SSH and Jellyfin's port 8096 are blocked. Stop Authelia briefly during the pilot and confirm new requests fail closed.
4. Play and seek on two devices simultaneously. Check that Jellyfin reports **Direct Play** on the intended browsers and that the VM has disk and memory headroom. Revoke the test viewer's gateway and Jellyfin sessions and confirm a fresh media request is denied. Invite the first household after these checks and the restore test pass.

## 5. Recover from loss or compromise

Oracle may reclaim a free VM that meets its idle criteria over seven days. Keep a reproducible deployment recipe and an encrypted, independent backup of Jellyfin's consistent database and configuration, Authelia's user file, authenticator database, configuration and encryption key, and the Caddy configuration. Keep restore secrets in 1Password. Pull backups from a trusted workstation so only that workstation needs access to the home backup repository. [Oracle idle instance policy](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) · [Jellyfin backup and restore](https://jellyfin.org/docs/general/administration/backup-and-restore/)

Before invitations, restore the configuration privately with matching software versions, republish one clip and verify MFA, library permissions and playback. Record how to repoint Hover if the public IP changes. Remove stale DNS promptly if Oracle releases the address. Track security releases for Jellyfin, Caddy and Authelia, apply OS security updates, and monitor disk use and transfer.

To take the site offline immediately, stop Caddy and close public web ingress in OCI. Keep Bastion available for investigation. After a suspected compromise, rebuild from a trusted image, rotate affected credentials and session keys, and repeat the external access tests before reopening.
