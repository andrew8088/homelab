# Artifacts private pilot

Source lives in the sibling `artifacts` repository. The current pilot supports
private Markdown, isolated HTML, transactional saved entries, reusable media,
owner history controls, browser file import, full-page presentation, ZIP exports, structured datasets, owner-approved HTML dashboards and eighteen scoped MCP
tools. See its `docs/implementation.md` for completed and outstanding checks.

One non-root pod with a read-only root filesystem and no ServiceAccount token
holds an exclusive flock on
`/mnt/primary/k3s-storage/artifacts-data/.artifacts.lock`. `Recreate` and the
required `Directory` hostPath prevent overlapping writers and empty-volume
fallback. The hostPath is the documented Restricted-profile exception; namespace
audit/warn labels remain enabled. The node must provision mode 0700 ownership
10001:10001 and explicitly run the pinned binary's `init` once before startup.

The Tailscale operator is the only network ingress. Default deny covers both
directions; combined namespace/pod selectors admit the viewer proxy only on 8080
and the renderer proxy only on 8081. Service configuration requires the exact
owner login and each selected proxy's exact `/32` or `/128` address in its
respective `trusted_proxy_cidrs` or `renderer_proxy_cidrs` array.
Broad pod subnets also trust the host's CNI gateway and are unsafe. A replacement
proxy with a new IP fails closed until its labels/UID are checked and the
configuration is updated, followed by a compatible application restart.
The service checks the actual
socket peer before trusting headers, rejecting direct node, host-network and LAN
peers even when NetworkPolicy has an exception. Do not allow node/LAN CIDRs,
trust X-Forwarded-For, or expose this listener publicly. Verify the actual proxy
source and identity forwarding after any CNI/operator change.

The `artifacts-config` Secret mounts `service.json`, containing the viewer
origin, stable owner mapping, proxy networks and scoped SHA-256 credential
verifiers. It contains no raw machine credential. Normally manage it through
namespace-tagged 1Password items. The owner has authorized a temporary protected
plaintext credential file outside both repositories until they can move it.
Configuration is read at process startup. Apply credential-verifier or owner/proxy
changes through the protected Secret and a compatible Recreate rollout. Verify
that a revoked credential is denied after restart.

## Release

1. Commit and review the application source. Record the initial numeric ceiling
   independently of the database. Keep real content out of this pilot.
2. Run `K3S_NODE=k ./scripts/build-artifacts.sh`. It tests an exact `git archive`,
   cross-compiles the static binary, packages a scratch OCI image, imports it,
   checks its configuration ID, pins the manifest digest and stages the exact
   source with an image/Git/hash receipt. Untracked app files are excluded. It
   neither applies manifests nor makes version commits.
3. Verify Primary/Backup mounts and reserves, latest recovery receipts, the common
   backup lock and pause journals. Require an initialized data directory and
   current configuration. Apply namespace and deny policies before any listeners.
4. Render, server dry-run and diff using `kubectl --context default`. Apply this
   Kustomization, watch rollout, verify the running image and real tailnet path.
   Test denied identities, tokenless MCP, invalid credentials, unrelated pods, host-network
   peers and egress. Verify restart and immutable old links with synthetic data.
5. Commit the resulting digest pin and aggregate verification evidence. Roll back
   with a compatible prior digest and current policies; preserve data. Incompatible
   migrations require a verified matching image/data restore with writes stopped.

Stage 3 uses `artifacts-render.twin-barley.ts.net` on its own Service and Ingress.
Its selected proxy reaches only 8081; the viewer proxy reaches only 8080. Configure
`renderer_origin` and its exact `renderer_proxy_cidrs` in the private service
configuration. The renderer has no API or MCP surface. A proxy address change
fails closed until the address is reverified and the Secret/restarted pod updated.
No public or tunnel connection is enabled.

## Recovery integration

The coordinator cold-copies the complete data directory while holding the same
flock, and pauses Artifacts even when it is unready. A lock timeout fails capture
and restores the original replica intent. Restored SQLite is checked on disposable
copies for integrity, foreign keys, pointers, publication/media receipts, full
version manifests, every referenced or unattached media hash and immutable digests. New app snapshots require the captured revision inventory and exact
released source. Historical snapshots without Artifacts remain valid. Unsupported schema revisions fail closed until the corresponding verifier ships.

