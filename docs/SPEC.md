# Sayl — Specification

## Goal

Build Sayl, an open-source desktop download manager for Linux (X11 and Wayland) that matches Internet Download Manager's features and captures browser downloads WITHOUT any browser extension.

User experience target: the user clicks "Download" in any browser exactly as usual; the browser does nothing and a Sayl dialog appears with the file name, size, and save location. Playing a video on a supported site shows a small floating Sayl bar offering the available qualities.

## Non-negotiable constraints

1. No browser extension, ever. Capture works via (a) a local MITM proxy, (b) clipboard monitoring, (c) a floating drag-and-drop target, (d) a registered URL / `.desktop` handler.
2. Never implement DRM circumvention (Widevine, PlayReady, FairPlay). Detect DRM-protected streams and show "Protected content, not supported".
3. All local services bind to `127.0.0.1` only. The REST/WebSocket API requires a bearer token stored at `~/.config/sayl/token` (mode 0600).
4. Never log request/response bodies, cookies, or auth headers. Redact them in every log line.
5. The daemon owns all state. UI, CLI, proxy, and clipboard watcher are clients of the daemon API. Closing the UI never stops downloads.
6. XDG paths: config `~/.config/sayl/config.toml`, data `~/.local/share/sayl/`, cache `~/.cache/sayl/`, default download dir from `xdg-user-dir DOWNLOAD`.

## Documented deviations

- **Header key without a keyring.** The key for `headers_enc` belongs in the system keyring. When no keyring is available, such as in a headless session, it falls back to a mode 0600 file in the data directory. This is weaker: anyone who can read the file can read saved cookies. `sayl doctor` warns about it, and the daemon logs it once at startup.

## Known limits (document them in the README; do not try to "solve" them)

- Downloads assembled in the page by JavaScript (`blob:` / `data:` URLs, e.g. MEGA) never cross the network as a file and cannot be captured. The browser keeps handling them.
- DRM-protected platforms (Netflix, Shahid, Disney+, etc.) are out of scope.
- GNOME on Wayland lacks the clipboard data-control protocol; use the fallback described below.

## Architecture

- **sayld (daemon):** Python 3.12, asyncio, FastAPI + Uvicorn, SQLModel on SQLite (WAL mode), Alembic migrations, APScheduler.
- **Engine interface** `Engine`: `probe(url, headers) -> ProbeResult`, `add(job) -> engine_id`, `attach(job, stream) -> engine_id`, `pause`, `resume`, `cancel`, `set_speed_limit`, `refresh_url(new_url)`, `status() -> Progress`. `attach` takes ownership of a byte stream already open at offset 0, and is what makes a captured download possible without requesting its URL again. Only HybridEngine implements it; the other engines raise `AttachNotSupported`.
  - **Aria2Engine:** spawn `aria2c` as a managed child process with `--enable-rpc --rpc-listen-all=false --rpc-secret=<random per start> --continue=true --save-session=<data>/aria2.session --input-file=<same, if it exists> --save-session-interval=30 --max-connection-per-server=16 --split=16 --min-split-size=1M --file-allocation=falloc` (fallback `none` on unsupported filesystems). JSON-RPC over WebSocket. Use `aria2.changeUri` for expired-link refresh and `aria2.changeOption` / `aria2.changeGlobalOption` for speed limits. Restart `aria2c` automatically if it dies and re-sync state from SQLite.
  - **YtDlpEngine:** use `yt_dlp.YoutubeDL` as a library in a worker thread or subprocess so it never blocks the event loop. `extract_info(download=False)` for probing; expose formats, subtitles, playlist entries. Map `progress_hooks` and `postprocessor_hooks` to `Progress`. Merge with ffmpeg. Support audio extraction, subtitle embedding, playlist item selection, rate limit, and cookies (file or `cookiesfrombrowser`). After a download, compare what was requested with the final file as read by `ffprobe` (height, video codec, audio codec, whether audio exists). A height cap such as `height<=1080` counts as the lower of the cap and the best height available, so a source that is simply smaller is not a loss; format ids are compared strictly. A shortfall, or a failed signature or n-challenge solve even when yt-dlp exits 0, leaves the download `completed` with a `quality_degraded` warning holding requested and delivered values, sent as `download.quality_degraded` and shown by `sayl info`. Recent yt-dlp releases need an external JavaScript runtime (e.g. Deno) for YouTube: check the yt-dlp README at build time and detect/report the runtime in `sayl doctor`.
  - **HybridEngine** (see Capture): the engine for every captured download. **StreamThroughEngine** writes the attached stream to disk; **range workers** fetch the remaining segments when acceleration is allowed; a persisted **segment map** records which byte ranges are on disk.
