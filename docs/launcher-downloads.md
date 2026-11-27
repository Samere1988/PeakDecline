# PeakDecline Games Client downloads

## Current access — 15 November 2026

The user requested opening client downloads to everyone and clarified that this
means **all signed-in PeakDecline users**, not anonymous visitors. The homepage
card is now **PeakDecline Games Client**, visible to visitors and members. It
links to the existing `/launcher-preview/` URL; anonymous requests still go to
sign-in and return to the page afterward. The page retains only its two platform
buttons, Windows 11/10 and Linux.

Active signed-in accounts may download the current Windows and Linux clients,
including HEAD and resumed range requests. Inactive and signed-out accounts are
rejected. Server Dashboard/Uptime Kuma links and authorization remain owner-only.
The retired `update-controls.json` repair installer also retains its owner-only
boundary. Updater catalog/object endpoints still require their separate bearer
credential. The user was informed that the downloadable installers include this
private game-download credential and chose access for all signed-in users.
No installer, game package, updater feed or website account record was changed.

All 30 download/updater tests pass. Production-app test-client checks also passed
with the current artifacts and existing owner/member accounts, including exact
range bytes, anonymous redirects and unchanged monitoring/updater authorization.
A test-fixture expectation was corrected to the monitoring routes' existing 403
response; access remained denied. Evidence is in the harness directory
`build/games-client-download-access/`. The owner restarted the service on
15 November 2026 at 00:04 Toronto time. Live HTTPS verification passed: the renamed
homepage card is visible, both active member and owner accounts can open the
page and download exact byte ranges from both platform installers, and anonymous
requests redirect to sign-in. Monitoring remains owner-only and updater catalogs
still require the separate bearer credential. The service is active/running.
The receipt is `build/games-client-download-access/live-verification.json` in the
harness. No installer or game-package content changed.

The following sections preserve the earlier owner-only release history.

The owner requested a private download containing the launcher and all current game data, and
selected a first preview with the three available Windows game executables. This is a personal
test transfer, not a public game download. Original data stays outside source control.

`/launcher-preview/` and `/launcher-preview/download/<release-id>` both use the existing monitoring
owner check: authenticated, active, matching immutable owner ID and username. Other accounts get
404; anonymous requests go to sign-in. The home-page Windows Launcher card is owner-only.
Signing in from this page returns to the preview through the login destination allowlist.

Artifacts live under `instance/launcher-downloads`, outside static routing. `release.json` selects
one fixed basename, byte count and SHA-256. The server rejects malformed metadata, missing or
truncated files and symlinks. All responses disable caching and indexing. File responses support
HEAD and HTTP ranges with authorization on every request, including resumed downloads.

## Preview 2, 21 October 2026

- Installer: `peakdecline-setup-20261021-2.exe`, 1,499,308,628 bytes.
- SHA-256: `196ba0e4005e57a5f56da7cf6a3655c5e171d94ac77f4f6c329e27352af13284`.
- Playable Windows builds: A Link to the Past, Sonic 1 (2013), Sonic 2 (2013).
- Data also included for Diablo, Perfect Dark, Driver 2, Colin McRae Rally 2, Super Mario 64,
  Ocarina of Time, F-Zero X and Mario Kart 64. Their Windows executables are pending.
- ES-DE 3.5.0 portable, collection theme, launcher, DLLs, notices and instructions included.
- Open the EXE, click Install, then Finish. It chooses a short per-user path automatically,
  unpacks the collection and adds desktop and Start-menu shortcuts. No administrator access is
  normally needed. Reinstall and uninstall retain personal saves/settings.
- No server account database, cookies, credentials, personal saves, settings or run logs included.

The portable payload packager is `../peakdecline-harness/tools/package_windows_preview.py`. Its explicit
`--include-game-data` option implements this user's private-bundle request. Packaging inputs and
build outputs stay in that repository's ignored `build/` directory. The ZIP includes a per-file
SHA-256 inventory. All 3,677 bundled file hashes were checked after compression and extraction.
`tools/build_windows_installer.py` in the harness verifies that payload and compiles the installer
with official Inno Setup 7.1.0. See `installer/windows/README.md` there for build instructions.
The original ZIP is retained privately as a rollback artifact.

## Validation and activation