The schema-3 verifier also inventories saved-data contracts, hashed KV values,
tombstones, checkpoint snapshots and mutation receipts. A private
`artifacts-fixture.json` in the node's backup artifact cache identifies only the
permanent synthetic counter and immutable source/media hashes. Set
`synthetic_fixture_required: true` in `artifacts-required.json` after registering
it. Captures include that descriptor and derive the expected counter value hash
from the cold inventory. The isolated runner checks the original fixture, then
exercises new conditional writes, activation, stale views and restart retries on
a second disposable copy. Scratch uploads use a separate writable `/tmp` mount.
It runs with only loopback networking and a 512 MiB memory limit.

Schema-3 backup tooling passed all 59 Linux regression tests without skips.
Installation and real schema-3 destination drills must be recorded separately.

Use `scripts/install-backup-automation.py --source-ref HEAD` after committing the
backup changes. It verifies installed tooling against the reviewed commit and
archives that exact commit, excluding unrelated local/untracked work. Review the
installed release, retained timers and a real capture/restore before relying on
the pilot. Keep `artifacts-required.json` in the node's private backup artifact
cache once onboarded so a later missing deployment cannot silently drop coverage.

After potential database rollback, use the independently stored numeric ceiling
and the application's offline `reserve-after-restore` command before reopening
writes. Never initialize an empty database in place of a missing library.

`homelab-backup vault` is a complete Vault job: it copies the encrypted app point
and builds/verifies the bulk snapshot. An Artifacts-only restore proof can reuse
an existing verified Vault app receipt and its authenticated readback under the
common lock. Do not start another complete sync merely to repeat that proof.

## Stage 2 verification

The stage-2 image used application source `ed72533` and SQLite schema 2. Its
Recreate rollout took 4.68 seconds. The private CLI uploaded a synthetic H.264/AAC
MP4 and two generated PNGs using a separate read/upload credential; the main MCP
credential retains read/create/append only. A two-version Markdown fixture changes
the photo while reusing the video. Exact manifests, old bytes and publication
retry receipts passed. Real proxy checks cover 206, 416 and matching/mismatched
If-Range. The extracted ZIP rendered from local files in Safari with its image.
Safari's automation tab is hidden, so playback/seek completion remains pending.

Backup run `20261213T162103Z` and Vault job `20261213T173641Z` passed through the
normal coordinator. Each destination's captured schema-1 image passed a second-copy
NIC-free restart/retry drill (3.24s Backup, 3.34s Vault). Those snapshots predate the
media fixture. Do not treat them as media or saved-data restore evidence.
The installed media-aware backup release is `automation-083552e39876251f`; source
and installed hashes and all four existing timers were verified.

The durable budget remains 10 GiB. Two uploads are capped by the 1 GiB disk-backed
scratch volume; GOMEMLIMIT is 384 MiB within the 512 MiB pod limit. Writes preserve
100 GiB free on Primary. Reads and owner exports remain available at quota.

## Stage 3 verification

The initial schema-3 release used source `7a6be5c` and image digest
`d4e737d3de73e777d2b20d0b77b271a4d882004ef908c416573a747c2aa40e68`.
Before rollout the exact image passed a NIC-free Linux smoke in 3.67 seconds,
including saved-data activation, conditional writes, crash/restart retry and
Go/Python state-verifier compatibility. A verified cold schema-2 copy preserves
all six prior revisions and three media items for matching-image rollback.
The migration rollout took 5.18 seconds. Both HTTPS origins and owner-only
aggregate storage status passed; the new hostname completed normal certificate
issuance after its first request.

`check-artifacts-boundary.py` checks both ports: unrelated pods cannot connect,
host-network spoofing is denied, each selected proxy reaches only its own
authenticated listener, and application API/internet/DNS egress is denied.
Its temporary pods were removed. Safari exercised the real SDK: temporary data
reset, acknowledged writes survived reopening, activation preserved value 42,
the old tab's write failed and removed its iframe, and a separate data restore
returned 43 to 42 while leaving version 2 active. Visible video, iOS, Chromium
and independent-client acceptance remain outstanding.

The installed backup release `automation-bcd7542173ace899` includes the schema-3
verifier, writable restore scratch and interruption measurement. Every installed
file hash, archived source `66f1a31`, empty pause journals and four active timers
were checked before rollout.