- **Router:** a download attached by sayl-capture always goes to HybridEngine, with no probe. Downloads that start from the CLI, clipboard, or UI: if a yt-dlp extractor other than `generic` matches the URL, use YtDlpEngine; otherwise send `HEAD` (fallback ranged `GET bytes=0-0`) and use Aria2Engine. Magnet links and `.torrent` go to Aria2Engine.
- **Queue manager:** max concurrent downloads (default 3), priorities, drag reorder, retry with exponential backoff + jitter (max 5), global and per-download speed limits, speed schedules.
- **sayl-capture:** separate process running mitmproxy as a library (`DumpMaster`) with a custom addon.
- **Clipboard watcher:** separate async task in the daemon or a tiny helper process.
- **sayl (CLI):** Typer + Rich.
- **Desktop app:** Tauri 2 + Next.js (`output: 'export'`, no server features) + TypeScript strict + Tailwind + shadcn/ui + Zustand + TanStack Query. Live updates over WebSocket. Full Arabic (RTL) + English i18n, light/dark themes, system tray, native notifications, floating video-grabber bar, floating drop target.
- **Packaging:** systemd user unit `sayld.service`, AppImage and `.deb`. Detect `aria2c` and `ffmpeg`; offer the install command for the user's distro if missing.

### Repository layout

```
sayl/
  daemon/          # sayld: FastAPI app, engines, router, queue, scheduler, db
    engines/       # base.py, aria2.py, ytdlp.py, streamthrough.py, hybrid.py
    capture/       # mitmproxy addon, CA management, system proxy toggles
                   # mitm_adapter.py is the only file allowed to touch mitmproxy internals
    watchers/      # clipboard: x11.py, wayland.py, xwayland_poll.py
  cli/             # sayl: Typer
  desktop/         # Tauri 2 + Next.js
  packaging/       # systemd unit, AppImage, deb
  poc/             # Phase 0.5 proof of concept (kept for reference)
  tests/
  docs/
```

## Data model (minimum)

- `Download(id, url, final_url, page_url, filename, dest_dir, category_id, engine, engine_ref, status[queued|probing|active|paused|completed|failed|canceled|needs_refresh], total_bytes, done_bytes, speed, eta, connections, priority, headers_enc, checksum_algo, checksum_expected, checksum_ok, error, created_at, started_at, finished_at)` — `headers_enc` is encrypted at rest with a key held in the system keyring.
- `Category(id, name, extensions, mime_prefixes, dest_dir, icon)`
- `Schedule(id, name, cron, action[start_queue|stop_queue|speed_limit], params_json, post_action[none|shutdown|suspend|command])`
- `Setting(key, value_json)`
- `Segment(id, download_id, start, end, done_bytes, source[stream|range], status)` — the segment map of a HybridEngine download.
- `Credential(host, username, secret_enc, updated_at)` — `secret_enc` is sealed like `headers_enc`.
- `HostPolicy(host, accelerate, reason[auth|gone|validator_changed|not_206], updated_at)` — a host recorded here skips acceleration. Users can clear it in settings.

## API (FastAPI; every route requires the bearer token)