Eleven focused download tests pass, including EXE download instructions, content type and rejection
of executable script extensions. The earlier ZIP release also passed five existing profile tests
and production-app owner/other-account, HEAD and range checks. Windows checks are recorded in the harness
at `docs/windows-development.md`. Windows hardware/controller qualification is still pending.

The final installer passed fresh installation, all payload hashes, shortcut launch, repair,
reinstall preservation and uninstall preservation under an isolated Wine prefix. The published
private EXE copy was SHA-256 verified before replacing metadata atomically. A production-app test
client confirmed the installer page and checksum, actual EXE HEAD and byte-range responses,
anonymous redirection and denial for another real account. The EXE handler is active: the service was restarted on 21 October at 12:34 Toronto time.
This release changes only artifact metadata, so another service restart is unnecessary. Sign in as
the owner and open `https://peakdecline.com/launcher-preview/`. The prior EXE and ZIP remain in the
private directory for rollback.

Preview 2 launches games directly, starts the three Windows games fullscreen even with old
windowed settings, and returns directly to ES-DE on game exit. Windows launcher/game executables
use the GUI subsystem, avoiding console windows. A separate Controller setup system exposes
per-game bindings without interrupting normal launches. The library/theme clearly names each
section. Installing the new EXE over Preview 1 keeps the same desktop shortcut and personal files.

For another release, build to a fresh directory, verify its file inventory, copy the artifact to a
temporary filename under `instance/launcher-downloads`, verify its SHA-256, rename it to its final
name, and replace `release.json` atomically last. Metadata is read per request; later artifact
updates do not require another service restart. Never place these private bundles in `static/`.


Preview 2's upgrade regression passed, including the existing desktop shortcut, both ES-DE sections,
all payload hashes (with exact preservation checks for existing personal files), saved Sonic
records, native settings and a frontend volume preference. The upgraded uninstaller preserves
personal files. The staged EXE matched its SHA-256 before metadata activation. Production-app
checks confirmed the new owner page, actual EXE HEAD and byte-range responses, and access denial
for anonymous/other accounts. No service restart was needed for this metadata-only release.

## Preview 3: updater enabled, 21 October 2026

The current private download is `peakdecline-setup-20261021-3.exe`, 1,509,420,600 bytes,
SHA-256 `b325f19fc02a23b12c9b6c93af9f36da3a6fa95d1c8ee32826a190a821372f48`.
Install once over Preview 2 to replace the shortcut with the updater-enabled entry
point. The three playable Windows games and all eleven data sets are retained.

The desktop shortcut checks for signed updates in the background, downloads changed
files, and offers installation/restart after exiting ES-DE. Saves, records, controller
settings and personal ES-DE state are excluded. Recovery journals restore failed or
interrupted installations. The stable runtime and trust anchor require an installer
replacement if they change; ordinary program/game/data updates use the new channel.

`app/launcher_updates.py` exposes `/launcher-updates/latest` and content-addressed
objects only to the dedicated client bearer credential. This is separate from browser
owner authorization; the private installer includes that credential, not the account
password/cookies. The server stores its hash under `instance/launcher-updates`, mode
700 for the directory and 600 for private files. Signing keys remain outside this
repository. Never serve the update directory under `static/`.

The owner restarted the website at **14:39:15 Toronto time**. Live authenticated
manifest access returns 200, anonymous access returns 404, and the bundled Windows
runtime verified a production signature and downloaded/hash-checked a real program
object over HTTPS. Subsequent releases activate by atomically changing `latest.json`
and need no restart. Publication instructions are in the harness's
`docs/windows-updates.md`; the next update sequence is 4.

Seventeen website tests pass. Production-app checks verified the owner download
page, the real EXE HEAD/range responses, other-account denial, signed feed and object
authorization. The installer upgrade/desktop startup/settings preservation/uninstall
regression passed under Wine. Full physical Windows qualification remains pending.
Preview 2 metadata and its EXE remain private for rollback.

## Preview 4 manual download, 25 October 2026

The active owner-only download is `peakdecline-setup-20261025-4.exe` (version 0.4.0),
**2,775,610,743 bytes**, SHA-256
`ce8a040354da9f09225898e8a455a3ba1ba601a77fa3b58c34e925c205ad7e02`.
It includes all fourteen Windows development ports, the custom frontend, controller profiles,
save management and the previously authorized private game-data transfer.