The final image uses source `d4e16e3` and digest
`f85049a544c2eafce291bc52ec7890032cc7a379aa5bcfa443e27042b39ccda6`.
It adds the documented owner browser import fallback and cleans unfinished private
upload copies at writable startup before quota accounting. Read-only recovery
preserves inspection evidence. Exact-archive release checks and the NIC-free
image preflight pass (3.69s); compatible rollout took 3.96s. Real HTTPS Chromium
tests streamed a PNG, verified content deduplication, imported an explicitly
selected HTML file with an image alias, and proved source/title remain inert until
Run. Both-port boundary and egress checks passed again.

Native macOS Safari also opened the real counter fixture, loaded its declared
image and visibly decoded the H.264 clip in a temporary preview. Play/Pause and
the burned-in advancing video time were observed. Its private media link then
passed a native pointer seek during playback: the decoded frame reached 1.70s
and advanced to 2.90s. The temporary tabs were closed. Chromium has passed online
and network-disabled ZIP playback/seeking; actual iOS/second-device acceptance
remains outstanding.

The initial schema-3 Backup snapshot
`e5cba63c90fcdaf3f6af794e97c27efdb6fd03eb24b9a14ebf00badeff09abd8`
passed full encrypted readback for run `20261213T201851Z`: five artifacts, nine
revisions, three media records, one saved key and three checkpoints. Artifacts'
drain/copy/restart took 6.26s. This point predates the final browser import fixture;
final-image Backup/Vault capture and original-fixture restore drills follow it.

Final Backup run `20261213T210139Z` passed with full snapshot ID
`df08a18a35b1302a688b0d9c173b9c6896e20b48b473a25b08439e63b20cd373`:
six artifacts, ten revisions, four media records, one saved key and three
checkpoints. Its Artifacts interruption was 5.95s. A separate supervised proof
extracted and hashed the image's OCI graph from that encrypted archive, imported
it into a private containerd namespace and passed original-fixture/restart tests.
Both verifiers rejected a removed blob. The lost-URL drill issued URLs on a
disposable future branch, then showed that the older recovered copy preserved
old links, left lost links missing and allocated above the independently recorded
999,999 ceiling. Saved value 42 survived. The complete proof took 15.23s and
cleaned its namespace. An initial temporary-driver error was corrected before
the fresh-copy passing run. This artifact-specific result does not replace the
global isolated restore gate.

Normal full Vault job `20261213T215032Z` subsequently completed successfully. Its
independent encrypted app snapshot is
`55dded116ca2fcd5a67a21196c7eb84da2bf1b54f3a360c017a1f519c6e6a87c`,
matching app run `20261213T210139Z`. The image extracted from that encrypted point
passed a separate original-fixture/restart/missing-blob proof in **11.81s**.
All six artifacts, ten revisions, four media records, one saved key and three
checkpoints match between destinations. The final audit verified backup release
`automation-023c06197939b380`, its installed hashes, archived source `2c47259`,
four active timers, empty pause journals and removal of the private proof
runtimes. Vault was cleanly unmounted at 17:36 Toronto and remains physically
attached. The next actual nightly run is scheduled for December 14 at 02:00
Toronto (03:00 fallback); its success is still future acceptance. The 10 GiB
budget remains unchanged; a representative full-size benchmark precedes any
increase.

After both destination proofs, the two task-private capture/readback trees and
disposable proof copies were removed with guarded cleanup, reclaiming about
180 GiB on Primary. Encrypted recovery points and receipts were retained.
The actual node probe passes with staging absent, reading interruption from the
verified receipt; the real HTTPS service probe passes too. Vault remains unmounted.

Dedicated Artifacts monitoring probes and schedules are prepared under
`monitoring/artifacts/`. Their real service dry run and all 62 Linux regressions
pass, including a node dry run against the final receipt and real pause journals.
Provisioning is blocked by unavailable Healthchecks management access;
no dedicated check IDs or new schedules have been assumed. Existing monitoring
files and schedules are preserved.

## Full-page viewer update

The full-page viewer release used source `880c1ca` and digest
`0b1547dad244b20d8b49024137b41f87d8a22e6116fcea6872b028c6aa28467f`.
After Run, **Full page** fills the browser window with the existing sandbox and
a compact trusted version/status/Stop/Back to details toolbar. Layout changes
preserve its MessagePort, preview entries and live connection. Stop closes the
view and returns to details. This compatible viewer update has no schema change.

