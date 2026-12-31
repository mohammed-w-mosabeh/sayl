# Troubleshooting

Start with this, in a terminal or under Settings → **Diagnostics** → **Repair**:

```bash
sayl doctor --fix
```

It checks the tools Sayl needs, your session, and everything browser capture touches. `--fix` undoes
what Sayl itself left behind and needs no administrator password. For the rest it prints what to do.
With the AppImage, write `./Sayl_*_amd64.AppImage sayl` instead of `sayl`.

## Terminal programs fail with SSL or certificate errors

**You see:** `unable to get local issuer certificate`, `self-signed certificate in certificate chain` or
`SSL certificate problem` from `curl`, `git`, `pip`, `apt`, `npm` or another command-line tool, or
`Connection refused` for `127.0.0.1:6972`.

**Why:** these programs were sent through Sayl's capture proxy, which is meant only for browsers. Sayl
1.0.0 set the desktop's proxy to *manual*, and GNOME Terminal passes a manual proxy on to every shell as
`https_proxy`. Later versions use an automatic setting that only browsers follow.

1. Update Sayl if you have 1.0.0 (Settings → About names the version).
2. Run `sayl doctor --fix`.
3. **Open a new terminal.** One that is already open keeps the old variables. To clean it instead:

   ```bash
   unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY
   ```

4. Check who signs the connection:

   ```bash
   curl -vI https://api.anthropic.com 2>&1 | grep issuer
   ```

   The issuer must be a public authority. If it says `Sayl local CA`, the shell still goes through Sayl:
   `env | grep -i proxy` shows by which variable. If a line in `~/.bashrc`, `~/.profile` or
   `/etc/environment` sets it, Sayl did not write that, and you have to remove it yourself.

**`NO_PROXY` seems to be ignored:** many tools read the lowercase `no_proxy` first. `sayl doctor` says when
one hides the other.

**It stays broken:** `sayl capture uninstall` turns capture off, restores the proxy setting and removes the
certificate everywhere. If the errors go on after that, in a new terminal, Sayl is not the cause.

## One site or program refuses the certificate

Some programs accept only the certificate they know. The first connection fails, then Sayl leaves that
host alone, for a day, or for ten minutes if a program refuses every site. Try again once. To leave it
alone for good, add it under Settings → Browser capture, or:

```bash
sayl capture passthrough --add example.com
```

## Browser downloads do not arrive in Sayl

- `sayl capture status`: capture must be on, and the certificate trusted by the browser you use.
- Restart the browser after setting capture up. A browser with a proxy setting of its own does not follow
  the desktop's.
- If no browser could be given the certificate, install `certutil` (`libnss3-tools` on Debian and Ubuntu).
- Files a page builds itself (`blob:` and `data:` links, such as MEGA) cannot be captured. The browser
  downloads those.

## Copied links are not offered

- Settings → Clipboard shows the watcher. "Not available in this session" means `sayld` cannot see your
  display: run `sayl service install` from a terminal in that session.
- On GNOME with Wayland it can take 2 seconds.
- On i3 and similar X11 window managers, add the two lines from the [README](../README.md).
- Links from an ignored host, and links already in Sayl, are not offered.

## The window says sayld is not running

```bash
sayl service status
journalctl --user -u sayld -n 50
```

If you moved the AppImage, `sayl service install` points the service at the new place.

## Downloads wait and do not start

The bar above the list, and the tray menu, say why: the queue is stopped, a power cut is coming, the
battery is low, or you are outside a download window. **Download anyway** goes ahead once; the timetable is
under **Timetable and power**.

## A download is slower than the connection

- Look for a speed limit: in Settings → Downloads, for the download itself, or in a download window.
- Some servers allow one connection per file. The details then say "Single connection".
- Several connections, or mirrors, are used only under the conditions in the
  [user guide](USER_GUIDE.md#several-internet-connections).

## Videos

- **"n challenge solving failed", or YouTube offers only low qualities:** install a JavaScript runtime
  (`sayl doctor` names the command) and run `sayl ytdlp update`.
- **"Protected content":** the site uses DRM. Sayl does not download it, and never will.

## The phone does not connect

- Both must be in the same network. Guest Wi-Fi often keeps devices apart.
- With a firewall, allow TCP port 6973 from your own network, and 6974 for guests.
- The pairing code works once, for five minutes. **New code** makes another.
- Remove the phone on the computer and pair it again if it was reinstalled.

## Report a problem

Include the output of `sayl doctor` and the end of `~/.local/share/sayl/sayld.log`. The log holds no cookies,
passwords or contents, but it can name sites and files: read it before you share it.
