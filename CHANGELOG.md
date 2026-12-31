# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versioning: [SemVer](https://semver.org/).

## [Unreleased]
- `scripts/install-sayl.sh` needs only `curl`, not the GitHub CLI and a login.

## [1.1.0] - 2026-12-30
- Security: an archive could leave a link outside its folder while Sayl unpacked it, although it was refused. Unpacking is new since 1.0.0.
- Security: when a site redirected a download to another host, aria2 sent the site's cookies and typed logins there too. They now stay with their site. Logins saved in Settings always did.
- Updated packages with known vulnerabilities. `docs/SECURITY_REVIEW.md` lists what was checked and what is left.
- Settings → Downloads has the download folder, how many downloads run at once, and how often to try again. Before, only `config.toml` did.
- Browser capture also works in Firefox profiles in `~/.config/mozilla/firefox`, where new ones are since Firefox 147.
- An introduction on the first start shows three ways to send downloads to Sayl: copying a link (on), the browser's Download button (off until you agree to the certificate), and an Android phone. Settings → About shows it again.
- Easier to use without a mouse or with a screen reader: downloads in the list can be reached with the keyboard, the focus is clearly marked, progress bars have names, and text has enough contrast. `ui_check.py` tests every screen with axe (WCAG 2 AA).
- Fixed: in Arabic, Latin names started at the wrong side of lists, and the other way round in English.
- `docs/TROUBLESHOOTING.md`, starting with certificate errors in terminal programs and `sayl doctor --fix`.
- Other programs on the computer, such as a dashboard, can use Sayl with a token of their own: one that may only read, or one that may also add, pause and resume downloads. They see names, progress and speeds, but no links, folders or settings. Make and revoke tokens in Settings, or with `sayl token`. The endpoints and events are in `docs/API.md`.
- The local API refuses requests that reach it under another host name, checks links, headers and limits before it uses them, and accepts only settings it knows. It no longer serves its own documentation pages, which answered without a token.
- Mirrors: for disk images, packages and archives, Sayl finds the mirrors a site names (metalink files, `Link` headers, and Arch Linux's list), tries them, and fetches parts from the fastest together with the site. Also on a single internet connection. Only when a published hash can prove the file; a mirror that serves other bytes is dropped and its parts are fetched again. The details show each mirror and its speed. Under Internet connections, or `sayl sources mirrors off`.
- Checksums are also found in `sha256sums.txt`, the name Arch Linux uses.
- After a download: Sayl looks for the checksum a site publishes and verifies the file, sorts files into folders by your rules (type, site, size, name), and unpacks archives if you want it to. Rules have a preview, hostile archives are refused whole, and every step can be undone. In the app under After a download, with `sayl after` and `sayl unpack`; the rule format is in `docs/RULES.md`.
- Fixed: a second `a.tar.gz` was named `a.tar (1).gz`; it is now `a (1).tar.gz`.
- Fixed: when Swarm could not save its progress once, it stopped saving without a word, and a crash after that fetched the file again. It now tries again and logs the reason.
- Fixed: two parts of `sayld` saving the same new setting at the same moment could stop the queue.
- Timetable and power: Sayl pauses before a power cut, saves everything to the disk, and goes on when the power is back. Enter the cuts or import a calendar. Download windows, such as a night data bundle, have their own speed limit and internet connections. On a laptop Sayl follows the battery. A week view in the app, the reason in the tray, `sayl power`, and a documented file for other programs (`docs/POWER_SCHEDULE.md`).
- Guest mode: a friend on your network scans a code, and their browser fetches parts of your download, with nothing to install. For files whose hash is known, on sites that let other pages read them, such as Hugging Face. Each guest has a limit, you can remove any of them, and they never get cookies or logins. Under Internet connections, or `sayl guest invite`.
- A paired phone can lend its mobile data: as one more connection in Swarm, or to fetch a whole file for links that work only on its network ("Download through a phone", or `sayl add --through <phone>`). Sayl Helper asks for it to be switched on, has a daily and a monthly limit of its own, and stops while roaming, on Data Saver, below 20% battery, or when hot.
- Sayl notices a tethered phone, a phone hotspot or a paired phone that lends its data, and offers to use it with a monthly limit.
- Fixed: `Sayl.AppImage sayl` and `sayld` needed a display and GL libraries, because the build left out the script that starts them without the window.
- Fixed: if another program took aria2's port just as it started, `sayld` failed to start, or lost aria2 for good after a restart of it. It now tries another port.
- Fixed: when aria2 was slow to stop, `sayld` took up to 25 seconds to quit and could leave aria2 running.
- Sayl Helper, an Android app in English and Arabic: share a link from any app on the phone and it downloads on the computer. Pair with a QR code in Settings, Phone, or `sayl phone pair`; see the queue, pause and resume what you sent, and hear when it ends. Links shared out of reach wait on the phone. The connection goes directly over your own network, encrypted, with keys both sides pin.
- Swarm: one file over several internet connections at once, with a quota, cap and priority for each, live discovery of connections, and verification of hashes the server states. In the app under Internet connections, with `sayl sources`, and with `--swarm`, `--sources` and `--source-quota` on `sayl add`.
- Fixed: on sway, the drop target and the video bar were not sticky, and the rules were sent again every five seconds.
- `scripts/ci-local/` runs the CI and packaging jobs in local containers.
- Sayl is now licensed under the GPL-3.0-or-later. The packages carry the licence and the list, sources and licence texts of everything they include.
- The Linux application id is `io.github.mohammed_w_mosabeh.Sayl`, with AppStream metainfo and a desktop entry in English and Arabic.
- A version tag publishes the .deb, the AppImage and `SHA256SUMS` as a GitHub Release.
- A newer yt-dlp is used at once, without restarting `sayld`: new jobs run it in a worker process, running downloads continue, and a version that does not load falls back to the previous one.
- Settings file: export and import preferences, categories, and schedules in Settings, with `sayl settings export|import`, and over the API. It holds no logins or passwords, and schedules that run a command arrive switched off.
- sway and other wlroots compositors work without editing their configuration: `sayld` starts with the login, finds the display, and makes its floating windows float on sway.
- The AppImage's `sayl` and `sayld` need no display and no GL libraries. Run unpacked (no FUSE), `sayl service install` keeps that mode and stops cleanly.
- `sayl doctor` reports a JavaScript runtime that is too old for yt-dlp.
- Browser capture can be switched on and off in Settings and from the tray, with a consent screen that says what the certificate allows, a live state, a passthrough editor, and one button that removes it completely.
- If `sayl-capture` or `sayld` dies, the previous proxy setting comes back at once, also without systemd, and capture resumes when the proxy answers again.
- Removing the .deb, and `sayl service uninstall`, undo capture for every user: the proxy setting, the certificate in Chrome, Firefox and the system, and its private key.
- `sayl capture passthrough` shows and edits the hosts Sayl never opens. Built-in ones can be switched off, except Anthropic's.
- `scripts/install-sayl.sh` downloads a release, checks it against `SHA256SUMS`, installs it, and deletes the download.
- `sayl capture install-ca` explains the certificate and asks first in a terminal (`--yes` skips that).
- `sayl doctor --fix`, and a Diagnostics section with a Repair button in Settings: put back a leftover Sayl proxy, remove Sayl's proxy variables from the systemd user session, and tighten the CA's permissions. New checks: a lowercase `no_proxy` hiding `NO_PROXY`, a proxy variable with nothing listening, and CA variables that name a missing file or an AppImage.
- Sayl's own downloads trust the system's certificate store, so sites behind a company CA work, and they never go through Sayl's own capture proxy.
- KDE uses the PAC file too, so browsers there also go direct if capture stops.
- A site or program that refuses Sayl's certificate passes through untouched from its next connection, for a day or for ten minutes, instead of being added to your list for good.
- New certificate authorities cannot sign for `anthropic.com` or `claude.ai`.
- Fixed: the CLI could send its token to an `http_proxy`; reading a video's qualities ignored the outbound proxy.
- Fixed: with capture on, terminals and command-line tools (curl, git, uv, npm, API clients) were sent through the capture proxy and failed with "unable to get local issuer certificate". GNOME Terminal exports the desktop's *manual* proxy as `https_proxy`; Sayl now uses *automatic* mode with a PAC file, which only browsers follow and which falls back to direct if the proxy is down.
- Passthrough: `anthropic.com`, `claude.ai`, sign-in and payment hosts, and a few pinned clients are built in; add more with `capture_passthrough` in `config.toml`. The automatic bypass now needs an explicit "unknown CA" alert from the client.
- The proxy setting is restored at the next start after a crash, and by the systemd unit (`sayld --restore-proxy`) after any exit. The CA directory's permissions are repaired at every start.
- `sayl doctor` checks capture: listener, system proxy mode, proxy variables in the shell, CA trust, private key permissions, and that `api.anthropic.com` passes through untouched.

## [1.0.0] - 2026-11-14
- Packages: a `.deb` and an AppImage, each with its own Python 3.12 runtime (python-build-standalone, locked dependencies with hashes) in `/usr/lib/sayl/runtime`. The `.deb` adds `sayl`, `sayld`, and the `sayld.service` user unit, and depends on aria2 and ffmpeg; `Sayl.AppImage sayl ...` and `Sayl.AppImage sayld` run the bundled CLI and daemon. Built on Ubuntu 22.04 (glibc 2.35 or newer), contents checked for secrets, and smoke-tested in Debian 13 and Ubuntu 24.04 and 22.04.
- `sayl service install|uninstall|status|restart`: a systemd user unit tied to `graphical-session.target`, written for the AppImage or a checkout, or the package's own unit; it imports the session variables, and repairs itself when the AppImage moves. The desktop app runs it when sayld does not answer.
- yt-dlp auto-update: sayld checks PyPI 10 minutes after start and daily, verifies the wheel and its pinned yt-dlp-ejs against the published SHA-256, tests the import in a child process, and uses it from the next start, falling back to the bundled copy if it fails to load. `POST /ytdlp/update`, a `ytdlp` block in `GET /info`, `sayl ytdlp status|update`, and a yt-dlp section in settings (`ytdlp_auto_update`).
- Bilingual README (English and Arabic), a user guide, and screenshots.
- The desktop app identifier is now `io.github.mohammed-w-mosabeh.sayl`.
- Fixed: `python -m cli.main` did nothing; the window now connects on its own once a first-launch sayld writes its token.
- Site logins: a username and password per host, sealed with the vault key. Sayl sends a login only to its own host; aria2 downloads resolve redirects first so a password never reaches another host, and yt-dlp gets it as the site login. `GET /credentials`, `PUT|DELETE /credentials/{host}`, `sayl creds ls|set|rm` (the password is prompted for or read from stdin), and a Site logins section in settings.
- History export and import: a versioned JSON file with no headers, cookies, or logins. Import skips known ids and never starts anything. `GET /history/export`, `POST /history/save`, `POST /history/import`, `sayl history export|import`, and buttons in settings.
- Statistics: downloads by status, bytes per day for 30 days, busiest sites, categories, and average speed. `GET /stats`, `sayl stats`, and a Statistics page.
- Fixed: a captured download could be reported as active after it had finished, when the queue's poll and the stream handler both saw the end. Progress is written only to unfinished rows, and each download's progress is recorded one update at a time.
- Phase 6 scheduler: cron schedules start or stop the queue, or set the speed limit (five crontab fields, Sunday as 0 or 7, or six with seconds). Stopping the queue pauses what runs and starts nothing new; captured streams keep going. A start_queue schedule can shut down, suspend (through logind), or run a command once its queue is empty, after 60 s in which it can be cancelled; an empty queue never triggers it.
- Auto categories: six defaults, matched by extension or MIME type when a download is added, captured, or (for a name only known at the end) completed. A category's folder applies unless the user chose one.
- Checksums: `checksum` on add (`sha256:HEX`, aria2's `sha-256=HEX`, or bare hex), checked when the download completes and on demand (`POST /downloads/{id}/verify`, `sayl verify`).
- Browser cookie import for every download, not only yt-dlp: Firefox and the Chromium family, read once a minute at most. `GET /browsers` lists the browsers found.
- Batch download (`POST /batch`, `sayl batch`): links and patterns such as `file[001-100].jpg`, up to 10,000 at once.
- Site grabber (`POST /grab-site`, `sayl grab`): crawls one host by depth, type, and size, honours robots.txt, and lists the files; the user picks which to download.
- Torrents and magnets: a magnet follows its metadata to its files; a finished torrent counts as completed and seeds in the background until ratio 1.0 or 60 minutes; local `.torrent` files.
- Outbound HTTP or SOCKS5 proxy for every connection, aria2 included through a local CONNECT bridge.
- Desktop app: schedules, queue control and post-action banner, batch and grab dialogs, checksum and browser cookies on add, Verify, proxy, and per-category folders.

## [0.2.0] - 2026-11-14
- CI: a `real-sites` workflow runs the Google Drive acceptance test (1.3 GB behind the virus-scan page, 400 KB/s limit) on demand.
- Phase 5 capture proxy: `sayl-capture` (mitmproxy, run and supervised by sayld) hands browser downloads to sayld with no extension. The browser gets an empty 204 and the original response keeps streaming into the daemon, with real back-pressure, and is cut off once Range workers finish the file.
- Per-machine CA installed into the system store, NSS, and Firefox profiles, and removed again; system proxy toggle for GNOME and KDE that restores the exact previous values. `sayl capture status|enable|disable|install-ca|uninstall`.
- Detection by headers only, a bypass list (sign-in, payment, browser updates), and automatic bypass of a site that refuses the CA.
- Floating video bar: videos sayl-capture sees (yt-dlp sites and HLS/DASH manifests) are offered with their qualities. Protected streams are never offered.
- A paused capture whose link cannot resume keeps writing ahead, bounded by `capture_spool_max_bytes` (512 MB) and free space, then waits in `needs_refresh`.
- Robustness: downloads survive the browser quitting; several held downloads no longer stall later requests to the same site; uncaptured responses stream through instead of being buffered; dropped Range connections retry; a silent stream counts as lost after 120 s; SIGTERM no longer waits for open captures; sayl-capture exits if sayld is killed. A network outage no longer discards finished Range segments; such a download waits with "the network dropped, resume to retry" and Resume continues it.
- Phase 4 clipboard watcher: copied links are offered in a desktop notification with Download and Ignore this site buttons, even with the app closed. Works on X11 (XFixes), Wayland with data-control (`wl-paste --watch`), and GNOME on Wayland (XWayland poll).
- Links only (http, https, ftp, magnet), debounced for 10 s, with an ignore list. Content a password manager marks secret is never read. Settings and the watcher in use are shown in the desktop app.
- Phase 3 desktop app: Tauri 2 shell around a Next.js static export, with a live downloads list, add dialog with a yt-dlp quality, subtitle, and playlist picker, details view, expired-link refresh, settings, and categories.
- Arabic (RTL) and English UI, light and dark themes, tray, notifications, and a floating drop target for links.
- API: typed responses and a generated TypeScript client, `GET /info`, `download.updated` and `download.removed` events, and CORS for the app's own origin only (`dev_origins` for development).
- The yt-dlp probe no longer returns per-format headers or cookies, and lists playlist entries and subtitle languages.

## [0.1.0] - 2026-11-02
- Phase 2 CLI: `sayl add`, `ls`, `pause`, `resume`, `refresh`, `rm`, `info`, `watch`, `config`, and `doctor`.
- YtDlpEngine warns with `quality_degraded` when the delivered file is below the request or a solver fails.
- Speed limits measured locally for every engine. The configured limit now applies at startup, reaches yt-dlp, and holds on aria2 after a slow period.
- Earlier work:
- Project specification.
- Phase 0 scaffold: uv project, ruff, mypy strict, pytest, pre-commit, CI, pnpm workspace placeholder, and `sayl doctor`.
- Phase 0.5 proof of concept: mitmproxy capture addon with re-request and stream-through handoffs, a TLS test lab, and real-site results in `poc/RESULTS.md`. Decision: go.
- Stream-first capture spec, isolated mitmproxy adapter with a pinned version, and a CI lab matrix for Chromium and Firefox on HTTP/1.1 and HTTP/2.
- Phase 1 daemon core: config, redacted logs, database, HybridEngine, Aria2Engine, YtDlpEngine, router, queue, REST API, WebSocket events, OpenAPI schema, and crash recovery.
- Captured downloads survive a lost stream: missing segments resume by Range, or the download waits in `needs_refresh` for `refresh-url`.
- PoC addon can hand captures to the daemon; the browser lab runs through a real `sayld` in CI.
- `sayl doctor` warns about a missing keyring and a missing yt-dlp challenge solver; yt-dlp-ejs is now a dependency.
