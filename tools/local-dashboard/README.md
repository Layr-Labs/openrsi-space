# OpenRSI local-run dashboard

A browser dashboard for local harness research and problem development.
**Run locally** executes a downloaded problem in Docker. It needs no Mac app,
VM, enrollment, or Yukon login. **Run and send to OpenRSI** uses the separately
configured Mac app and VM and submits evidence to the verifier.

- Python with the existing `[mac]` signature-verification dependency; no CDN.
- Binds to `127.0.0.1` only.
- The legacy Docker queue can read Claude credentials from Keychain.
  `--mac-only` disables that legacy queue and Keychain access; it does **not**
  disable Workspace Docker runs or problem development.

## Start

```sh
/path/to/openrsi-space-dev/start-manager
```

Use `./start-manager --port 8000` for a different port, or add `--mac-only` to
disable the legacy Docker queue. The launcher installs the Python
dependencies from the uv lockfile and opens the local browser UI.

To use Yukon's typefaces, place licensed copies of
`PPTelegraf-Variable.woff2` and `ABCReproVariable.woff2` in the workspace's
`fonts/` directory (`local-data/fonts/` by default). The manager serves
these two files locally. The browser uses system fonts when the files are
unavailable.

For attested runs, click **Prepare VM** in System. Setup checks the signed release channel and
prepares the **newest compatible VM**. Compatibility checks the host API,
required host features, dsmack revision, result transport and Mac app identity
against the bundled contract, plus the installed app's signature when present.
If the channel is unavailable, setup uses the last verified compatible release
and displays a notice. An incompatible channel release also leaves the compatible
release selected and explains which software needs updating. Invalid signatures,
rollback and conflicting release sequences fail without starting a download.

Matching files in `bundled-runtime/` or the verified cache are reused. Newer VM
files are downloaded from GitHub Releases with GitHub CLI access to the private
release repository. Both paths authenticate the release and verify file sizes,
hashes, VM contents and pins. The selected signed metadata is saved with the
first-setup state so retries and System use the correct version and trust checks.
The current byte-transfer VM requires neither Docker nor a result extractor.

Preparation appears in **System → Current versions**, with retry in **System
updates** and manual download details in **Debug**. Files go to
`local-data/runtime/<release-id>/` and verified downloads to
`local-data/downloads/<release-id>/`. Existing Mac configurations are not
changed; updates remain an explicit action. `--no-runtime-setup` skips automatic
VM preparation for configured Mac hosts. Fresh local-only workspaces skip VM
preparation entirely. The Core app is installed separately through Iru Self Service;
preparation does not connect/enroll it, boot a VM or submit a run.

The default data directory is `local-data/` inside this repository, independent of
the Terminal's current directory. Starting the server automatically creates:

```text
local-data/
  harness-dev/       # coding agents' work in progress
  harness/           # ready-to-run harness folders
  runs/              # Mac results for a workspace-root host configuration
  problems/          # signed problem packages
  mac-requests/      # saved run settings
  dashboard-state/   # manager configuration, registry, and jobs
```

Startup installs and registers **Return 42**, including an offline run profile,
and downloads **Echo 42 v1** and **ECDSA Fail v3** in the background (about
649 MB total on first use). The folders and harness appear immediately; downloads
show progress or a retryable error in the UI. The starter catalog is visible
before Mac runtime setup. No harness, model request, VM, enrollment, or submission
is started. Repeated startup reuses downloads and never replaces existing
harness code, request settings, or run history.

Starter publisher-signed manifests ship with the manager and are pinned by
SHA-256. Package bytes must match the size and digest in those manifests before
becoming downloaded; the Mac host independently verifies publisher signatures
before running. No archive code is executed during setup. Existing custom
publisher configuration is preserved and skips these development defaults.
`GET /api/state` includes `bootstrap` progress. `POST /api/bootstrap` with `{}`
retries preparation/downloads; it uses the normal dashboard authentication.

For a new host setup, set its configuration's `state` to the workspace root to
use these `runs/` and `problems/` folders. An already configured Mac keeps its
actual state path, and starter packages are populated there. Docker local
Workspace results are saved in `dashboard-state/workspace-runs/<run-id>/`.
Legacy Docker queue results remain in `.openrsi/local/` or `.openrsi-new/local/`.
To open an existing workspace, set `OPENRSI_WORKSPACE=/absolute/workspace`.
Explicit configuration paths and existing `.dashboard-state` / `.openrsi/mac`
state are retained. Nothing is moved or deleted automatically.
History reads all saved runs from the connected state, including earlier tests;
an empty state has no sample run history. **Storage location** in History and
Harnesses shows the current paths, also returned as `storage` by `GET /api/state`.

Workspace Docker runs verify the publisher signature and archive, load the
publisher's evaluator, build the selected harness, and evaluate its final
candidate. They currently provide final evaluation only, not interactive
evaluation during research. Harness builds may download dependencies; the
running harness has no direct Internet access. Optional OpenAI/Anthropic model
calls use a separate Dungeness gateway with the selected local credentials.
The scorer runs without network access. No local result is submitted remotely.

`POST /api/workspace/launch` takes the same profile, problem, release, model,
cost/time, repeat and idempotent `request_id` settings as the Workspace form,
with `run_mode: "local"`. It works without Mac configuration, including in
`--mac-only` mode. `GET /api/workspace/log?id=<run-id>` returns bounded local logs.
Problem sync/download also work independently of Mac setup. Local run adapters
are reused from `--problem-tools` or a pinned `openrsi-problems` checkout fetched
on first use. All endpoints use the manager's normal local authentication.

Use `--port 8765` to select a port. The server prints its local browser URL;
`--open` opens it. Each page load receives the current API token from the local
server, so new tabs and reloads work without a special access link or browser
storage. Restarting the server rotates the token; reload to reconnect.
API requests still require that token, and foreign hosts/origins and framing
remain blocked. The API token is also saved with mode 0600 in
`$OPENRSI_DASH_STATE/api-token` for local agents. Keep the state private.
One dashboard manages a workspace/state at a time, even across different ports.

