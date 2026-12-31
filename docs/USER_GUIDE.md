# Sayl user guide

This guide covers installing Sayl, catching downloads from your browser, and every feature of
the app and the `sayl` command line. For a short overview, see the [README](../README.md).

## How Sayl fits together

- **sayld** is the background service. It owns every download, the queue, and all settings.
  It keeps running when you close the window, and it starts again with your desktop session.
- **The Sayl window** and the **`sayl` command** are two ways to control sayld. Anything one of
  them does shows up in the other at once.
- **sayl-capture** is a small proxy that sayld runs on 127.0.0.1 when capture is on. It hands
  browser downloads to sayld and lets everything else pass through untouched.

Where things live:

| What | Where |
| --- | --- |
| Settings file | `~/.config/sayl/config.toml` |
| API token (mode 0600) | `~/.config/sayl/token` |
| Database, logs, capture certificate | `~/.local/share/sayl/` |
| Downloads | your Downloads folder (`xdg-user-dir DOWNLOAD`), or a category's folder |

## Installing

See [Install](../README.md#install) in the README for the `.deb`, the AppImage, and running from
source. Then run:

```bash
sayl doctor
```

It checks `aria2c`, `ffmpeg`, a JavaScript runtime for YouTube, the tools capture needs, the
keyring, and your session type. Each line it marks as missing comes with the install command for
your distribution. With the AppImage, put `./Sayl_*_amd64.AppImage` in front of every `sayl`
command in this guide, for example `./Sayl_*_amd64.AppImage sayl doctor`.

### Running sayld

Opening the Sayl window starts sayld if it is not running. Behind the scenes it runs:

```bash
sayl service install     # enable sayld at login and start it now
sayl service status      # enabled? running? which sayld?
sayl service restart     # restart it
sayl service uninstall   # stop it and remove it from your session
```

`sayl service install` is safe to run again. If you moved the AppImage, it points the service at
the new location. sayld starts with your graphical session on GNOME and KDE, and with your login
on sway and other wlroots compositors, where it finds the display itself.

You can also run `sayld` in a terminal yourself. Stop it with Ctrl+C.

### The introduction

The first time, the window shows three ways to send downloads to Sayl: copying a link, which is on from the
start; your browser's Download button, which needs a certificate and is off until you agree; and an
Android phone. Close it if you like: all of it is in Settings, and Settings → About shows it again.

## Adding downloads

### From the window

Click **Add**, paste a link, and Sayl probes it: you see the size, which engine will handle it,
and whether it can resume. For a video page you also get the list of qualities. Choose a file
name, a folder, a speed limit, an optional checksum, and whether to send the cookies of a
browser you are logged in with.

### From the command line

```bash
sayl add https://example.com/file.iso
sayl add https://example.com/file.iso --dest ~/ISOs --limit 2000000 --checksum sha256:4f1c...
sayl add "magnet:?xt=urn:btih:..."
sayl add ~/Downloads/ubuntu.torrent
```

Useful options: `--filename`, `--paused`, `--referer`, and `--cookies-from-browser firefox`
(or `chrome`, `chromium`, `brave`, `edge`, `opera`, `vivaldi`). `sayl add --help` lists them all.

### Copying a link

With the clipboard watcher on (it is on by default), copying a link shows a notification with
**Download** and **Ignore this site**. Only `http`, `https`, `ftp`, and `magnet` links are offered,
the same link is not offered twice in 10 seconds, and links already in Sayl are skipped. Text a
password manager marks as secret is never read.

On GNOME under Wayland, Sayl checks the clipboard every 0.7 seconds, so the notification can
take up to 2 seconds. Settings → Clipboard shows which watcher is in use, and holds the list of
ignored sites.

### The drop target

Settings → Downloads → **Show the floating drop target** opens a small window you can drop links onto
from any application.

## Catching browser downloads (capture)

Capture works without a browser extension: your browser talks to a proxy on your own machine,
and when a response is a file download, the proxy hands it to sayld instead of the browser.
Normal browsing, video playback, and logins go through unchanged.

**In the app:** Settings → **Browser capture**, or the tray menu. The first time, Sayl explains what
the certificate lets it see and asks before it installs anything. The line under the switch says
whether capture is on, off, or missing something. **Remove capture completely** undoes all of it.

**In a terminal:**

```bash
sayl capture install-ca   # create this machine's certificate and trust it
sayl capture enable       # start the proxy and point the desktop proxy setting at it
sayl capture status       # running? which stores trust the certificate?
sayl capture disable      # stop the proxy and restore your previous proxy setting
sayl capture uninstall    # all of the above, and remove the certificate everywhere
sayl capture passthrough  # hosts Sayl never opens; --add HOST, --remove HOST
```

- `install-ca` trusts the certificate in Chrome and Firefox (through their certificate
  databases, which needs `certutil` from `libnss3-tools`), and in the system store, which asks
  for your password. Pass `--no-system` to skip the system store.
- The certificate is generated on your machine, its private key is readable only by you, and it
  never leaves the machine.
- `enable --no-system-proxy` starts the proxy without touching the desktop setting, if you
  prefer to point a browser at `127.0.0.1:6972` yourself.

**Only browsers use it.** On GNOME, Sayl sets the desktop proxy to *automatic* with a small
proxy auto-config (PAC) file that sayld serves. Browsers follow it; terminals, `curl`, `git`,
package managers, and API clients do not, because GNOME Terminal exports `https_proxy` only in
*manual* mode. If the proxy stops, the PAC file sends browsers direct, so browsing never breaks.
Sayl adds no firewall (nftables/iptables) rules and no hosts entries. When sayld stops, crashes, or
is killed, the previous setting comes back at once. Removing the package, or running
`sayl service uninstall`, does the same and also removes the certificate.
If a terminal opened while an older Sayl used manual mode still has `https_proxy` set, open a new
terminal.

**Passthrough hosts.** A passthrough host is never decrypted: the proxy reads the host name from
the TLS hello and forwards the encrypted connection to the real server unchanged, so clients see
the real certificate. Built in: `anthropic.com`, `claude.ai`, sign-in and payment sites, and a few
clients that accept no other certificate, all with their subdomains. Downloads from GitHub, PyPI,
npm, Docker and the rest are still captured. Add more in
`capture_passthrough` in `config.toml` (an entry covers its subdomains; `*` globs), or in
Settings. A site that refuses Sayl's certificate with an "unknown CA" error is skipped for a
while: a day, or ten minutes when a program refuses every site. `sayl doctor` checks the proxy, the certificate, and that
`api.anthropic.com` passes through untouched.

A captured download keeps the browser's own connection, so links that work only once still
complete. When a server allows it, Sayl adds more connections to speed the rest up.

**What cannot be captured:** downloads a page assembles with JavaScript (`blob:` and `data:`
links, as on MEGA) and DRM-protected streams. The browser keeps handling those.

### Videos while you browse

When capture is on and you play a video on a supported site, a small bar offers the available
qualities. Turn it off in Settings → Downloads → **Offer videos I play in a floating bar**.

## Several internet connections

Sayl can fetch one file over Wi-Fi, a cable and a phone at once and add up their speeds. It does so
on its own only when two or more connections are unmetered and go to different internet lines.
Otherwise downloads work as before.

**In the app:** open **Internet connections**. Each card shows the kind, speed, data used and a
switch. Under **Rules** you set a quota, a speed cap, a priority and the largest share of one file.
The add dialog can override this for one download.

**From the command line:**

```bash
sayl sources                                  # what was found, and why it is or is not used
sayl sources mode always                      # auto, always, or off
sayl sources set usb0 --on --quota 500M       # a metered connection needs a quota
sayl add URL --swarm                          # or --no-swarm
sayl add URL --sources wlan0,usb0 --source-quota 200M
```

A phone tethered over USB or as a hotspot counts as metered. The server must support partial
requests and state which version the file is; otherwise Sayl uses one connection and says why.
A VPN that carries all traffic, or an outbound proxy, also means one connection.

### Mirrors

Many projects keep their large files on several servers. When a site names its mirrors, Sayl tries
up to twelve, and fetches parts from the four fastest together with the site itself. This also works
with one internet connection. The details of a download list the mirrors and their speeds.

It applies to disk images, packages and archives of 20 MB or more, and only when the site publishes
a SHA-256 or SHA-512 hash, because that is what proves a mirror's bytes. A mirror that served
something else is dropped, and its parts are fetched again. Mirrors never get cookies, logins, or
the page you came from. Downloads with a login or a source quota, over a VPN, a proxy or a metered connection do not
use them.

Switch it off under **Internet connections → Mirrors**, or with:

```bash
sayl sources mirrors off
sayl add URL --no-swarm    # for one download
```

## Your phone

With **Sayl Helper** on an Android phone (Android 10 or newer) you share a link in any app and it
downloads on the computer.

1. Install the APK from Sayl's release page.
2. On the computer open **Settings → Phone** and press **Pair a phone**. In a terminal:
   `sayl phone pair`.
3. In the app, scan the code. Both must be on the same network. The code works once, for five
   minutes.

Then, on the phone, tap **Share → Send to Sayl**. One share can hold many links. The computer shows
the add dialog; further links wait in a bar at the top of the window. Turn on **Start its links
at once, without asking here** for a phone to skip the question.

The app shows the computer's downloads, and pauses and resumes the ones it sent. If the computer is
off or you are out, links wait on the phone. It tries again about every 15 minutes, and at once when
you open the app.

```bash
sayl phone                   # paired phones and waiting links
sayl phone accept            # download what waits
sayl phone set ID --auto     # start its links right away
sayl phone rm ID             # the phone can no longer connect
```

**Lend the phone's mobile data.** Switch on **Lend mobile data to the computer** in Sayl Helper and
set a limit for each day and month. Sayl then offers the phone as one more connection, even while the
phone is on your Wi-Fi. For a link that works only on the phone's network, choose the phone under
**Download through a phone** when you add it. The phone stops by itself at its limit, while roaming
(unless you allow it), on Data Saver, below 20% battery, and when it is hot.

```bash
sayl sources                       # the phone, its battery and what was used
sayl sources set PHONE --on --quota 1G
sayl add URL --through PHONE       # the phone fetches the whole file
```

**What is open on the network:** `sayld` listens on port 6973 only while a phone is paired or a code
is on screen, and only on your local network. Phones you did not pair cannot get in. With a firewall,
allow that port from your own network. Another port: `phone_port` in `config.toml`.

## Guests

A friend can help with a big download from their browser, with nothing to install.

1. Open **Internet connections → Invite a guest**, set a limit for each guest, and show the code. In
   a terminal: `sayl guest invite --quota 500M`.
2. Your friend joins your network, scans the code with the camera, and presses **Start helping**.
3. Add the download. Guests join files of 20 MB and more by themselves, also ones already running
   over several connections.

The code works for ten minutes and for up to 16 guests. The page must stay open with the screen on.

- **Is it faster?** Only if the guest has internet of their own, such as mobile data next to Wi-Fi, or
  if the server limits the speed of each connection. Guests on your Wi-Fi share your line.
- **Which files?** Only ones whose hash is known, because Sayl does not trust a guest's bytes: the
  website states it (Hugging Face does) or you enter it when adding. The website must also let other
  pages read the file. `sayl info ID` says why guests did not help.
- **What do guests see?** The links they help with. Never cookies, logins, or downloads that need them.
- **Wrong bytes?** Sayl fetches those parts again itself and removes the guest who sent them.

```bash
sayl guest                   # who is helping, and the open invitation
sayl guest quota NAME 2G     # change a guest's limit
sayl guest kick NAME         # send a guest away; the code ends too
sayl guest stop              # everybody out
```

**What is open on the network:** port 6974, only while a code is open or a guest is there, and only on
your local network. With a firewall, allow that port from your own network. Another port:
`guest_port` in `config.toml`.

## Videos, audio, and playlists

Sayl downloads from video sites with yt-dlp.

```bash
sayl add "https://www.youtube.com/watch?v=..." --format "bestvideo[height<=1080]+bestaudio"
sayl add "https://www.youtube.com/playlist?list=..." --items 1-3,7
sayl add "https://..." --audio-only
sayl add "https://..." --subtitles en,ar
```

If the file Sayl gets is worse than what you asked for (a lower height, a missing audio track),
the download still completes but carries a warning, which `sayl info <id>` and the window both
show.

YouTube needs a JavaScript runtime such as Deno; `sayl doctor` tells you whether one is found.

### yt-dlp updates

Sites change often, and yt-dlp follows them. Sayl checks PyPI for a newer yt-dlp ten minutes
after it starts and once a day. A new version is verified against PyPI's SHA-256 hashes, tested
in a separate process, and used the next time sayld starts.

```bash
sayl ytdlp status    # the version in use, the bundled one, and any update waiting
sayl ytdlp update    # check now
sayl service restart # start using a downloaded update
```

Turn automatic updates off in Settings → yt-dlp, or with `sayl config ytdlp_auto_update false`.
If an update ever fails to load, Sayl falls back to the version it shipped with.

## Managing downloads

```bash
sayl ls                     # all downloads
sayl ls --status downloading
sayl info 4c67              # any unique start of an id works
sayl pause 4c67
sayl resume 4c67
sayl rm 4c67                # forget it; a finished file stays on disk
sayl watch                  # live events
sayl watch 4c67             # until that download finishes
```

### Expired links

When a link expires mid-download, the download waits in **Link expired**. Get a fresh link from
the site and give it to Sayl; it continues from the same byte:

```bash
sayl refresh 4c67 "https://new-link..."
```

### Checksums

Give a checksum when you add a download (`--checksum sha256:...`, or the hex alone) and Sayl
checks it when the download ends. You can also check a finished file later:

```bash
sayl verify 4c67 sha256:4f1c...
```

md5, sha1, sha224, sha256, sha384, and sha512 are supported. A mismatch keeps the file and marks
it.

## The queue and the scheduler

By default up to three downloads run at once (**Settings → Downloads**). Failed
downloads are retried up to five times with growing delays.

```bash
sayl queue status
sayl queue stop     # start nothing new and pause running downloads
sayl queue start    # resume what `stop` paused and continue the queue
```

Captured browser downloads keep going when you stop the queue: the browser connection cannot
wait.

### Speed limits

Set a global limit in Settings → Downloads or with `sayl config speed_limit 2000000` (bytes
per second, 0 for none), and a per-download limit in the details panel or with `--limit`.

### Schedules

A schedule uses five crontab fields and does one of three things:

```bash
sayl schedule add night "0 2 * * *" start_queue
sayl schedule add morning "0 8 * * 1-5" stop_queue
sayl schedule add slow-days "0 9 * * 1-5" speed_limit --limit 500000
sayl schedule add overnight "0 1 * * *" start_queue --after shutdown
sayl schedule ls
sayl schedule run night     # run one now
sayl schedule rm night
```

`--after shutdown`, `suspend`, or `command --command "notify-send done"` runs once the queue
that schedule started is empty. You get 60 seconds to cancel it with `sayl queue cancel`.

### Power cuts and data bundles

Open **Timetable and power** (the calendar button in the main window), or use `sayl power`.

- **Power cuts.** Add them by day of the week or by date, or import a calendar (`.ics`). Sayl pauses
  five minutes before a cut, writes everything to the disk, and goes on two minutes after it. On a
  laptop it also notices when the power comes back early or late.
- **Download windows.** Hours with their own speed limit and internet connections, such as a night
  bundle. Choose what happens at all other times: run, run slower, only on connections without a
  data limit, or wait.
- **Battery.** Sayl pauses when the battery is low, and if you want, whenever the computer is on
  battery.

The list, the tray menu and `sayl power` say why downloads wait and until when. **Download anyway**
goes on at once, this time only.

```bash
sayl power                                             # why downloads wait, windows, cuts
sayl power cut add 18:00-20:00 --days sun-thu
sayl power cut import outages.ics
sayl power window add 01:00-07:00 --limit 0 --name "Night bundle"
sayl power set --outside pause                         # download only in the windows
sayl power anyway
```

Everything runs on your computer's clock. Other programs can tell Sayl about cuts:
see [POWER_SCHEDULE.md](POWER_SCHEDULE.md).

## Categories

Six categories come ready: Compressed, Documents, Music, Video, Programs, and Disk images. A
download is matched by its file extension (then its type) when it is added, and goes to the
category's folder unless you chose another. Add, edit, reorder, or delete categories in
Settings → Categories. A category without a folder uses your default download folder.

## After a download

Open **After a download** (the folder button in the main window), or use `sayl after`.

- **Checksums.** For a file of 1 MB or more, Sayl looks for a checksum that the site publishes and
  verifies the file. The details panel shows the result and where the checksum came from.
- **Sorting rules.** Move files into folders by type, site, size or name. The first rule that fits
  counts. Look at the preview first: it moves nothing. A download whose folder you chose yourself
  stays there.
- **Unpacking.** Off until you switch it on. Or press **Unpack here** in the details of one archive.
  The archive can go to the trash afterwards.
- **Undo.** The list at the bottom of the page shows what was done, with a button to take it back.

```bash
sayl after rule add ~/ISOs --type iso,img --min-size 100M --name "Images"
sayl after preview                                     # what the rules would do
sayl after sort                                        # do it
sayl after set --unpack --trash-archive
sayl after log
sayl after undo 12
sayl unpack 3f2a91c0
```

The rule format, the limits for archives, and what is never moved: [RULES.md](RULES.md).

## Batch downloads and the site grabber

```bash
sayl batch "https://example.com/photos/img[001-120].jpg"
sayl batch "https://example.com/part[a-f].zip" "https://example.com/vol[1-9:2].pdf"
sayl batch --file links.txt --dest ~/Batch
```

Number ranges keep their zero padding, letter ranges keep their case, and `:step` skips. Several
ranges in one link multiply out (up to 10,000 links).

The grabber crawls one site and lists the files it finds, without downloading anything until you
choose:

```bash
sayl grab https://example.com/files/ --ext pdf,zip --depth 2
sayl grab https://example.com/files/ --ext pdf --min-size 1000000 --queue --dest ~/Papers
```

It stays on the starting host, honours `robots.txt`, and reads at most 2,000 pages.

## Torrents

Magnet links and `.torrent` files go to aria2. After a torrent completes, it seeds in the
background until a share ratio of 1.0 or 60 minutes, whichever comes first (`bt_seed_ratio` and
`bt_seed_minutes` in `config.toml`).

## Network settings

### Outbound proxy

To send Sayl's own connections through a proxy, set it in Settings → Outbound proxy or:

```bash
sayl config outbound_proxy "socks5://user:password@host:1080"
sayl config outbound_proxy ""     # connect directly
```

`http`, `https`, `socks5`, and `socks5h` proxies are supported. The password is never logged.

### Site logins

For sites that ask for an HTTP username and password:

```bash
sayl creds set files.example.com me --password-stdin < password.txt
sayl creds ls
sayl creds rm files.example.com
```

The password is stored encrypted and never leaves sayld: neither the window nor `sayl creds ls`
can show it. It is sent only to that host, never to a site a link redirects to.

## Other programs

A dashboard or a script on the same computer can show what Sayl does. Under **Settings → API access for
other programs**, type its name, choose whether it may only read or also add, pause and resume, and copy
the token. It is shown once. In a terminal: `sayl token create Hearth`, with `--control` to let it
control; `sayl token` lists the tokens, and `sayl token revoke Hearth` stops one at once.

Such a program sees file names, sites, progress and speeds. It does not see links, folders, settings or
logins. How to use the token is in [API.md](API.md).

## History and statistics

```bash
sayl history export history.json
sayl history import history.json   # never starts anything; known downloads are skipped
sayl stats
```

The export has links, names, folders, sizes, and statuses, but never cookies, headers,
passwords, or settings. The window's statistics page shows the last 30 days, the busiest hosts,
and totals per category.

## Settings reference

Settings you change from the window or with `sayl config <key> <value>`:

| Key | Meaning |
| --- | --- |
| `speed_limit` | Global limit in bytes per second, 0 for none |
| `max_concurrent` | Downloads running at once, 1 to 20 |
| `max_retries` | Tries after a failure, 0 to 100 |
| `download_dir` | Folder for new downloads, `""` for the usual one |
| `clipboard_enabled` | Watch the clipboard for links (`true`/`false`) |
| `clipboard_ignore` | Hosts or globs never offered from the clipboard |
| `outbound_proxy` | Proxy for Sayl's own connections, `""` for direct |
| `ytdlp_auto_update` | Check for yt-dlp updates (`true`/`false`) |

`sayl config` alone prints them all.

`~/.config/sayl/config.toml` holds what sayld reads at start (restart it after a change):

| Key | Default | Meaning |
| --- | --- | --- |
| `port` | `6971` | API port on 127.0.0.1 |
| `capture_port` | `6972` | Capture proxy port on 127.0.0.1 |
| `capture_passthrough` | `[]` | Extra hosts never intercepted, e.g. `["github.com", "*.corp.test"]` |
| `download_dir` | Downloads folder | Default folder for new downloads; Settings comes first |
| `max_concurrent` | `3` | Downloads running at once; Settings comes first |
| `max_retries` | `5` | Retries for a failed download; Settings comes first |
| `connections` | `16` | Connections per download |
| `bt_seed_ratio` | `1.0` | Seed a finished torrent up to this ratio |
| `bt_seed_minutes` | `60` | or for this long |

## Moving to another machine

`sayl settings export settings.json` writes your preferences, categories and schedules, and
`sayl settings import settings.json` applies them. The same buttons are in Settings → Settings
file. The file never holds logins, passwords or a proxy password, and does not turn capture on. An
import adds and updates, and never deletes. Schedules that run a command arrive switched off.
`sayl history export` and `sayl history import` do the same for the download list.

## Troubleshooting

`sayl doctor --fix` first. [Troubleshooting](TROUBLESHOOTING.md) covers the rest: certificate errors in
terminal programs, downloads or links that do not arrive, a sayld that does not run, videos, and phones.