Race/SDK/OCI/vet checks and the real-browser regression passed from the exact
release archive. The NIC-free Linux image check passed in 3.64s; Recreate took
4.40s. Real private Chromium checks cover desktop/narrow/landscape geometry,
opaque origin, preserved preview state, live Pending/Saved/Failed status and
Stop revocation. Safari confirmed the frame fills the viewport below its 63px
trusted toolbar, keeps the same iframe on return, displays saved counter 42 and
closes correctly on Stop. Both HTTPS service probes pass after deployment.
Both-port spoofing, proxy separation and application egress checks pass; the
temporary probe pods were removed.

## Normal mode by default

The normal-default release used source `f4a2d57` and digest
`9dfdca13b56215c71b9bbf7d2bdabb3270f76f37ac6e148669fec2d844ab199d`.
Owner HTML pages automatically run normally. The toolbar always includes
**Run as preview** for an empty temporary store and **Run** to return normally.
Normal stateful versions, including historical ones, use only their artifact's
saved entries; new artifacts and copies start empty. Normal stateless pages keep
saving off. Archived/read-only saved data stays unavailable normally and can be
previewed explicitly. A pending head is checkpointed/selected through the owner
POST API before its normal startup. Generation revocation and sandbox isolation
remain enforced. Mode switches and reloads preserve full-page presentation.

Exact-archive race/SDK/OCI/vet checks and the expanded real-browser matrix pass.
The isolated Linux image check took 3.73s and compatible Recreate took 3.86s.
Real private Chromium verified automatic normal startup, preview isolation,
durable reloads, desktop/narrow/landscape controls, save status and Stop. Safari
opened historical counter v1 normally at 42, previewed at 0 and returned to 42 in
full-page mode; the current link remains v2. Both-port spoofing/proxy/egress and
HTTPS health checks pass. This release has no database migration.

## Full-page startup and Details menu

The full-page-startup release used source `1466f9a` and digest
`59feea628cfbbf3292ab2ae1ea01a4064b4a5024aad71449f0cb3a36120d38e7`.
Runnable owner HTML opens normally and fills the browser window immediately,
including after reload. The trusted toolbar keeps Stop, save status and
**Run as preview** available. **Menu → Details** reveals the library controls;
**Menu → Full page** returns to the full-page artifact. Layout changes keep the
same sandboxed iframe, temporary entries and saved-data connection. The chosen
layout persists across mode switches within the page; a fresh load starts full-page.

Exact-archive race/SDK/OCI/vet checks and the expanded Chromium matrix pass,
including menu hit targets, keyboard dismissal, startup/reload defaults and
desktop/narrow/landscape layouts. NIC-free Linux preflight took 3.66s and the
compatible Recreate rollout took 4.45s. Private HTTPS Chromium and Safari checks
passed; Safari retained saved counter 42 and the same iframe across both menu
choices. Stop removed the iframe and returned to details. Both HTTPS probes,
backend-port spoofing, proxy separation and application egress checks pass.
This release has no database migration.

## Compact toolbar

The compact-toolbar release used source `df5fea3` and digest
`158811939ea844da8b7dfb2a5ee2e8aa8ae69d4c55854e6bf2164aa45b102cf8`.
The full-page toolbar contains only the title/version/mode and Menu. Run,
Run as preview and Stop join Details and Full page inside Menu. Save status
appears in Details. Menu actions close the menu and return keyboard focus to
its toggle. The title and Menu share one compact row on narrow screens.

Checkout and exact-archive race/SDK/OCI/vet and browser checks pass, including
desktop/narrow/landscape menu reachability, focus, state and status. NIC-free
Linux preflight passed in 3.46s; compatible Recreate took 4.06s. Private HTTPS
Chromium and Safari passed all menu actions; Safari measured a 61px toolbar,
previewed at 0 and reopened saved value 42. Details retained the same iframe and
showed save status; Stop closed it. Both HTTPS probes, backend-port spoofing,
proxy separation and application egress checks pass. Disposable proof data and
probe pods were removed. This release has no database migration.

## Scrolling toolbar

The synchronized-scroll release used source `7be940f` and digest
`63acdd41ae102eb9e3a9de1a7753e24ddd60dce343c1b05b1bad8884ecd04886`.
The toolbar scrolls out of view with artifact content and returns at the top.
Bounded vertical scroll reports use the existing private MessagePort; they move
the parent only through the toolbar's height. The sandbox keeps a stable full
viewport and saved-data connection. Large internal scroll panels are supported.