The navigation leads with **Workspace**, **Problems**, and **Harnesses**.
**More** opens **Verification**, **System**, **Quickstart**, **Verification
guide**, and **Welcome**. Each view has a direct bookmark on the same local server.
Info opens with the OpenRSI app and its architecture diagram, followed by the
actual server verification checks and separate sections for **Mac App Attest**, Linux VM/Enchantment, Dungeness,
and HTTPS. The measurement table distinguishes server checks from enforcement
inside the approved app and guest. Each section has a direct bookmark.
`/#mac-attestation` opens the App Attest section; legacy `/#proof` and `/#proofpage`
links open Info at the app overview.
Existing `/#runs` links open Workspace.
The root URL opens **Workspace**.
**Quickstart** is at `/#quickstart`. Its prerequisite link opens **Setup your
system** in **System**. Old `/#welcome-quickstart` and `/#quickstartpage`
bookmarks redirect to `/#quickstart`.
System holds downloads, updates, installed versions and paths, and compatibility status.
Old `/#setup`, `/#prerequisites`, `/#mac-security` and `/#mac-setup` links open
System. The latter scrolls to First-time setup. System always shows
Current versions, First-time setup, System updates, and a collapsed Debug box at the end.
Each box has a heading permalink. Setup your system links to the Quickstart tab.
The update section is `/#system-updates`; old `/#runtimeupdates` bookmarks redirect there.
System shows **OpenRSI Core (Dev)** from Iru Self Service (`OpenRSICoreDev.app`), the Linux
runtime, and Mac compatibility checks.
Current versions shows an editable app path, VM folder, and Docker extractor
image ID beside their installed versions. The extractor lives in Docker, not at
a filesystem path. Pressing Enter or leaving an edited field validates the selected app signature,
approved VM contents, runtime pins, and exact Docker image in a background worker.
It preserves enrollment and switches the saved configuration only when no run or
update is active. This edits an existing configuration; first-time enrollment
still requires host configuration.

**System updates** downloads the VM and runtime pins from GitHub Releases,
using the exact assets named in the signed release metadata. The manager verifies
the signature, file sizes and hashes, then unpacks and checks the VM into
`<repo>/local-data/runtime/<release-id>/`. The Mac app boots the VM.
The current byte-transfer runtime needs neither Docker nor a result extractor
for preparation. Older runtimes still load their signed extractor archive into Docker.

The manager uses existing GitHub CLI access to `Layr-Labs/enchantment`.
It does not change the user's saved login. If access is missing, sign in with
`gh auth login --hostname github.com` and retry.
The cache lives in `<repo>/local-data/downloads/<release-id>/`.
Local bundles and explicit IT archive imports remain supported. Historical
registry descriptors are authenticated as part of older signed metadata, but
downloads always use that metadata's GitHub Release assets.
These folders are relative to `OPENRSI_WORKSPACE` when overridden. Initial
downloads and updates use the same layout. Download links and destinations are
shown above the button. It never downloads the Mac app. Existing combined
bundle caches, app installations, VM paths, and enrollment are preserved.

Publishing packages alone does not switch clients: the publisher must sign and
publish the metadata revision with the exact registry manifest digests. The
app/VM measurements and verifier approvals remain unchanged for a transport-only
revision.

Agents can submit the same location change to authenticated
`POST /api/mac/components` with `app` (absolute `.app` path), `assets` (absolute VM
folder), and `extractor_image` (full `sha256:` Docker image ID). The response is
202 while validation runs; poll `GET /api/mac/runtime-update` and its
`component_paths` status for `saved` or `failed`. Failed validation leaves the
selected configuration unchanged.

