# Security review

Done on 2026-12-30, before the release that follows 1.0.0, by reading the code and with scanners. It was
done by the same assistant that wrote most of the code, so it does not replace an independent review.

Not read line by line: the accelerating engine and Swarm outside their handling of headers and redirects, and the
screens of the phone app. Nobody attacked a running Sayl over a network.

## Found and fixed

| Severity | What | Fix |
|---|---|---|
| High | **An archive could leave a link outside its folder.** With `a -> ../../x` and then `a/evil`, the second link was made through the first, for example in `~/.config/autostart`. The archive was refused, but only afterwards, and the link stayed. Needed unpacking to be on, or **Unpack here**. | No link is made below another link. Tested with the archive that did it. |
| High | **Cookies and typed logins went along on redirects to other hosts.** aria2 sends its headers again on each redirect. Sayl kept back only logins saved in Settings. | A link with a cookie or login is followed by Sayl first; at the first step to another host, aria2 starts there without them. |
| Medium | **A small tar could use up the memory.** Python reads long names and extra fields into memory at the size the file claims. | At most 1 MB each. |
| Low | A log line with several cookies hid only the first. No line that logged cookies was found. | The rest of the line is hidden. |
| Low | The certificate was not added to, or removed from, the profile folder that Firefox uses for new profiles since version 147, `~/.config/mozilla/firefox`. | Both folders are searched. |

Neither High problem is known to have been used. The unpacking one is in no release. The cookie one is in
1.0.0.

## Read, and found in order

- **Capture proxy:** listens on `127.0.0.1` only, checks the certificates of sites, and passes its
  exceptions through unopened.
- **Certificate key:** made on each computer, mode 0600, not logged. It cannot sign for the hosts in
  `API_BYPASS`.
- **Local API:** `127.0.0.1` only, with a token; refuses web origins and other host names. `/v1` tokens are
  stored as hashes and open nothing else. The PAC file has a secret in its path instead of a token.
- **Phone link:** TLS 1.3 with a pinned key on both sides. The pairing code works once, for five minutes, and
  five wrong guesses close it. A phone can send links, and pause or resume what it sent; it names no files. A
  phone that lends its data fetches web links only, and nothing on the phone itself.
- **Guest page:** only while guest mode is on, only for the local network, by address only. Guests get
  no cookies, logins or signed links, and a hash checks what they send.
- **Unpacking:** apart from the above, no paths outside, no devices, nothing overwritten, and limits on
  size, number and time.
- **Sorting rules:** can only name a folder that is not hidden. Patterns run in a process with a time limit.
- **Settings files:** a schedule that runs a command arrives switched off.
- **Desktop app:** no scripts from elsewhere, and few rights. It opens folders only, never files.
- **Logs:** links are cut to host and path; tokens, cookies and logins are hidden.

## Accepted

- **The guest page is plain HTTP.** No browser would trust a certificate of ours. Somebody listening on the
  network could join as a guest, and then only offer bytes, which are checked.
- **A redirect that only a GET shows.** Sayl asks with HEAD, so that links which work once are not used up. A
  site that answers HEAD and GET differently could still lead aria2 elsewhere with its own cookie.
- **Refreshing a link keeps the cookies** of the old one, also when the new link is on another host.
- **An `Authorization` header typed for a video page** goes to yt-dlp, which may send it to every host of
  that video.
- **yt-dlp updates come from PyPI** and are checked against the hash PyPI gives, so PyPI is trusted. They can
  be switched off.
- **Another program of the same user** can read Sayl's token and files. Linux does not separate them.

## Dependencies

Checked with `pip-audit`, `pnpm audit`, and the OSV database for the Rust and Android packages. Updated:
filelock, virtualenv, undici, parse5, vite, cross-spawn, semver, serde_json, url, zbus, zvariant, cookie, Guava.

Left, because no fixed version can be used yet:

| Package | Why it stays | Reach |
|---|---|---|
| tornado 6.5.10 (4 reports) | mitmproxy 12.3.1 allows nothing newer | Only mitmproxy's web page uses it. Sayl never loads it; a test checks that. |
| minimatch 10 (2, moderate) | ESLint's rules ask for it | Development only |
| glib 0.18 (moderate) | Tauri 2 uses GTK 3 | Only through one iterator that Sayl's code does not use |
| chrono, proc-macro-error, zbus_names, zvariant, zvariant_derive | Reported as unmaintained, not as unsafe | Come with Tauri and its plugins |

## Semgrep

76 reports from `p/default` and `p/security-audit`, none of them a problem in Sayl:

- 45 ask for GitHub Actions by commit instead of by tag. Worth doing.
- "Insecure WebSocket" is the local API and the guest page. "Weak key" is EC P-256, which is not weak.
- `mirrors.py` reads XML with the standard library: it refuses files with a DTD and limits their size.
- "Exported activity" is the share target and the start screen of the phone app, which have to be.
- The rest is in test tools, or advice to wait before taking new package versions.