Checkout and exact-archive race/SDK/OCI/vet checks pass. Chromium covers native
wheel and internal-panel scrolling at desktop/narrow/landscape sizes, returning
to the top, Details transitions, ignored unbound messages and retained state.
Visible macOS Safari scrolled the bar away and back with native wheel input,
preserving counter 42. Isolated Linux preflight took 3.69s; compatible Recreate
took 4.23s. Both private HTTPS probes, backend-port spoofing, proxy separation
and egress checks pass. Temporary proof data, boundary pods and the native test
tab were removed. This release has no database migration.

## Normal header correction

The normal-header image used source `0928c65` and digest
`13f3d266a9ed30b4e31250d1846baaf5a81d50032736ce629551d604d3ef6c97`.
The header and a content-sized sandbox share normal document flow. The browser
scrolls them together; no scroll listener synchronizes or animates the header.
Content-height reports retain the opaque sandbox and allow growth, shrinkage
and responsive reflow. Explicit fragment links, section jumps and back-to-top
actions use bounded navigation requests over the existing private MessagePort.
Details retains native iframe scrolling. The public SDK and data contract remain
unchanged.

Checkout and exact-archive race/SDK/OCI/vet checks pass. The browser matrix
requires one-for-one movement, one document scrollbar, partial upward scrolling,
dynamic sizing, internal controls, in-page navigation, state and Stop across
desktop/narrow/landscape layouts. Real private Chromium passed the matrix;
visible Safari passed the actual long owner page and its navigation controls.
Isolated Linux preflight took 3.90s and compatible Recreate took 3.92s. Both HTTPS
probes, backend-port spoofing, proxy separation and application egress checks
pass. Temporary proof data, boundary pods and the native test tab were removed.
This release has no database migration.

## Removed service preview mode

The preview-removal image used source `5b3276c` and digest
`4c54758b5965977628315f1d2ad2d53ffe8bf47a053e9a276e1774536ee05a85`.
Menu offers Run, Stop, Details and Full page. Stateful pages always use their
artifact's saved entries, including when reopening a historical version. The
view API accepts only an exact version and derives storage from the immutable
persistence contract. Archived/read-only stateful pages show Details and cannot
run. Stateless pages and offline ZIP exports retain temporary storage; the v1
SDK's `preview` storage label remains for compatibility. There is no database
migration.

Checkout and exact-archive race/SDK/OCI/vet checks and the Chromium matrix pass.
Coverage includes absent preview controls, saved Run/reload behavior, historical,
new/copy/stateless runs, archived pages, all layouts, sandbox isolation, save
status/failures and Stop. The final NIC-free Linux image preflight passed in
3.59 seconds with restart/retry and Go/Python saved-state verification; compatible
Recreate took 3.97 seconds. Private HTTPS Safari verified the simplified menu,
saved counter 1 after Run/reload, Stop and the archived-page Details fallback.
The disposable fixture was archived and temporary browser tabs were closed.
Both HTTPS health probes and both-port spoofing/proxy/egress checks passed;
temporary boundary pods and isolated proof data were removed.

## Separate rendering and metadata

The render/metadata image used source `272f270` and digest
`7e025c508caee9b31ef3e89307ee8935e42bbd0dd5a786eac8124cea4dba1188`.
Artifact URLs render only the artifact. Appending `/meta` shows source, history
links, exports, checkpoints and owner management without embedding or starting
it. `/a/<id>/meta` resolves metadata for the selected version. The render toolbar
contains title/version, save status and a Details link; metadata has an Open
artifact link. Run, Stop, Menu and layout switches are removed. Navigation
automatically disposes and revokes the view, and browser back/forward opens a
fresh authorized view. Copy and source-restore actions lead to the new version's
metadata. Markdown follows the same render/metadata split. No schema or SDK
change is required.

Checkout and exact-archive race/SDK/OCI/vet checks pass. Chromium covers inert
metadata before first activation, saved navigation/reload/back behavior, automatic
grant cleanup, historical/new/copy/stateless artifacts, archived pages, sandbox
isolation, scrolling/navigation, all three layouts and pending/saved/failed status.
Routing tests preserve existing canonical links, including a title slug of meta,
and keep metadata tied to the requested revision. The NIC-free Linux preflight
passed restart/retry and saved-state verification in 3.66 seconds; compatible
Recreate took 3.46 seconds. Private HTTPS Safari verified metadata before
activation, automatic rendering, absent execution controls, saved counter 1 after
Details/Open artifact navigation, and management remaining on `/meta` after
archive. The synthetic fixture was archived and its browser tab closed. Both
HTTPS health probes, backend spoofing, proxy separation and egress checks pass;
temporary boundary pods and isolated proof data were removed.

