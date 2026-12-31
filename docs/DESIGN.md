# Design notes

## Swarm: one file over several connections

`daemon/swarm/`: `interfaces.py` and `netlink.py` find the connections, `source.py` is all the
scheduler knows about one, `local.py` is a network card of this computer, `scheduler.py` splits
the file, `engine.py` probes, writes and resumes, `manager.py` applies the person's rules.

### Privilege

A socket has to leave through a chosen interface. The options were:

| Option | Needs | Trade-off |
| --- | --- | --- |
| `SO_BINDTODEVICE` as a normal user | Linux 5.7 or newer | Nothing to install. Allowed once per socket, before it connects, which is all Sayl does |
| `cap_net_raw` on a helper | A file capability, set as root | Works on older kernels, but adds a privileged binary that could also sniff packets |
| Bind the source address, add policy routing | Root, and routing rules per interface | Changes the machine's routing and breaks when addresses change |
| Run as root | Root | Never |

Choice: the first. Every supported distribution ships a newer kernel. No capability, no rule,
no helper. One case it cannot solve: with `rp_filter=1` the kernel drops answers arriving on an
interface that is not the best route. Sayl reports that interface as `strict_filter` and leaves the
setting alone.

`tc`, namespaces and `sysctl` appear only in tests.

### Names

Each source asks its own link's DNS servers through a socket bound to that link, so a CDN answers
for the line that will fetch. Names that only the system can resolve go to the system.

### The scheduler

Each connection claims a chunk sized for about four seconds of its own speed, between 1 and
32 MiB. When nothing is left to claim, it takes the tail of the slowest chunk, or races for it if
the rest is too small to split. A failed chunk goes back at once. A metered source is a booster:
it has a hard quota and a largest share of one file.

### Safety

- Every source must report the same length and validators, or Sayl uses one connection and says why.
- If the validators change during a download, it stops.
- A user's hash or a hash the server states is checked at the end.
- Cookies and authorization go only to trusted sources and only to their own host. They are never
  written to the resume state.

## Mirrors

`daemon/swarm/mirrors.py` reads where else a file is, `mirror_source.py` makes a mirror a source and
finds the fastest, `engine.py` joins them to the download. Tests: `tests/test_mirrors.py`,
`test_mirror_source.py`, and `test_mirror_downloads.py` with real local servers.

- **Finding them:** `Link: rel=duplicate` and `rel=describedby` (RFC 6249), then `<link>.meta4` and
  `<link>.metalink` (RFC 5854 and version 3), then a list the project publishes (Arch Linux). Only
  links whose name ends like a disk image, package or archive are asked about.
- **Without a mirror or a strong hash** the download goes to aria2 as before, with no note. The cost
  is the first 64 KiB and a few small requests, at most 8 seconds.
- **Choosing:** 256 KiB from up to twelve mirrors, four at a time. Size and first bytes have to
  match. The four that would finish the file soonest join while the site is already sending, so a
  slow mirror cannot delay the start.
- **Trust:** a mirror is a stranger, like a guest. What it brought is marked in the database until the
  hash of the whole file is right, also over a restart. If it is wrong, the pieces that a metalink
  shows to be wrong are fetched again from the site, then, if that is not enough, everything that
  came from strangers. Whoever brought other bytes is not used again until `sayld` restarts.
- **Limits:** a mirror uses the connection's own speed limit and quota, and four connections at most.
  A site on the internet cannot name a mirror inside the person's network.

## Tokens for other programs

`/v1` (`daemon/api_v1.py`) is a separate, small API. The tokens in `daemon/tokens.py` open it and nothing
else: every other route asks for the app's own token, so a route added later is closed to them unless
somebody decides otherwise. `tests/test_tokens.py` goes through the whole published schema to check it.

- The answers have models of their own. A new column of `Download` does not reach `/v1` by accident.
- Only a SHA-256 of a token is stored. It has 256 random bits, so a slow hash would add nothing.
- The event stream checks the token before every message, so revoking one closes its connections.
- `RejectWebOrigins` guards the whole API: a foreign `Origin`, or a `Host` that is not this computer
  (DNS rebinding), gets 403 before a token is looked at.
- `daemon/inputs.py` holds the types that check links, headers, texts and rates for the whole API.

## Guest mode

A friend's browser fetches ranges and passes them on. Code: `daemon/guest/`. Tests:
`tests/test_guest.py`, and `poc/lab/guests.py` with real browsers.

### Getting in

- `sayld` serves a page on `guest_port` (6974), on private addresses of the local network only, while
  an invitation is open or a guest is there. Two minutes after neither, it closes.
- The link is `http://<address>:<port>/#<code>`. Browsers do not send a fragment, so the code is in no
  request line or log. It works for 10 minutes; a new code replaces it.
- A connection from outside the interface's own network, a foreign `Host`, or a WebSocket with a
  foreign `Origin` is refused. That also stops DNS rebinding.
- The page is plain HTTP: no browser trusts a certificate for a private address. Someone who can
  listen on the network could take the code and join. They could then offer bytes, which are checked,
  and see the links that guests help with.

### Protocol

One WebSocket for each guest. Text frames hold JSON with a `type`; unknown or malformed ones end the
connection.

- Page to Sayl: `look` (code), `join` (code, name), `back` (session, after a reload), `reply` (id,
  status), `end` (id), `failed` (id, reason), `ping`.
- Sayl to page: `offer`, `joined` (session, quota), `get` (id, url, start, end), `cancel` (id), `ack`
  (id, bytes), `pong` (used, quota), `bye` (reason).
- Binary frames: 4 bytes of request id, big endian, then up to 256 KiB of the file. At most 2 MiB of
  one answer may be unacknowledged; more ends the connection.

### Which files

- `allows_origin` asks the website from the computer first, with the page's `Origin`, and follows
  redirects the way a browser does (the origin becomes `null` after the second site). Then each guest
  must return the same first bytes as the computer's own connection.
- Never shared: a link with a login, token or signature in it, a link to this computer, a download with cookies or
  authorization. Other request headers are not sent to guests.
- One connection of the computer's own always takes part.

### Not trusting guests

- A guest helps only when a hash is known: the person's, or one the server states.
- The parts that guests brought are remembered, also across a restart. If the finished file does not
  match, exactly those parts are fetched again without guests, and the file is checked again. A guest
  whose bytes were different is shown out.