**Quickstart** links to **System**. Initial host configuration and enrollment follow the
[host configuration reference](https://github.com/Layr-Labs/enchantment/blob/main/docs/releases/dev-macos-arm64-2026-11-14.md#configure-on-a-mac);
the manager performs subsequent VM updates. The current app may
still be named `OpenRSIRunner.app`; compatibility uses its signing identity and
CodeDirectory hash, not its folder name.

System shows the installed Mac app, VM, and Docker result-extractor image. Its
top-right update indicator uses the server's daily authenticated release check;
stale or failed checks never show “Up to date.” Extractor mismatches appear in
red, while an unavailable Docker daemon is reported as unconfirmed. A missing
matching extractor can be restored through the runtime update without replacing
an already current VM.

Its `/#echo42` link opens Problems with the Echo 42 search and downloaded-only
filter disabled, so a new user can find and download the package.

The read-only `GET /api/mac/checks` endpoint remains available to coding agents.
It reports each local requirement as Pass, Needs attention, or Not confirmed,
and includes the check time. It checks Apple Silicon, macOS, SIP, readable
startup policy, tools, Docker, physical RAM, VM metadata/runtime pins, the app
signature/configured digest, saved enrollment files, helpers, and disk headroom.
The Full Security check targets the current startup volume using read-only
`bputil -d`; if macOS requires root or the output is unrecognized, it reports
Not confirmed, not disabled. Check results link directly to their relevant
support documentation. The check never infers Full Security from SIP and never requests sudo or
changes security settings. An unreadable setting alone does not require a reboot.
The verifier independently checks Apple's signed Mac key policy and the run's
proof; a local check or a user's manual confirmation cannot grant acceptance.

These checks do not enroll a key, download assets, contact the verifier, boot a
VM, or make model calls. File presence is not proof of a usable App Attest key;
VM bytes and exact disk staging are checked at launch. Download access and an
accepted Echo 42 run complete the network and end-to-end verification checks.
The server returns safe summaries, not raw command output, credentials, device
identifiers, or enrollment key contents.

Harnesses lists harnesses registered through `POST /api/harnesses`, with versions
and their matching Mac run profiles under one expandable card.
Registration accepts an absolute local folder, returns a stable ID and dashboard
link, and stores its name, optional development folder and version paths in private manager state.
The same canonical path reuses its ID; supplying a new name updates its label.
Registration checks the manifest, entrypoint, and declared Dockerfile without
building or executing code. Full package and runtime validation still happens
when launching. Editing source does not change this registration ID; a run's
source digest identifies its exact executed contents. To preserve a ready version,
the agent copies clean source to a separate snapshot folder and never edits it
again. Registration tracks references; it does not make the filesystem immutable.
Later versions supply the existing `harness_id` and a new `version` and `path`.
Reusing a version with another path, sharing a path between harnesses, and
registering two versions from the same path are rejected. Old path-only
registrations remain available as v1.

When Docker mode is enabled, Harnesses also lists the workspace's
`harness/<name>/harness.json` entries. Search matches names, paths, profiles,
problems, models and registered IDs. A returned `/#harness-<id>` link opens that
harness directly. Registration works before Mac host configuration and does not
require model credentials. Create run settings separately, using the returned
canonical path as the profile's `harness`, to choose the problem, model, limits
and verification. Profiles remain compatible without registration.
**Use in Workspace** selects a saved configuration. **Prepare attested run**
selects the configuration and opens **Attested Mac run** in Workspace. Review
what gets sent before you start. The creation guide links to the
Mac harness starters and contract, and provides an offline Echo 42 request to
register in `mac-requests/` (or `OPENRSI_MAC_REQUESTS`). New profiles appear on
the next refresh.

Workspace opens with the run form. Choose a harness, a downloaded problem
version, model access, a cost cap and a time limit. Offline harnesses need no
model. Provider choices must match the credentials in the selected profile.
**Fill offline settings** selects Return 42 and its downloaded Echo 42 release.
Review the settings, then choose **Run locally** to start.
**Use in Workspace** on a downloaded problem selects that exact version.
**Harnesses** lists saved harnesses. The Workspace side column shows active runs,
the latest local result, and a link to the public Yukon board.
Open **More** for System, Quickstart, and **Mac verification**.
The theme follows the device appearance until you choose a mode with the moon
and sun button. The workbench remembers your choice.
The dashboard uses the Discover reference palette, with black surfaces in dark
mode, white surfaces in light mode and gray highlights. Headings request PP
Telegraf and body text requests ABC Repro, with system font fallbacks.

**Advanced settings** holds the suggested run name, reasoning effort and
**Run count**. Run count defaults to one. Higher counts require a repeat label.
Those runs share the label. Use a name that describes the condition, such as
**Baseline** or **Smaller context window**.
The cost and time limits apply to each run. Local repeats can run at the same
time. Attested repeats run in sequence and stop after a failure, cancellation,
or unconfirmed attestation.

**Run locally** uses Docker. Open **Attested Mac run** to use the signed Mac
runner. Review what gets sent before clicking **Run and send to OpenRSI**.
Both actions require complete settings. Attested runs also require a verifier
endpoint and local token file. Follow the signed attempt under **Mac verification**.

Open **More → Public rerun guide** for the production CLI flow. The CLI sends
matching local evidence and requests a fresh run on
OpenRSI's machines. The public service lists every hosted attempt and publishes
harness source after screening.

In **Compare harnesses**, choose saved results
for the baseline and the changed harness on one problem version. Repeats from
one local start appear together. The graph shows the scores and a separate row
for attempts without scores. The table shows how many attempts scored, the
median of those scores, and mean model cost when every attempt has settled
usage at reference prices. Open **Compare settings** to see which conditions
match and how many attempts have recorded harness source.

Run history shows each run's outcome, score, spend and time. It starts with
the selected problem version. Use **All problem versions** when you have
runs from other versions. Open **Run history chart** to plot the saved runs by
run order, model spend or time.
Open a run for details, then **Diagnostics** to read or copy its logs.
**Show all details** reveals more metadata. Verification has separate progress,
verifier outcomes, and an attention badge. Finished attempts can be archived
and restored in this browser without deleting run evidence. Run metadata
records the Dungeness version for local runs and the VM image digest for
attested runs. Older records without that metadata show it as unknown.

**Create a harness** opens a two-step dialog: describe the harness, then copy
instructions into a coding app. Next creates a dedicated development folder and
shows it prominently: open that folder as the coding app's project and start a
task there, or `cd` into it before launching a terminal agent. The prompt includes the chosen name, idea and
optional problem version. ECDSA Fail's author requirements apply only when that
problem is selected. Sandbox details are in an expandable section;
Terminal commands are optional. `/#new-harness` opens step one;
`/#harness-help` and `/#sandbox-framework` open the sandbox details.
The copied prompt includes an authenticated Python registration example and asks
the agent to complete local registration automatically after checks pass, without
a separate registration confirmation, then return the saved version and dashboard
link. Coding-app filesystem or network permissions still apply. The dialog observes
registration through normal state polling. **Improve this harness** reopens the
same development folder and produces instructions carrying the stable harness ID,
next version and a new snapshot path. Existing run profiles keep their old paths.

Problems use one list, grouped by problem ID. **Downloaded only** is checked by
default; uncheck it to browse and download other published versions. Every
installed version has a **Downloaded** badge beside its version number, and each
problem summary lists its visible downloaded versions. There is no separate
downloads column. Search combines with the downloaded filter.

**Newest first / Oldest first** orders both problem groups and their
versions by publication order. The publisher appends releases to its catalog and
the host preserves that order; packages currently do not expose publication
timestamps. Version labels are not used as a substitute for publication order.

Each problem expands independently to show its overview, resource links, and
versions. Its expanded state survives refreshes. The ECDSA and Echo 42 reading
guides link to their source documentation; other entries use the catalog
statement and its HTTP(S) links. Old `answer.example` releases, if present, are
grouped under Echo 42 while actions retain their original signed IDs.

Newly discovered releases get a **New** badge. A problem's badge also alerts you
to a new release hidden by the downloaded filter; uncheck the filter to see it.
**Mark as seen** clears that problem's badges. Each downloaded version has an
**Archive** action alongside its badge. Archived downloads appear under the
collapsed **Archived** section in the same list layout, with **Restore** actions.
**Archive all** and **Restore all** apply to a problem's downloads. Restoring one
version keeps its siblings archived. New downloads for a problem archived with
**Archive all** remain archived; archiving individual versions leaves new ones
visible. Archiving changes neither files nor run history.

This browser remembers seen versions, new badges, and archives across reloads;
without browser storage, those preferences last for the current tab. Each page
load starts with downloaded-only filtering and newest-first ordering.

## Package a manager + VM download

From the committed manager revision:

```sh
uv run --extra mac python script/package_manager.py \
  --output local-data/releases/openrsi-manager-with-vm.tar.gz
```

The packager uses `git archive HEAD`, authenticates that revision's pinned
release, downloads and verifies its VM archive and runtime pins, and includes
them under `bundled-runtime/`. It excludes untracked files, working changes,
local workspaces, credentials and the separately distributed Core app. It
refuses to overwrite an existing output. Private source downloads require
authorized GitHub CLI credentials when not already cached.

Distribute the resulting archive as a release asset. Users extract it and run
`openrsi-space-dev/start-manager`. They do not need separate release access to
prepare the included VM. Python dependencies, problem downloads, app enrollment
and later updates still need their normal network access. The compressed VM
stays outside Git history; a normal clone uses first-launch downloading instead.

## Connect the Mac version

### VM updates

**Setup your system** directs users to install **OpenRSI Core (Dev)** from Iru Self Service
at `/Applications/OpenRSICoreDev.app`.
**System updates** contains the setup agent prompt and one VM download/update
action. Failed initial preparation offers **Retry**; configured
Macs offer **Check for updates** or **Update VM**.
The agent prompt checks and reuses the installed app and existing enrollment,
and guides initial host configuration or updates.
**Check setup** lives in the collapsed
**Debug** box at the end of System (`/#system-debug`). Checks use the read-only
`/api/mac/checks` endpoint and show items needing attention and next steps.
Unknown Full Security appears only under **All check results**; an actual failure
still appears in the action list. Checking never starts a download, enrollment, or run.

Initial preparation uses `/api/mac/runtime` on a new setup and updates use
`/api/mac/runtime-update` on a configured Mac, preserving compatibility and idle-run
activation checks. Progress, retryable errors, and completion appear beside the
action. Updates stay usable after installation. Clicking the action uses the same verified update flow,
which reuses matching installed components and installs available updates.
Missing Docker or insufficient disk reported by a setup check requires a
recheck before download. Private sources still require authorized GitHub credentials.

**Debug → Download details** contains the manual commands to download the signed
release's GitHub assets and verify checksums.
Only legacy runtimes require `docker load` for an extractor. The source table
and sign-in help remain available. Download completion does not imply that the
Mac app is connected or enrolled.
The existing `GET/POST /api/mac/runtime` API remains available to local clients
to select and prepare the compatible initial VM in the background. It does not
configure the host or enroll the app.

System updates also explains replacing the Mac app from Iru Self Service.
Current versions continues showing daily update status. File import remains
available through the API. For local clients, updating a configured
Mac uses `POST /api/mac/runtime-update`
with `{}`; `GET` reports progress without starting work. An optional
`{"directory":"/absolute/downloaded/release"}` imports IT-provided files. The
folder needs `mac-runtime-release.json` and its named component archives.
Both endpoints use the same local API token and origin checks as other actions.

Updates verify release metadata, the compatible installed app, host API,
dsmack revision, archive hashes, each VM file and the result extractor. The
worker uses the configured Mac Python environment. It stages a separate VM
directory and switches `assets`/`pins` only when Mac jobs are idle and the
active-run lock is free. Configuration changes during download stop activation.
The app, enrollment, previous VM and existing run evidence remain in place.
Unknown job outcomes need review before activation. An interrupted download can
retry, and a staged update resumes after dashboard restart.

The manager's `runtime-releases/dev.json` carries an Ed25519 publisher signature
and selects a compatible app/VM pair and exact GitHub Release assets.
The manager checks the small `mac-runtime-release.json` asset on Enchantment's
`dev-runtime-channel` GitHub prerelease at startup when due and once daily.
Checks use a detached worker and never download components or activate an update.
The bundled release and channel manifest both require the pinned publisher signature.
Only the exact original sequence-1 release retains its legacy code-pin exception.
`POST {}` to `/api/mac/runtime-check` forces a check; `/api/mac/runtime-update`
GET includes its status, app location/version, release label, and size. Updates
are explicit and an incompatible app produces a notice rather than an update.
A failed network/signature check is shown without discarding the installed runtime.
`POST {}` to `/api/mac/runtime-folder` opens only the configured or downloaded
runtime folder; caller-supplied paths are rejected.

Optional `OPENRSI_RUNTIME_CHANNEL` fetches a release over HTTPS; later metadata
requires an Ed25519 signature from the pinned dev publisher key. Replayed lower
sequences, conflicting sequences, incompatible apps and unlisted predecessor
images are rejected. The signed bundled metadata can also be used for offline import. Signature checks
use the existing `[mac]` dependency in both the manager and Mac worker environments.

VM updates are separate from **Sync problems**. A download signature does not
approve an image on the verifier. Future image approval and channel publication
are release steps, described in Enchantment's
[runtime update guide](https://github.com/Layr-Labs/enchantment/blob/c95cbea4e603c8b22ff811d2bec12c1d66704001/docs/runtime-updates.md).
The prior config is saved under `runtime-updates/previous-config.json`; retained
VM versions allow manual rollback without touching the app or enrollment.

### Host configuration

Use the same version-1 Enchantment host configuration as `openrsi-space mac`.
Its configuration points to the existing downloaded VM, selected runner, publisher,
and Python environment. This dashboard does not rebuild, sign or enroll a runner.
If configuration already exists, point to it directly:

```sh
export OPENRSI_MAC_CONFIG=/absolute/client-state/mac/config.json
export OPENRSI_MAC_REQUESTS=/absolute/private/mac-requests
python3 /path/to/tools/local-dashboard/server.py --mac-only --open
```

For first-time host configuration, use the existing CLI:

```sh
openrsi-space --state /absolute/client-state mac configure \
  --enchantment /absolute/enchantment-checkout \
  --assets /absolute/downloaded-vm \
  --problem-source /absolute/problem-source.json \
  --python /absolute/python-environment/bin/python
```

Place your existing `openrsi-space mac run --request` JSON files in
`OPENRSI_MAC_REQUESTS` (one file per saved run profile). Use absolute paths for the
harness and credential-file references. The browser previews problem, model,
cost/time limits, offline mode and whether verifier acceptance is requested.
Credential files stay with the host; their contents are never loaded by the
dashboard or returned to the browser.

- **Sync problems** verifies the publisher's signed catalog without Mac setup.
- **Download** checks the signed package size and digest.
- **Run locally** uses Docker independently of the profile's attestation settings.
  **Run and send to OpenRSI** uses the Mac host and opens **Verification** after launch.
  Only attested runs require Mac app/VM compatibility and verifier credentials.
  Hosts advertising
  `concurrent-runs-v1` allow independent runs and submissions together, reserving
  combined RAM, CPU and disk capacity instead of imposing a fixed VM count.
  Each run has its own recovery/cancellation lock; runtime configuration changes
  wait for all runs to finish. Older hosts retain their serialized behavior.
- **Cancel** targets the exact Docker or Mac run ID.
- **History** includes runs created through the CLI. Final evaluation and best
  research evaluation remain separate from verifier acceptance. A locally
  evaluated score is never labeled accepted merely because execution completed.
- Mac operations run as durable background jobs. An unconfirmed verifier
  response retains the evaluation and reports the failed acceptance separately.
  Active or unreviewed unknown jobs block new dashboard Mac work. Inspect the
  saved run before acknowledging an unknown outcome.
- **Verification** retains requested attempts, including failures before VM
  startup and unknown job outcomes. Live records show execution phase, elapsed
  time, evaluation and model spend; verifier acceptance remains separate.
  Runs launched through the CLI appear here when their saved challenge or
  verification status establishes attestation intent. Legacy failures with
  no such evidence cannot be classified as attested. Job intent survives
  profile changes and dashboard restarts.

## Configuration (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `OPENRSI_WORKSPACE` | `<client-repository>/local-data` | Automatically created local data directory. Independent of the current directory. |
| `OPENRSI_DASH_STATE` | `$OPENRSI_WORKSPACE/dashboard-state` | Queue and settings JSON. Reuses `.dashboard-state` if already present. |
| `OPENRSI_DASH_ACCESS_DIR` | `$OPENRSI_DASH_STATE/access` | Private provider access files. For model-enabled Docker runs, use a directory local Docker can mount. Keep it outside synced folders and evidence you share. |
| `OPENRSI_NEW_CLIENT` | `openrsi-space` on `PATH` | Client used for multi-model and non-default launches. It must be a venv install (`bin/openrsi-space` next to `bin/python`), because the model list is read from its pricing schedule. |
| `CLAUDE_KEYCHAIN_ITEM` | `Claude Code-credentials` | Keychain item of the Claude Code login. A non-default `CLAUDE_CONFIG_DIR` uses a suffixed name (`Claude Code-credentials-<hash>`). |
| `OPENRSI_MAC_CONFIG` | `$OPENRSI_DASH_STATE/mac-config.json` | Version-1 Mac host configuration. Existing `.openrsi/mac/config.json` and `state/mac/config.json` are also discovered. |
| `OPENRSI_MAC_REQUESTS` | `$OPENRSI_WORKSPACE/mac-requests` | Saved Mac run-request JSON profiles; keep private. |

Credentials:
- The dashboard reads the access token only to stage it into a 0600 file per launch (`--provider-access-file`) and to show the minutes until it expires.
- It never prints the token or sends it anywhere else.

## What it does

- **History:** every run under `.openrsi*/local/*`.
  - Scores come from each run's evaluator events; spend is normalized model USD.
  - A run's group is the `runlogs/<group>/` folder of its log. Older one-off runs are grouped by harness.
- **In progress:** live `openrsi-space local run` processes, including ones started outside the dashboard.
  - Discovery is restricted to this workspace's logs. Stop requires a matching saved run in this workspace and sends Ctrl-C to that client.
- **Launch queue:**
  - A queued run starts when fewer than *max concurrent* runs are active and the subscription token will outlive the run (its time limit + 10 min). A running gateway keeps the token it started with.
  - Logs go to `runlogs/<group>/run-NN.log`.
  - A failed launch or nonzero client exit pauses the queue and saves the error.
    Completion follows the saved exit outcome, independent of duration; scores
    and evaluation status remain in run history.
  - Runs and their outcome-writing workers have their own session, so restarting
    the server does not stop them. A missing outcome becomes **unknown**, pauses
    the queue and is never automatically retried or called successful.
  - After inspecting failures/unknowns, acknowledge them and explicitly resume
    the queue. The original outcome and logs are retained.
- **Harness list:** configured Mac profiles and, with Docker enabled, every
  `harness/<name>/harness.json`. New entries appear automatically.

### Choosing models per launch

- **Pickers:** the launch form shows a model and an effort picker for each role the harness declares in `launch-options.json`. Without that file, a harness has one role.
- **Defaults:** taken from the harness's `evaluation.json` if it has one, otherwise Opus 5.5 / high.
- **Model choices:** the claude-subscription models priced by the client.
- **Same model in two roles:** it is declared once, and both roles must use the same effort (the platform fixes one effort per model).
- **How launches run:**
  - A single default-model run of a harness without `evaluation.json` uses `openrsi-space` on `PATH`.
  - Any other choice runs from a per-launch copy in `.launch-staging/<queue id>/` with a generated `evaluation.json`, using `OPENRSI_NEW_CLIENT` with `--local-only`.
  - `evaluation.json` is excluded from the harness version, so the harness id and version stay the same.

### Pausing runs (going offline)

- **Which runs can pause:** runs of harnesses that ship `pause.py` and `pause.json`, judged from the snapshot each run was built from. Other harnesses cannot pause, and going offline ends those runs.
- **Launching:** pausable runs start with a runtime limit of (time limit + allowance) and enforce the time limit as active time.
- **Per run:** Pause and Resume buttons. The card shows "pausing… (n in flight)", then "paused: safe to disconnect · resume by HH:MM".
- **Pause all runs** (header) pauses every pausable run and the queue.
- **Resume-by time:** the earlier of (token expiry − remaining active time − 5 min) and (runtime limit − remaining active time).

### Stock coding harnesses

The manager supplies Codex Stock and Claude Code Stock as versioned source
folders under `harness/`. Version v2 lets the Dungeness adapter own retries and
makes each CLI wait beyond the research deadline for buffered responses.
The run supervisor still enforces the research deadline. Missing accounting or
an interrupted response does not authorize another generation.

Existing v1 folders, user edits and saved runs are preserved. Choose v2 for new
runs; updating the manager does not rewrite a previously registered harness.
The [offline CLI regression probe](../../tests/stock_cli_timeout_probe.md)
tests delayed replies, client timeouts and gateway recovery with the packaged CLIs.

## API (localhost)

### Yukon sign-in

Use **Sign in to Yukon** in the workbench on the Mac. Choose **Copy**,
then **Continue on Yukon**. Paste the code, select **Continue**, and review the
request. Choose **Continue with GitHub** and return to the workbench. The header
shows the connected username after approval. Local runs are available without
signing in. Manage the account from the Mac running the workbench.

The manager uses the [Yukon CLI device flow](https://github.com/Layr-Labs/yukon/blob/5c5589cb0e3a0caba0a806e5efdac308b78e6ad4/apps/cli/src/core/auth.ts#L74),
checks the resulting account, and stores its session under `dashboard-state/yukon-account/` with
private permissions. Access and refresh tokens never appear in browser responses.
New attested runs use an account-specific token file; refreshing that file keeps
retained submissions usable. Submitting under another account is rejected.
**Disconnect from this workbench** removes its local session.

The development defaults are `https://api-dev.yukon.org` for Yukon and
`https://3.21.93.126` for the verifier. The development approval page may require
Vercel access in the browser. Operators may set
`OPENRSI_YUKON_API_URL` and `OPENRSI_EVALUATOR_URL` to a matching trusted HTTPS
pair. Custom verifier profiles keep their existing credential configuration.
Login is currently required before an attested run's server challenge, as well
as for submission; it is not deferred to the submit button.

### Local endpoints

Every `/api/` request needs `Authorization: Bearer <api-token>`. Use the exact
`127.0.0.1:<port>` host. Foreign browser origins are rejected. POST bodies must
be JSON objects with `Content-Type: application/json`, at most 64 KiB.
No CORS access is granted.

- `POST /api/harness-workspaces`: `{name, request_id}` creates an empty development
  folder, returning `{path, ready_path}`. `request_id` is 32 lowercase hex characters;
  retry the same body to reuse the folder. Does not register, build or run a harness.
- `GET /api/harnesses`: `{items: [{id, name, path, workspace_path?, versions, created_at, updated_at?}]}`
  `path` is the latest snapshot; `versions` contains `{version, path, created_at}`.
- `POST /api/harnesses`: `{name, path, version?, harness_id?, workspace_path?}` registers a Mac harness version.
  Returns HTTP 201 for a new harness, or 200 for an existing harness:
  `{harness_id, harness, registered_version, created, dashboard_url}`. Repeating the same request is
  safe after a lost response. The same path with a new name renames the registration.
  For later versions, supply the returned `harness_id`, an increasing `version`
  (`v2`, `v3`, ...) and a different clean snapshot path. Omitted versions reuse an
  existing path's version or select the next number. `workspace_path` associates
  the existing development folder, which also lets a first-registration retry
  recover its harness identity. An explicit unknown `harness_id` is rejected.
  The ID is a local registration ID, not a source digest or remote publication ID.
  Unknown fields, relative paths, missing folders, invalid manifests, and
  Dockerfiles outside the harness are rejected with HTTP 400. Authentication
  and browser-origin rules above apply. There is no archive upload or execution.
  `harness.json` must be a regular file of at most 64 KiB, declare `kind: "harness"`,
  `execution.interface: "openrsi-exec-v1"`, a nonempty `entrypoint` array, and a
  relative `dockerfile` pointing to a regular file of at most 1 MiB in the folder.
- `GET /api/state`
- `POST /api/yukon/login`: `{}` starts or reuses a pending device sign-in.
  `/api/state.yukon` reports only public account/approval status.
- `POST /api/yukon/disconnect`: `{}` clears this manager's local session.
  Account changes are blocked during active or unreviewed unknown Mac jobs.
- `POST /api/launch`: `{request_id, harness, budget, minutes, effort, group, count, front, models: [{name, effort}]}`
- `POST /api/cancel`: `{id}`
- `POST /api/move`: `{id, to}`, where `to` is `up`, `down`, `top`, `bottom` or an index.
- `POST /api/pause`: `{id, action: "pause" | "run"}`
- `POST /api/pause_all`: `{action: "pause" | "run"}`
- `POST /api/stop`: `{pid}`
- `POST /api/settings`: `{max_concurrent (1-4), paused}`
- `POST /api/clear_failures`
- `GET /api/mac/state`
- `GET /api/mac/checks`: on-demand, authenticated read-only Quickstart checks.
  Returns `{checked_at, checks: [{id, label, status, detail, help_url}], scope}`;
  `status` is `pass`, `fail`, or `manual`. A concurrent check returns HTTP 429.
- `POST /api/mac/sync`: `{request_id}`
- `POST /api/mac/pull`: `{request_id, problem, release}`
- `POST /api/mac/launch`: `{request_id, profile, run_mode}` (profile is the filename
  without `.json`; `run_mode` is `local` or `attested`). Omitting the mode preserves
  the saved profile's behavior for older callers.
- `POST /api/mac/cancel`: `{id}` (Mac run ID)
- `POST /api/mac/review`: `{id}` (inactive unknown dashboard job ID)

Generate one stable `request_id` per intended launch or Mac sync/download.
Reuse that ID and the identical body after a timeout or lost response; the server
returns the existing job rather than starting another. A different body with
the same ID is rejected. Mac async operations return HTTP 202 and a job ID;
poll `/api/mac/state` for the result. Job completion is distinct from verifier
acceptance. Job metadata and outcomes live in the dashboard state directory.

### Register from a coding agent

Build the harness with any editor or coding agent, then register its local folder.
Read the dashboard token directly from its private state file rather than
printing it or embedding it in source. For the default port:

```python
import json
from pathlib import Path
from urllib.request import Request, urlopen

token = Path("/absolute/manager-workspace/.dashboard-state/api-token").read_text().strip()
request = Request(
    "http://127.0.0.1:8765/api/harnesses",
    data=json.dumps({"name": "My harness", "path": "/absolute/path/to/my-harness/v1",
                     "version": "v1", "workspace_path": "/absolute/development/my-harness"}).encode(),
    headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    method="POST",
)
with urlopen(request, timeout=15) as response:
    registered = json.load(response)
print(registered["harness_id"], registered["registered_version"], registered["dashboard_url"])
```

Use `$OPENRSI_DASH_STATE/api-token` if the state location was overridden.
The Harnesses page provides a **Create a harness** button. The resulting
flow creates a workspace under `harness-dev/<name>-<request_id>/`. Open it as the
coding app project before pasting the prompt. The agent creates a ready snapshot
under `harness/<name>-<request_id>/v1/`, registers it, and adds run settings.
For each iteration, keep the same development folder and harness ID, copy to
`v2/` (then `v3/`, etc.) and call the same registration endpoint. New run profiles
use `registered_version.path`; existing profiles retain their original versions.
The prompt contains actual workspace paths, sandbox limits and gateway recovery.

The optional Finder action uses authenticated `POST /api/workspace/folder` with
an empty body for the configured workspace, or `{path}` for a directory inside
its development root. Other paths are rejected. Copy folder path and optional Terminal instructions are also
available in the dialog.

Registration
only records a local reference: it does not copy source, launch research, create
proof, or publish to the remote platform. Saved registrations survive restarts.
If a folder moves, register its new path; an old registration never silently
switches to different source. Run profiles are still saved separately in
`OPENRSI_MAC_REQUESTS` and are selected by `/api/mac/launch`.

## GPT models

The general-purpose GPT catalog was audited on 2026-11-18 against the official
model pages. It includes all ten published IDs in the 5.6–6.2 families:

- GPT-6.2 Astra and Sol
- GPT-6.1 Sol and Terra
- GPT-6 Astra, Sol and Luna
- GPT-5.6 Sol, Terra and Luna

Both OpenAI API and ChatGPT subscription profiles use the same model IDs.
Upstream account entitlement still applies. The Mac run-input contract offers
`low`, `medium`, `high`, `xhigh` and `max` reasoning; `None` in Model access means
an offline run, not an upstream reasoning mode.

GPT-6.1 Terra, GPT-6 Luna, GPT-5.6 Terra and GPT-5.6 Luna require the VM feature
`gpt-catalog-20261118-v2`. The selector and host reject launches on older images
before execution. Existing GPT-6.2 choices remain available on
`model-catalog-20261118` images. A dropdown entry alone does not install gateway
pricing. These catalog changes require a VM update, not a Core app update.

## Checks

Use `make check-workbench` for the existing suite and browser fixtures. Use
`make check-workbench-docker` for the isolated offline Echo 42 run, repeat
recovery, and Docker failure check. See the
[workbench verification skill](../../.agents/skills/verify-openrsi-workbench/SKILL.md)
for prerequisites and the feature map.

```sh
python3 -m unittest discover -s tests -p 'test_dashboard*.py' -v
node tools/local-dashboard/test-checks.cjs
node tools/local-dashboard/test-harnesses.cjs
node tools/local-dashboard/test-attested.cjs
node tools/local-dashboard/test-problems.cjs
```

These use temporary workspaces, fake HTTP requests, and a fake version-1 Mac host.
They do not read Keychain credentials, boot a VM or launch model work.
# Local problem drafts

**Problems** lists published problems. The final **Create problem** tab contains
**Import a problem**, persistent drafts, **Register locally** and optional harness tests. **Import problem**
saves a persistent manager project; the coding agent attaches source and check
reports through the authoring CLI without browser access. Browser-only briefs
migrate without deleting their original copy until the manager saves them.

Each draft shows **Develop locally → Publish remotely**.
“You are here” names the current step. Every milestone uses the same markers:
green check for done, blue dot for in progress, and empty circle for not started,
with a matching status annotation. Development includes registering, testing and
iterating on the same local folder. Current passing local checks advance to
GitHub review; source changes return to development.
The `#problem-local-registration` box lists all registered revisions grouped by
active problem, with registration dates and source hashes. Archived projects are
hidden from the page; their source and registration records are preserved.
These are registration records, not retained copies of each historical source.
**Register an update** opens a **How to register** dialog offering
**Ask your agent to register** with
copyable, previewable instructions bound to the selected draft ID, followed by
a collapsed **Register manually** form. Registering an updated folder records a
new revision through `POST /api/problem-projects` using the same project ID.
It does not run checks, create another draft, or publish anything.
Remote publication links to GitHub review and stays unconfirmed because the
manager does not track that status.
Draft cards show evaluator checks and harness test results. Full reports,
runtime details and publication review notes remain available to the authoring
tools and agent handoff.

The stable source workspace is `<manager workspace>/openrsi-problems/`
(`local-data/openrsi-problems/` by default). The Create problem tab displays its
absolute path and provides **Copy folder path**. The coding agent clones the
canonical repository there on first use and develops each problem under
`problems/<problem-id>/`. Open the checkout as the coding-app project, or start a
terminal agent from it. The manager does not clone it merely by showing the page.
Existing drafts keep their registered source folders, displayed on their cards
and used verbatim in resume instructions. Changing `--problem-tools` changes the
checker checkout, not this source workspace.

Configure the authoring checkout at startup:

```sh
uv run --extra mac python tools/local-dashboard/server.py --mac-only --port 8000 \
  --problem-tools /absolute/path/to/openrsi-problems --no-runtime-setup --background
```

The checkout needs `script/problem.py check`, `register`, and `run-draft`.
`OPENRSI_PROBLEM_TOOLS` is equivalent. The default is
`local-data/openrsi-problems` under the manager workspace. No additional repository
is cloned automatically by saving a draft.

From the authoring checkout, use `script/problem.py register SOURCE --manager
http://127.0.0.1:8000 --project-id ID` followed by `script/problem.py check SOURCE
--runtime docker --local-only --manager http://127.0.0.1:8000 --project-id ID`. See its
`docs/manager-drafts.md` for the API and interrupted-connection recovery.

The coding agent iterates on the same source folder and project ID and submits
updated check reports; creators do not need to repeat the import or use the UI
after each edit. The tab shows progress and any remaining action.

**Try a harness** lists registered versions and runs immediately from source.
It builds Docker images directly without publication export limits. A check
failure does not prevent experimentation. Source changes require registering
an update; every run records its registered version and captured source hash.
These local runs require no Mac app, VM installation, enrollment or platform login.
The trusted evaluator grades the saved candidate after the harness stops;
interactive evaluation and remote submission are not part of this draft path.
Progress phases, bounded logs and scores are available in the run card.
Invalid candidates complete evaluation; scorer failures retain the candidate
and diagnostics. Polling preserves controls, selection and expanded logs.

`--background` keeps the manager alive after its launching terminal exits.
Startup prints the URL only after the child server binds and writes its identity.
Logs are saved in `dashboard-state/server.log`; duplicate owners fail explicitly
without stopping the existing server. Detached runs survive manager restarts.

`POST /api/problem-project-run` accepts `project_id`, stable `request_id`,
optional `harness_path`, `max_elapsed_ms`, `access`, `model` and `max_cost_microusd`.
The default is `access: "none"` and zero model budget. **Model calls** offers
existing local Codex authentication or saved OpenAI/Anthropic credential profiles.
The backend checks the selected family and effort, stages only the access
credential into the separate Dungeness gateway, and keeps the harness on an
internal Docker network. Credentials and direct Internet access stay out of the
harness. It uses the gateway's existing request policy and records settled usage. It starts a detached local job and
retains its result and logs.

To test this path without paid model calls, run:

```sh
python tools/local-dashboard/check-draft-gateway.py \
  --problem-tools /absolute/path/to/openrsi-problems \
  --dungeness /absolute/path/to/dungeness
```

This uses the real gateway with a local fixture provider, checks network and
credential isolation, and grades the resulting candidate with the evaluator.

Incomplete drafts, unsupported execution capabilities and publication-only
verification gaps remain visible. Archiving a draft preserves source and history.

If the coding agent cannot access localhost, it can use `register` and `check`
with `--handoff /absolute/path/outside-source/problem-handoff.json`. An agent
with localhost access can submit that JSON to `POST /api/problem-project-import`
using the CLI's authenticated Manager client. Importing records the source and
reports without starting execution. Checks run through
the agent's authoring CLI; there is no dashboard check button. If Docker access
is blocked, preserve the handoff and resolve access through the coding app's
normal approval flow before resuming.

Each draft has a **Next** instruction. An inaccessible Docker socket is shown as
a blocked check before evaluation, with raw diagnostics kept in the report.
**Continue with your agent** refreshes the saved check and harness-test results
and opens instructions with the same project ID, source path, reports, next action
and dashboard link. Use it for both fixing failures and continuing successful
drafts. If refreshing fails, it explicitly labels the last loaded context.
Permission requests use the coding app's normal approval mechanism; a denial
must not be bypassed.

Agents should verify `GET /api/problem-projects` on the running server before
promising dashboard actions (`api_version: 1`). A 404 means the process is too old
even if a different checkout contains the controls. Restart with the existing
workspace/state and the updated source; preserve ongoing jobs.

The **Local checks passed** milestone uses `local_complete: true`
in the project API. It requires a passing report for the current source and
compatible offline runtime, passing recorded checks, and at least two identical
reference-harness results with a valid finite nonnegative score. A saved brief,
unit tests alone, an old-source report or an ungraded reference run cannot finish
the workflow. Further harness experiments are optional. Publication gaps remain
visible separately; passing local checks is not Mac qualification or publication.

Draft cards report evaluator checks, harness tests, runtime compatibility and
publication separately. Expand the results to see individual fixture outcomes,
reference attempts, additional harness scores, failures and recorded resources.
Each report identifies current, previous or unconfirmed source. A matched runtime
requirement is not proof of completed execution. The draft API does not track
remote review or publication, so the UI explicitly marks that status untracked.
Research usefulness is a decision for the setter and reviewers, not a platform gate.