## Thin artifact header

The thin-header image used source `fbb689f` and digest
`7fd6a6e5f4e360a8ca5016b00b58e310d58fb6497ec9028ad3d5e32f88bffe9c`.
Rendered HTML and Markdown use a 32px header containing only home and meta.
Home opens the artifact index; meta opens the exact revision's detail page.
Title/version and routine status are removed from the header. Save failures
and unavailable-render messages appear below it. Index and metadata controls
retain their existing layouts. No schema or SDK change is required.

Checkout and exact-archive race/SDK/OCI/vet checks pass. Chromium verifies both
link destinations, the two-link-only header, its height across all three layouts,
hidden routine status, visible failures, navigation and normal scrolling. The
NIC-free Linux preflight passed in 3.64 seconds and compatible Recreate took
3.46 seconds. Private HTTPS Safari measured 32px, confirmed only the two links,
followed meta to the matching revision without an iframe, and followed home to
the index. Both HTTPS health probes, backend spoofing, proxy separation and
egress checks pass. The browser tab, boundary pods and isolated proof data were
removed.

## Markdown contents sidebar

The sidebar image used source `47c512e` and digest
`52304b00f48152d192fa78339be0d6cf19bb610d82ec86cd574d40d6fe9950f9`.
Markdown uses the same full-width 32px home/meta navigation as HTML. A sticky
left sidebar links to the document's heading hierarchy; small screens stack it
above the article and allow Contents to collapse. Heading-free documents omit
the sidebar. Labels and fragment targets come from sanitized rendered headings,
preserving duplicates, inline formatting, entities and Unicode. Markdown header
controls have no IDs that could conflict with heading fragments. Metadata and
offline exports retain their existing layouts. No schema or SDK change is needed.

Checkout and exact-archive race/SDK/OCI/vet checks pass. Markdown unit/browser
coverage includes nested and repeated headings, safe labels, matching targets,
native fragment navigation, sidebar placement, phone collapse, absent overflow
and the shared header across three layouts. Existing HTML browser checks pass.
The NIC-free Linux restart/retry preflight passed in 3.64 seconds; compatible
Recreate took 3.31 seconds. Private HTTPS Safari measured the full-width 32px
header and confirmed sidebar placement, heading navigation, the 390px stacked
layout, Contents collapse and metadata separation. Its original viewport was
restored and the temporary tab closed. Both HTTPS health probes, backend
spoofing, proxy separation and egress checks pass. Boundary pods and isolated
proof data were removed.

## Multi-page Markdown

The site release uses source `8ae895a` and image digest
`5626b5690b3083c428bd810e885b2fe0f38fe63ccacecb30a5ee5f5604d26668`.
A Markdown site shares one version and media map across up to 128 pages
and 1 MiB of source. The homepage is index.md. Current and pinned page
links append /p/ and the path without .md to their respective base URLs.
The existing schema-3 source column holds a tagged JSON snapshot. Keep a
site-aware image for recovery once any sites have been published. Earlier
images cannot render the new snapshots.

Race, SDK, OCI and vet checks passed on the exact archive. Local MCP,
browser and HTTP tests covered incremental publication, history, copy,
restore, pinned navigation, narrow layouts and ZIP previews. Isolated Linux
restart, retry and saved-data checks passed in 3.55 seconds. The image-only
Recreate rollout took 4.12 seconds. Both private HTTPS probes passed and
live MCP discovery returned seven tools with the new page parameters.
Proxy separation, unrelated pod, host-network and egress checks passed.
Temporary pods and recovery test data were removed. No production site
was created for the tests.

## Tailscale owner authentication for MCP

Local Codex clients can use the following configuration on the owner's tailnet.

```toml
[mcp_servers.artifacts]
url = "https://artifacts.twin-barley.ts.net/mcp"
default_tools_approval_mode = "writes"
```

Run `scripts/setup-artifacts-mac.command` as the Mac user who runs Codex.
It verifies discovery, backs up changed settings and installs the server or
removes the previous Mac helper reference. It leaves custom authentication
settings untouched. Reopen Codex to load the new configuration.