The corrected package includes the ES-DE portable-home marker. Fresh installation, desktop
shortcut startup, repair, Preview 3 upgrade, and uninstall/personal-file preservation passed
under Wine. Publication copied and hashed the EXE before atomically replacing `release.json`.
Live authenticated HTTPS checks verified the page's fourteen Windows entries, checksum,
installer HEAD and exact byte-range content; anonymous page/download requests require sign-in.
The 17 download/update regression tests also passed. No service restart was needed.

The automatic-update feed remains at sequence 3. The new installer's signed seed uses sequence 5;
the rejected unpublished first candidate reserved sequence 4. Sequence 5 is staged, not activated.
Future content must use a fresh sequence of at least 6. Preview 3's EXE and
`release-installer-20261021-3.json` are retained privately for rollback. This changes downloadable
artifacts only; it does not deploy the online backend or relay. The harness's
`docs/windows-updates.md` records the exact package and test-log paths.


### Automatic Preview 4 rollout — 26 October 2026

The signed update feed now serves sequence 7 to clients sending
`X-PeakDecline-Updater: 2`; older clients receive compatibility sequence 6.
Keep `instance/launcher-updates/compatibility.json` and its objects available for
returning users. Future releases advance `latest.json` without replacing that bridge.
The owner-only manual installer is unchanged and already includes the updater.
Both installed Preview 3 and Preview 4 passed full Windows/Wine 6 -> 7 migration
checks with rollback, startup and personal-state preservation. Live HTTPS checks
verified authentication, both signed manifests and object integrity.

Service cleanup is complete: the owner restored `peakdecline.service`; verification
confirmed it active/running, with the recovery unit inactive/dead. Both signed feeds,
object integrity and anonymous rejection passed live checks again.

Incident history: the system service denied restart without admin authentication,
and SIGHUP stopped it rather than triggering restart. The site was temporarily restored
under the supervised user service `peakdecline-recovery.service`, using the same
production command/environment and Restart=on-failure. From Samer's session, obtain
admin authentication first (`sudo -v`), then stop the user recovery unit and start
`sudo systemctl start peakdecline.service`. Restart the recovery unit if that fails.
The original system service remains boot-enabled, and user lingering is enabled.

## Two-platform download page — 14 November 2026

The requested page contains only two download controls, labelled **Windows 11/10**
and **Linux**, on the existing website gradient. Descriptions, game lists, setup
instructions, checksums and account navigation are removed from this page. The
homepage shortcut is now labelled **Launcher**. Controls retain visible keyboard
focus and stack on narrow viewports. Missing or invalid artifacts produce disabled
platform buttons; they never become links to unverified paths.

The Windows button keeps the published Alpha 1.0.5 installer. The Linux button uses
`instance/launcher-downloads/linux-release.json` and the verified
`peakdecline-alpha-1-0-5-linux.tar.gz` (159,019,685 bytes, SHA-256
`bedcc51508d900ec11cf4d3145b0abf8bde8a024a7addebf3ff6fabf4894f072`).
This is a manual Linux archive download, not a new automatic Linux update channel.
The existing owner-only authentication, no-store responses, attachment delivery,
range support, stale-release rejection and legacy update-controls endpoint remain.

All 18 download tests and 11 updater tests pass. Coverage now includes exactly two
visible labels and links across existing Windows package formats, Linux full/HEAD/
range downloads, authorization on resume, missing/truncated/symlinked Linux files,
and path traversal. Browser preview and keyboard focus were checked; evidence and
before-change backups are in the harness `build/launcher-download-page/` directory.
Scoped whitespace checking passes; unrelated pre-existing site changes were not
modified. No launcher binary, game package, schema or updater feed changed.

The Linux artifact and private metadata are staged. A normal service restart was
attempted but sudo requires interactive authentication. The owner must run
`sudo systemctl restart peakdecline.service`; afterward, run the prepared live
verification to check both complete file hashes, byte ranges, page labels and
anonymous denial. Do not claim the live Linux route is verified before that step.

The owner restarted the service, and live verification passed on 14 November 2026.
The authenticated page contains exactly **Windows 11/10** and **Linux**, each linked
to the correct release. Both complete HTTPS downloads match their published sizes
and SHA-256 hashes; HEAD and byte-range requests pass. Anonymous page/download
requests redirect to sign-in, and the service is active. Evidence:
`build/launcher-download-page/live-verification.json` and `live-verification.log`
in the harness. This publishes the Linux manual download only; no Linux automatic
update feed was enabled.