`POST /downloads` (url, headers?, cookies?, referer?, page_url?, filename?, dest_dir?, category?, format_id?, start_paused?, speed_limit?, audio_only?, subtitles?, playlist_items?, cookies_file?, cookies_from_browser?, checksum?; audio_only, subtitles, playlist_items, and cookies_file are YtDlpEngine options: extract audio only, languages to embed, items such as `1,3,5-7`, a cookies.txt path; cookies_from_browser (`browser[:profile]`) imports that browser's cookies for the link into any download; checksum is `algo:hex` or bare hex, checked on completion) · `POST /downloads/attach` (url, method, request_headers, response_headers, status, page_url?, filename?; creates a HybridEngine download and returns its id, with no request to the origin) · `PUT /downloads/{id}/stream` (raw response body from offset 0, chunked, with back-pressure; used once, and an early close fails the stream) · `GET /downloads` · `GET|PATCH|DELETE /downloads/{id}` · `POST /downloads/{id}/(pause|resume|refresh-url|verify)` (`refresh-url` takes url and optional headers; `verify` takes an optional checksum and returns ok, algo, expected, actual) · `POST /probe` · `GET|PUT /settings` · CRUD `/categories`, `/schedules` (validated; each schedule reports `next_run`) · `POST /schedules/{id}/run` · `GET /queue`, `POST /queue/(start|stop|post-action/cancel)` · `POST /batch` (urls and patterns like `file[001-100].jpg`) · `POST /grab-site`, `GET|DELETE /grab-site/{id}` · `GET /browsers` · `GET /credentials`, `PUT|DELETE /credentials/{host}` · `GET /history/export`, `POST /history/save` (writes the export to an absolute `.json` path the user chose), `POST /history/import` · `GET /stats` · `WS /ws` (events: `download.added|progress|updated|removed|completed|failed|needs_refresh|quality_degraded|verified`, `capture.detected`, `clipboard.detected`, `queue.updated`, `schedule.fired|post_action`, `schedules.updated`, `grab.updated`, `settings.updated`, `history.imported`). Publish the OpenAPI schema and generate the TypeScript client from it. Reject requests whose `Origin` header is a web origin.

## Capture (no extension)

### Certificate authority
- On first enable, generate a per-machine CA (EC P-256). Private key mode 0600 in `~/.local/share/sayl/ca/`. Never ship a CA in the package.
- Install into: the system trust store (`update-ca-certificates` / `update-ca-trust`, via `pkexec`), the Chrome/Chromium NSS DB (`~/.pki/nssdb`, `certutil` from libnss3-tools), and every Firefox profile (`certutil` on `cert9.db`).
- `sayl capture uninstall` removes the CA from every store and restores the previous proxy settings.

### System proxy toggle
GNOME via `gsettings org.gnome.system.proxy`, KDE via `kwriteconfig5/6`, plus printed env vars for other desktops. Always save and restore the previous values.

### Addon logic
- Decide in the `responseheaders` hook, NEVER in `response` (that would buffer whole files in memory). Every response that is not captured streams straight through, except media manifests, whose small bodies are read for the video grabber.
- Only intercept top-level navigations (`Sec-Fetch-Mode: navigate`) or requests with no `Sec-Fetch-*` headers. For every other request (XHR, fetch, media) only observe and report media manifests; never replace their response.
- It is a download when any of: `Content-Disposition: attachment`; a known download extension; a binary MIME type (not `text/*`, not `application/json|javascript|xml`, not fonts, not images under the threshold) with `Content-Length` above the configurable threshold (default 2 MB).
- **Handoff: stream first, accelerate if allowed.** The URL is never guessed at to decide how to start.
  1. **Stream first.** Every captured download starts as stream-through on the original connection. Never request the original URL again to begin a download. Replace the response with an empty HTTP 204 so the browser does nothing, keep the upstream open, and tee each chunk to the daemon (`POST /downloads/attach`, then `PUT /downloads/{id}/stream`). `flow.response.stream` returns empty bytes to the browser. POST downloads and responses with no `Content-Length` stay in this mode for their whole life.
  2. **Accelerate if allowed.** Only when all of these hold: the response has `Accept-Ranges: bytes`, a known `Content-Length`, a strong validator (`ETag` that is not weak, or `Last-Modified`), no `Content-Encoding`, the method is `GET`, the remaining bytes exceed `accelerate_min_bytes` (default 20 MB), the host is not recorded in `HostPolicy`, and the single-use hint did not fire. The daemon then opens extra `Range` connections for the remaining segments with the original `Cookie`, `Authorization`, `Referer`, and `User-Agent`, working back from the end of the file so the original stream keeps the bytes it is already receiving. It opens one connection first and adds the others only after that one succeeds, to keep a mistaken request to a single.
  3. **Validate every extra connection.** Each response must be `206` with a matching `Content-Range` and total size, and the same `ETag`/`Last-Modified` as the original response.
  4. **Fall back, never fail.** On `401`, `403`, `410`, a changed validator, or any non-206 response: cancel all range workers, discard their unverified bytes, and finish on the original stream. The original stream stays open until the segment map shows the file is complete, so this is always possible. Record the host in `HostPolicy` so later downloads from it skip acceleration. A network error is not a refusal: that one connection retries from where it stopped, with backoff, until it has made no progress for 10 minutes. If it gives up, acceleration stops without recording the host and every segment already on disk is kept; the download finishes by `Range` from the segment map, or waits in `needs_refresh` with "the network dropped, resume to retry", which `resume` continues.
  5. **Single-use hint.** `looks_single_use` checks signed query parameters and high-entropy path segments. It only skips acceleration. It never decides correctness, and never picks a different way to start. A link it misses may receive one rejected Range request, then falls back under rule 4 with a correct file.
  - **Back-pressure (Phase 5):** the daemon pauses the stream at the boundary, but mitmproxy's stream callback cannot pause the upstream. The PoC bridge spools those bytes to disk and keeps reading the upstream after the daemon finishes. The production addon must do neither: `mitm_adapter.py` has to pause reading from the upstream, and cancel it once the file is complete.
  - **Spool bound (Phase 5):** the production path has one spool: a user-paused capture whose link cannot resume by `Range` keeps writing ahead into its `.part` file, because holding it under back-pressure would let the server time out a link that cannot be requested again. Paused links that can resume wait under back-pressure. Any spool has a maximum size, counted from the pause, `capture_spool_max_bytes` (default 512 MB). Before spooling, check free space on the spool's filesystem and refuse to start if it cannot hold the smaller of that maximum and the remaining bytes. When the limit is reached or space runs out, stop spooling and take the `needs_refresh` path, keeping what is already on disk. Never fail the download for this.
  - **Show the mode in the UI:** "single connection" or "accelerated (N connections)".
  - **Lost streams:** a stream cannot survive a dropped connection or a crash, and one that delivers nothing for 120 s while the daemon is reading it counts as dropped (a dead socket can stay silent forever), and the original URL is never requested whole again. The partial file and segment map are kept. If the original response proved Range support (same conditions as acceleration, except size and the single-use hint) and the host is not in `HostPolicy`, the missing segments resume with `Range` requests. Otherwise, or if those are refused, the download moves to `needs_refresh` with "link expired, refresh it". `POST /downloads/{id}/refresh-url` then continues from the same offset, with the same validators; a link that serves a different file is refused and the download stays in `needs_refresh`.
- **Video grabber:** report `.m3u8` / `.mpd` manifests and media MIME types without breaking playback; group them per page via `Referer`. For sites yt-dlp supports (YouTube etc.), do not rely on traffic: report the page URL and let YtDlpEngine list the formats. Emit `capture.detected` for the floating bar.
- **mitmproxy isolation.** The handoff needs behaviour stock mitmproxy cannot provide: ending the browser side while the upstream keeps running. All code that touches non-public mitmproxy APIs lives in `daemon/capture/mitm_adapter.py`, and nowhere else. It refuses to install on any version other than the pinned one.
- **Upgrading mitmproxy** (always by hand, in its own `fix/` branch; excluded from automated updates):
  1. Read the upstream changes to `mitmproxy/proxy/layers/http/`, which `mitm_adapter.py` patches.
  2. Change the exact pin in `pyproject.toml` and `SUPPORTED_VERSION` in `mitm_adapter.py` together, then run `uv lock`.
  3. Run the single-use lab matrix locally: `uv run python poc/lab/run_matrix.py` for each browser and protocol.
  4. Merge only when every CI matrix cell is green. If it cannot go green, stay on the pinned version and open an issue.
- **System proxy:** GNOME gets `auto` mode with a PAC file from sayld (`GET /capture/pac/<secret>.pac`, no token, a random 0600 secret in the path), never `manual` mode, because GNOME Terminal exports manual mode as `http_proxy`/`https_proxy` to every shell and command-line clients do not trust the CA. The PAC file sends loopback and passthrough hosts DIRECT and everything else to `PROXY 127.0.0.1:<capture_port>; DIRECT`, so a dead proxy fails open. KDE gets the same PAC file (`kioslaverc`, `ProxyType=2`). Sayl adds no firewall rules or hosts entries. The previous setting is restored on stop, at the next start if a killed sayld left it, and by the unit's `ExecStopPost=sayld --restore-proxy`. A leftover setting that points at Sayl's ports with no saved copy is turned off; anyone else's proxy is never touched.
- **Watchdog:** the desktop only ever points at a port that answers. sayld restores the setting the moment sayl-capture exits and applies it again once the restarted one listens. If sayld itself is killed, the orphaned sayl-capture restores it, and so does `ExecStopPost`. `GET /capture` reports `health` (`off`, `on`, `degraded`, `dead`) and `problem`; changes are published as `capture.state`.
- **Removal:** `daemon/capture/cleanup.py` undoes capture without a running sayld: proxy, trust stores, key. `sayl service uninstall` runs it, and the .deb's `prerm` runs that as every user with Sayl data, after removing the system anchors as root. Only on removal, never on an upgrade, and it never blocks the removal.
- **Passthrough (bypass) list:** mitmproxy `ignore_hosts`: the SNI is read from the ClientHello before TLS is terminated and a matching connection is spliced raw to the real server, never re-signed. Built in (`detect.DEFAULT_BYPASS`): `anthropic.com`, `claude.ai`, sign-in and payment hosts, and a few pinned clients. Never a code host or a package or container registry, so every download site stays capturable. Opt-in: `capture_passthrough` in `config.toml` and the `capture_bypass` setting. Automatic and temporary (`capture_bypass_auto`): a host whose client sends an "unknown CA" or "bad certificate" alert passes through untouched from the next connection, for 24 h with one notification, or for 10 minutes and silently when the CA is trusted nowhere or more than three hosts a minute fail (a program without the CA). `GET`/`PUT /capture/passthrough` list and edit it; `capture_bypass_off` holds built-in hosts the person switched off (never `anthropic.com` or `claude.ai`, which the CA cannot sign for).
- **CA key:** directory 0700, every file but the public `sayl-ca.crt` 0600, owned by the user, repaired at every start; a symlink or a foreign owner keeps capture off. sayl-capture runs with umask 077. New CAs carry a critical name constraint that excludes `anthropic.com` and `claude.ai`.
- **Sayl's own connections** (`daemon/net.py`): httpx clients trust the system bundle, with certifi only when there is none; yt-dlp uses OpenSSL's default store when it holds roots. sayld drops proxy variables that point at its own capture port at startup and keeps any other. Loopback clients (CLI, aria2 RPC, event socket) ignore proxy variables, so the token never leaves the machine.
- **Diagnostics:** `sayl doctor`, `GET /diagnostics`, and Settings share the same checks. `sayl doctor --fix` and `POST /diagnostics/repair` restore the proxy, clean the systemd user environment, and tighten the CA's permissions. Trusting the CA is always asked for separately.

## Clipboard

- Detect the session via `XDG_SESSION_TYPE`.
- Wayland with data-control (wlroots, KDE): `wl-paste --watch`.
- GNOME on Wayland: poll the XWayland clipboard (`xclip -o -selection clipboard` every 700 ms) and document the limitation.
- X11: XFixes selection events via python-xlib; polling only as fallback.
- Accept only `http(s)`, `ftp`, `magnet`; debounce duplicates for 10 s; respect an ignore list; show an actionable notification.
- If `wl-paste --watch` is refused (no data-control), fall back to polling XWayland.
- Never read content a password manager marks secret (`x-kde-passwordManagerHint`), and read only text types.
- What is on the clipboard when watching starts is never offered. Links already in Sayl are not offered.
- The daemon sends the notification itself over D-Bus (`org.freedesktop.Notifications`), so it works with the UI closed. Buttons: Download (queues it with default options) and Ignore this site (adds the host to the ignore list). Clicking the body does nothing. It also emits `clipboard.detected`.
- Settings: `clipboard_enabled` (default true) and `clipboard_ignore` (hosts, which include subdomains, or globs over the whole link). `GET /info` reports the watcher in use.
- The daemon reads `DISPLAY`, `WAYLAND_DISPLAY`, `XDG_SESSION_TYPE`, and `DBUS_SESSION_BUS_ADDRESS` from its environment. A systemd user unit must import them (Phase 7).

## IDM parity (Phase 6)

- **Scheduler:** APScheduler on the event loop. A schedule is five crontab fields (Sunday is 0 or 7, ranges may end on Sunday) or six with seconds first, and an action: `start_queue`, `stop_queue`, or `speed_limit` (`params.limit` in B/s). `stop_queue` starts nothing new and pauses running downloads, except captured streams, whose browser connection cannot wait; `start_queue` resumes exactly the ones it paused. The queue's state survives a restart.
- **Post actions:** only a `start_queue` schedule has one. It runs once the queue that schedule started is empty, never when it had nothing to do, after 60 s in which `POST /queue/post-action/cancel` stops it. Shutdown and suspend go to logind on the system bus (`PowerOff`/`Suspend`, not interactive); a command is an argument list (`params.command`), never a shell string.
- **Categories:** six defaults (Compressed, Documents, Music, Video, Programs, Disk images) are seeded once with no folder of their own; deleted ones are not brought back. A download is matched by its longest extension, then its MIME type, when it is added or captured, and goes to the category's folder unless the user chose one. A name known only at the end is matched on completion, and the file moves into the folder.
- **Checksums:** md5, sha1, sha224, sha256, sha384, sha512, hashed in a worker thread. A mismatch keeps the file and sets `checksum_ok` false.
- **Browser cookies:** yt-dlp's extractor (Firefox and the Chromium family), in a worker thread, at most once a minute per browser; explicit cookies win on a name clash. The cookies are sealed with the other headers.
- **Batch:** number ranges keep zero padding, letter ranges keep one case, `:step` is allowed, several ranges multiply out, IPv6 brackets stay literal, duplicates are queued once, at most 10,000 links.
- **Site grabber:** a grab only finds files; the user picks, and `/batch` queues them. It stays on the start host, follows HTML breadth first (depth ≤ 5, pages ≤ 2000), honours robots.txt, keeps four requests open, and reads sizes with HEAD only for a size filter (unknown sizes pass a maximum, not a minimum).
- **Torrents:** a magnet's files continue under the id aria2 gives in `followedBy`, and the row follows it. A torrent counts as completed when its files are, and seeds in the background without a slot until `bt_seed_ratio` (1.0) or `bt_seed_minutes` (60).
- **Outbound proxy:** `outbound_proxy` setting (`http`, `https`, `socks5`, `socks5h`, optional user:password) for every connection the daemon makes. aria2 only speaks HTTP proxies, so for SOCKS5 sayld runs a CONNECT bridge on 127.0.0.1 and aria2 tunnels even plain HTTP through it; names are resolved by the proxy. The password is never logged.
- **Site credentials:** a username and password per host, for sites that need HTTP authentication. The password is sealed with the vault key (in the keyring, with the documented file fallback) and never leaves the daemon: the API and CLI list hosts and usernames only, and logs never carry either. A download whose final host, after redirects, matches gets HTTP Basic auth unless it already sends `Authorization`. For aria2 the daemon resolves redirects itself first (httpx drops `Authorization` on a cross-origin redirect), so a password is never sent to another host. yt-dlp gets the pair as its site login instead.
- **History export and import:** `GET /history/export` returns `{"format": "sayl-history", "version": 1, "downloads": [...]}` with each download's id, links, file name and folder, category name, status, sizes, checksum, error, and timestamps. Headers, cookies, credentials, and settings are never exported. Import skips ids that already exist and never starts anything: finished entries keep their status, other aria2 and yt-dlp entries arrive paused, and captures arrive in `needs_refresh`.
- **Statistics:** `GET /stats` counts downloads by status and reports the bytes of completed downloads in total, per day for the last 30 days (UTC), by host (top 10), and by category, plus the average speed over completed downloads with both start and finish times.

## Packaging (Phase 7)

- **Runtime:** both bundles carry their own CPython 3.12 (python-build-standalone, as `uv python install` gets it) in `/usr/lib/sayl/runtime`, because `requires-python` excludes the 3.13 of current distributions. Its site-packages hold sayl and the `capture` group, installed from `uv.lock` with hashes (`uv export --frozen --no-dev --group capture`), bytecode compiled ahead, test suites, IDLE, and Tk removed. Nothing is frozen, so a staged yt-dlp can take precedence on `sys.path`.
- **.deb:** `/usr/bin/sayl` and `/usr/bin/sayld` run `runtime/bin/python3 -I -m cli.main` and `-m daemon.launch`; the window is `/usr/bin/sayl-desktop`. Depends on `aria2` and `ffmpeg` (plus Tauri's own); recommends `libnss3-tools`, `xclip`, `wl-clipboard`. Ships `/usr/lib/systemd/user/sayld.service`.
- **AppImage:** `Sayl.AppImage` opens the window; `Sayl.AppImage sayl <args>` and `Sayl.AppImage sayld` run the bundled CLI and daemon (a hook in AppRun starts the bundled Python before the window's binary is loaded, so no display or GL library is needed; the shell has the same dispatch as a fallback; both remove every environment entry AppRun points into the AppImage, so host programs sayld starts never load the AppImage's libraries). It relies on the system `aria2c` and `ffmpeg`, and `sayl doctor` gives the install command for the distribution.
- **Application id:** `io.github.mohammed_w_mosabeh.Sayl` names the desktop file and the metainfo, as Flathub asks (a hyphen in the account name becomes an underscore). Tauri allows no underscore, so its own `identifier` is `io.github.mohammed-w-mosabeh.Sayl`. Tauri also names the .deb's desktop file after the product; `packaging/finish_deb.py` renames it.
- **Licence:** GPL-3.0-or-later. Both bundles carry `LICENSE` and `THIRD_PARTY_LICENSES.md` in `/usr/share/doc/sayl`; `packaging/third_party.py` generates the latter, with every licence text and the Rust crates for the bundles.
- **Release:** a `v*` tag builds, smoke-tests, and publishes the bundles with `SHA256SUMS` as a GitHub Release. `packaging/release_notes.py` takes the notes from `CHANGELOG.md` and refuses a tag that differs from any version in the code.
- **Baseline:** bundles are built on Ubuntu 22.04, so they need glibc 2.35 (Ubuntu 22.04, Debian 12, or newer).
- **Never shipped:** a CA, a private key, the token, a cookie file, an aria2 session, or test fixtures. CI lists each bundle and fails if one appears.
- **systemd user unit `sayld.service`:** `Restart=on-failure`, `TimeoutStopSec=30` (well above the shutdown grace, so sayld always restores the system proxy before systemd would kill it), `After=` and `PartOf=graphical-session.target`, `WantedBy=graphical-session.target`, so it starts once the session has exported `DISPLAY`, `WAYLAND_DISPLAY`, `XDG_SESSION_TYPE`, and `DBUS_SESSION_BUS_ADDRESS` (GNOME and KDE do). Under Wayland, when that target is not active (sway and other wlroots compositors), `sayl service install` also adds the unit to `default.target`. The unit sets `SAYL_FIND_DISPLAY=1`: sayld then looks for a live `wayland-*` and `sway-ipc.*` socket in `XDG_RUNTIME_DIR` until the clipboard watcher works, and gives sway runtime `for_window` rules for its floating windows. X11 window managers without the target need the two lines in the README.
- **`sayl service install|uninstall|status|restart`:** `install` writes `~/.config/systemd/user/sayld.service` whose `ExecStart` is the `sayld` that is running the command (the AppImage path for an AppImage, the venv for a checkout), unless the packaged unit already starts that same `sayld`; then it imports the four variables and `XAUTHORITY` into the user manager, reloads, and enables and starts the unit. It is idempotent and rewrites a unit whose path is stale (a moved AppImage). `uninstall` stops and disables it and removes only the file Sayl wrote.
- **Desktop shell:** when the API is unreachable at launch, a packaged shell runs its bundled `sayl service install` in the background, which starts sayld now and at every login. A development build starts nothing.
- **yt-dlp auto-update:** setting `ytdlp_auto_update` (default true). sayld checks 10 minutes after start and every 24 hours; `POST /ytdlp/update` checks now. It reads the PyPI JSON for `yt-dlp` through the outbound proxy, takes the `py3-none-any` wheel only if its version is newer than the active one, verifies its SHA-256 against the index, and does the same for the `yt-dlp-ejs` version that wheel pins (`extra == "pin"`). Wheels are extracted in a worker thread, refusing absolute paths and `..`, into `<data>/yt-dlp/<version>/` through a temporary directory and a rename, and validated by importing them in a child process before `<data>/yt-dlp/current` is replaced. sayld adds the staged directory to the front of `sys.path` before its first `import yt_dlp`; if that import fails, it drops the staged copy, uses the bundled one, and logs why. A staged version is used at once: new probes and downloads run it in a worker process (`daemon/ytdlp_worker.py`; requests, secrets included, travel on its stdin), while running ones keep the version they started with. If the worker cannot load it, the job and later ones use the version sayld started with. Extractor matching and reading browser cookies follow at the next start. `GET /info` reports the active, bundled, and staged versions; `restart_pending` is true only for a staged version that is not in use.

## Feature list (IDM parity and beyond)

Segmented download up to 16 connections · resume after crash/reboot · expired-link refresh · queue with priorities · video/playlist/audio download with quality picker · proxy capture + clipboard + floating drop target · auto categories with per-category folders · global and per-download speed limits + speed schedules · scheduler · post-completion action (shutdown/suspend/command) · tray + notifications · browser cookie import · checksum verification · auto retry · site grabber (crawl one site, filter by extension/depth/size) · batch download · torrent/magnet · outbound HTTP/SOCKS5 proxy · per-site credentials in the keyring · yt-dlp auto-update · history export/import · statistics · Arabic RTL + English UI.

## Phases (stop after each one, run all tests, report, open the PR)

0. **Scaffold:** uv, pnpm, ruff, mypy --strict, pytest, pre-commit, GitHub Actions, `sayl doctor`.
0.5. **Proof of concept (one day, in `poc/`):** a minimal mitmproxy addon that detects a download in Chrome and Firefox and hands it to a bare aria2c via RPC, plus the stream-through path for one single-use-link site. Test on at least 8 real sites (GitHub release, SourceForge, a Google Drive file, a Mediafire file, a Linux ISO mirror, a POST-based download, a site with signed URLs, a YouTube page for grabber detection). Report a table of site → result → notes. If capture fails on more than 2 of them, stop and report before Phase 1.
1. **Daemon core:** all three engines including HybridEngine, stream attach API, router, queue, API, WebSocket, persistence.
2. **CLI.**
3. **Desktop app.**
4. **Clipboard watcher.**
5. **Capture proxy** (production version of the PoC) and CA management.
6. **IDM parity:** scheduler, post actions, categories, checksums, cookie import, site grabber, batch.
7. **Packaging:** systemd unit, AppImage/.deb, bilingual README, yt-dlp auto-update.

## Acceptance tests (automate where possible)

- 1 GB file from a local test server with Range support: 16 connections, network cut mid-way, resume completes, SHA-256 matches.
- Kill `sayld` during 5 active downloads; restart; all resume.
- A YouTube 1080p video downloads merged with audio; selecting 5 items of a 20-item playlist downloads exactly those 5.
- With capture on, clicking a download link in Chrome and Firefox puts the file in Sayl with the session cookies; the browser shows nothing; normal browsing is unaffected.
- A single-use link is completed via stream-through without a second request to the server.
- **Phase 1, hybrid engine (lab, with a test client attaching streams the way sayl-capture will):** each of these completes with a correct SHA-256:
  - a one-time link with its token in the path, advertising `Accept-Ranges` and an `ETag`, requested exactly once because the hint skips acceleration;
  - a session-bound link that rejects Range connections with 403, which finishes on the original stream and records the host in `HostPolicy`;
  - a normal Range-capable link, which is accelerated.
- **Phase 5, spool bound:** a capture that exceeds `capture_spool_max_bytes`, and one started with too little free space, each end in `needs_refresh` with no data loss.
- **Phase 5, Google Drive:** a file over 400 MB behind the virus-scan confirmation page completes, with a speed limit applied so it does not saturate the link.
- **Phase 5, logged-in download:** cookies and `Authorization` are forwarded and the file is correct, on a lab login server and one real site.
- **Phase 5, video playback:** a 10-minute 1080p HLS stream through the proxy has no added stalls compared with no proxy.
- `sayl capture uninstall` leaves no Sayl CA in any store and restores the previous proxy settings.
- Copying a supported URL triggers the notification within 1 s on X11 and KDE Wayland, within 2 s on GNOME Wayland.
- The UI renders correctly in Arabic RTL.
- A scheduled queue starts and stops on time and runs the post action.
- A server sending `filename="../../.bashrc"` results in a safe file inside `dest_dir`.
- **Phase 7, packages:** the .deb installs with apt in clean `debian:13`, `ubuntu:24.04`, and `ubuntu:22.04` containers. From the installed tree, `sayl doctor` reports no failure, `sayld` starts and runs its migrations, a download from a local server completes with the right SHA-256, a yt-dlp probe of a local page works, and sayl-capture starts. The extracted AppImage passes the same run through its `AppRun` on Ubuntu 22.04 and in `debian:13`, and `--appimage-extract-and-run sayl --help` works.
- **Phase 7, yt-dlp update:** against a local index, a newer version is verified, staged, and active after a restart; a wheel with a wrong hash, an older version, or a staged copy that fails to import leaves the bundled yt-dlp in use.
- **Phase 7, service:** the generated unit passes `systemd-analyze verify`; `sayl service install` twice leaves one unit, and `uninstall` removes it; against a real user manager, the installed .deb's unit starts sayld and `uninstall` stops it.

## Quality bar

- Type hints everywhere, mypy strict, ruff clean, >80% coverage on daemon logic.
- No blocking calls on the event loop. Graceful shutdown on SIGTERM.
- Structured JSON logs with redaction and rotation.
- Subprocess calls use argument lists, never `shell=True`.
- Sanitize filenames (strip path separators, control chars, reserved names; cap at 255 bytes).