The viewer checks the exact proxy peer, host and owner login before serving
MCP. Without an Authorization header all owner devices share the writer
`mcp:tailscale` and one request-key namespace. This grants read, create,
append and inline media upload. Owner management remains in the browser.
Any process that can connect as the owner can use those MCP permissions.
Use Tailscale policy or device revocation to remove access. Explicit bearer
credentials retain their own scopes and attribution. Invalid credentials
fail even on an owner device. Streaming API upload credentials, browser
CSRF and renderer isolation are unchanged.

Source `1dea6ce` shipped as
`df9137d7838f94587d49053b8d30c53a5df2982d27b469040da99807b2e44d1b`.
Both MCP client modes passed isolated integration tests including publication,
revision and upload scope checks. Chromium, race, SDK, OCI and vet passed.
Linux recovery preflight took 3.50 seconds and Recreate took 3.91 seconds.
Live tests verified tokenless discovery and listing, explicit bearer discovery,
invalid credentials, rejected cross-origin and plain-text requests, both HTTPS
probes, proxy separation and network isolation. Probe pods were removed.

## Agent access release 1 — December 16, 2026 UTC

Application `1fb6eda` (MCP 0.2.0), image
`166b551d7a71ba56a12996e7b376f0233c47926bdba8cb5b90249e6da0ff3bde`,
backup automation `automation-326e21664c6a49ec`. Both backup schema gates
accept schema 4. The scheduled timers remained active.

Before rollout, a selective verified restic restore from Backup run
`20261215T080000Z` matched the sealed inventory. Non-root Linux binaries
with isolated loopback networking passed schema 3 verification, writable
migration, schema 4 verification and index rebuild with unchanged inventory.
Both MCP protocols, media, the captured synthetic saved-state fixture and
replay after process kill passed. The previous binary reopened a separate
schema 3 copy with the original inventory. Vault was offline.

The backup lock covered the production pause, cold copy and rollout (4.73 s).
The retained pre-migration directory on Primary is
`/mnt/primary/.homelab-backup-verification/artifacts-pre-schema4-20261216T025910Z`.
It includes the prior image reference. Preserve it pending verified schema 4
backup and isolated restore evidence. Reconcile later writes and number
reservations before any rollback.

Both HTTPS probes and network boundary tests passed. The live MCP endpoint
advertised eleven tools. Read-only checks verified build and caller scopes,
pinned search results, historical and three-page batch reads, directory and
conditional SHA-256 hashes, missing paths, original create and append receipts,
principal separation and invalid credential rejection. No live test writes.
Refresh clients that cached the previous seven tools.

## Structured datasets release 2 — December 16, 2026 UTC

Application `11e6efe` (MCP 0.3.0), homelab verifier `66715b7`, image pin
`65a50d2`, automation `automation-bc663c37af519bef`. The installed verifier hash
matched the checkout and all four timers stayed active.

The verified Backup restore from run `20261215T080000Z` matched its sealed
inventory. Release 1 advanced this disposable library to schema 4. Release 2
migrated it to schema 5 with matching historical inventory. All four dataset
tools, pinned history, JSON and CSV, both MCP protocols, saved data, crash
replay, schema 5 recovery and separate Release 1 rollback passed. Space the
dataset and HTML smoke suites apart to avoid HTTP 429 during combined tests.

The locked rollout retained the verified schema 4 directory and prior image
reference under
`/mnt/primary/.homelab-backup-verification/artifacts-pre-schema5-20261216T033529Z`.
The first offline command exited unsuccessfully after migration committed.
Offline verification showed schema 5. Rebuilding search with a writable
64 MiB tmpfs at /tmp succeeded. Both verifiers matched the original inventory
before reopening (10 artifacts, 18 versions, 121 receipts, 45 media, three
state keys and five checkpoints). Use the prior image and cold directory
together for rollback after preserving newer data and reconciling issued IDs.

Running digest and both HTTPS probes passed. Live discovery returned 15
tools. Dataset calls rejected the synthetic Markdown target, the machine
credential lacked correction permission, and no live test data was created.
Prior receipts, search, page hashes and network isolation passed.
A fresh online SQLite backup with blobs on Primary passed an isolated
restore with the pinned image, saved-data fixture and restart replay.
Keep the cold rollback until a scheduled encrypted schema 5 backup and
destination restore are verified. Vault was offline during this release.

## Interactive dashboards release 3 — December 16, 2026 UTC

Application `1e46ed2`, MCP 0.4.0, backup checks `8d4aa82`, pin `d6fe899`,
automation `automation-c679527110144c84`. The installed verifier hash matched
the reviewed file and all four timers remained active.

The selective restic restore from Backup run `20261215T080000Z` matched the
sealed inventory and was brought to schema 5 with Release 2. A separate
online backup captured the current schema 5 library. Both disposable drills
passed schema 6 migration, unchanged inventory, synthetic dashboard approval,
current and pinned queries, change summaries, correction detail, dependencies,
crash replay, schema 6 recovery and rollback to matching schema 5 copies.

The image-only rollout under the backup lock took 5.66 seconds. The verified
cold rollback directory and prior image reference remain on Primary at
`/mnt/primary/.homelab-backup-verification/artifacts-pre-schema6-20261216T040801Z`.
Both inventories matched across migration with 10 artifacts, 18 versions,
121 receipts, 45 media, three state keys and five checkpoints. Restore the
complete prior directory and image together, preserving subsequent history
and reconciling issued numbers before reopening.

Running digest and both HTTPS probes passed. All 18 tools were discovered.
Owner and token checks on existing synthetic fixtures verified get_changes,
exact source reconstruction via compare_versions and empty current, historical
and exact-version get_dependencies results. Populated bindings and approvals
were tested only on isolated copies. A fresh schema 6 online backup on Primary
passed isolated restore with the deployed image, both protocols, saved state
and forced restart replay. Vault was offline. Keep the cold copy pending
verified encrypted schema 6 capture and destination restore.

## Library table rollout — December 16, 2026

Application `d95d9da` passed the archived build checks. The image-only
rollout under the backup lock retained schema 6. The running digest matched
the pin, both HTTPS probes passed and the live JS and CSS matched the build.
Safari showed relative publication times with full local date tooltips on
all 24 visible rows. The synthetic version 1 link and digest survived restart.
Owner MCP access and invalid-token rejection behaved as expected. Disposable
pod, host-network, proxy separation and egress checks passed.

## Library tag dropdown — December 16, 2026

Application `0e51c1f` passed the archived build checks. Only the image
changed under the backup lock. The running digest matched the pin. Safari
showed 25 distinct tags and retained all choices and the selected tag after
a search returned the matching row. Both HTTPS probes, deployed CSS, MCP
owner access and invalid-token rejection, the synthetic version 1 link and
digest, and network isolation checks passed.

## Library metadata links — December 16, 2026

Application `6e4913d` passed the archived build checks. The image-only
rollout under the backup lock matched the pinned digest. Safari verified
all 24 visible Meta links against their version URLs at desktop and phone
widths and opened the first metadata page. Both HTTPS probes, deployed CSS,
MCP owner access and invalid-token rejection, the synthetic version 1 link
and digest, and network isolation checks passed.

## Metadata toolbar and tabs — December 16, 2026

Application `07fe1b8` passed the archived build checks. The image-only
rollout under the backup lock matched the pinned digest. On the synthetic
counter, Safari opened and closed all four management panels, displayed
inert source and parsed the saved entries as JSON at phone width. No
management changes were submitted. Both HTTPS probes, viewer assets,
MCP owner access and invalid-token rejection, the synthetic version 1
link and digest, and network isolation checks passed.

## Starred library — December 16, 2026

Application `b0a3861` passed the archived build checks. The image-only rollout
under the backup lock matched the pinned digest. Safari confirmed the default
Starred view, adding a star from Recent, persistence on navigation, removal
from metadata and the separate Archived list. The report returned to its
original unstarred state with unchanged version, digest and generation.
Both readiness probes, viewer asset hashes, MCP build, invalid-token rejection
and network isolation checks passed.

## Mobile layout and viewer controls — December 16, 2026

Application `d143767` includes `da704ac` and the native Safari menu sizing
correction. Both archived builds passed make check and the local Chromium
acceptance suite passed with synthetic data, including slow and reduced motion.
Both image-only rollouts used the backup lock. The final pod matched the pin.
Safari measured 375px document widths on Import and Media at 375px and 44px
library controls. Expanding a record preserved the first data column position.
The renderer returned one 502 immediately after replacement. Two subsequent
checks passed both HTTPS probes, asset byte comparisons, the original synthetic
link and digest, owner MCP access and invalid credential rejection. Network
isolation passed and the final pod had zero restarts.
