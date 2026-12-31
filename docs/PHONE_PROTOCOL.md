# The phone protocol

How Sayl Helper on a phone talks to `sayld`. `daemon/phone/` is one side, `android/` the other, and `tests/fake_phone.py` a third one that shares no code with either. Version 1.

## Who may talk

- Each side has one EC P-256 key and a self-signed certificate. There is no authority: a side is known by its **fingerprint**, the SHA-256 of its public key (SubjectPublicKeyInfo, DER) in base64url without padding, 43 characters.
- The computer's key is in `phone-identity.pem` in Sayl's data folder, mode 0600. The phone's is made in the Android keystore and cannot be read by anyone, this app included.
- The connection is TLS 1.3 with a certificate from both sides. The phone checks the computer's fingerprint during the handshake, before it says anything. The computer trusts only the certificates of paired phones.
- `sayld` listens on `phone_port` (6973) only while a phone is paired or a pairing code is on screen, and only on Wi-Fi, Ethernet, hotspot and USB interfaces with a private address. A connection from outside that interface's own network is dropped before the handshake.

## Pairing

`POST /phones/pairing` opens the door for one phone for five minutes and gives a link, which Settings, Phone shows as a QR code:

    sayl://pair?v=1&k=<fingerprint>&c=<code>&p=<port>&a=<addresses, comma-separated>&n=<name>

1. The phone asks its user to confirm, connects without a certificate, and checks `k`.
2. It sends `pair` with the code, its name and its certificate (base64 DER).
3. The computer checks the code (constant time, five guesses, then the code is void), stores the certificate and answers `paired`. The code is used up.
4. The phone connects again with its certificate and says `hello`.

A certificate must be EC P-256 and carry the same subject and issuer. Its signature is not checked, because some keystores leave a dummy there; every TLS handshake proves that the phone holds the key.

## Finding the computer

The phone tries the last known addresses first. If none answers, it looks for `_sayl._tcp` by mDNS, service name `Sayl <first 8 characters of the fingerprint>`. The announcement is only a hint: the fingerprint decides. `welcome` brings the current addresses each time.

## Frames

A 4-byte big-endian length, one byte for the kind, then that many bytes.

- Kind 0: a JSON object in UTF-8, at most 1 MiB.
- Kind 1: data, at most 256 KiB. Only on a line, see below; elsewhere it is ignored.

A frame over its limit, or of another kind, ends the connection.

## From the phone

The first message must arrive within 10 seconds and be `pair` or `hello`. Each message has a `type`.

- `hello` {`v`, `app`, `name`}
- `pair` {`v`, `code`, `name`, `certificate`}
- `add` {`links`: [{`id`, `url`}]}, 1 to 100 links. The phone makes the `id` (8 to 64 of `A-Z a-z 0-9 _ -`) once per share. Sending the same id again never adds the link again; it only asks what became of it.
- `pause` {`download`} and `resume` {`download`}, only for downloads this phone sent.
- `source` {`state`, `battery`, `charging`, `hot`, `network`, `left`}, after `welcome` and when something changed, at most once a second. Without it the phone lends nothing. `state` is `ok`, or why not: `off`, `battery`, `hot`, `roaming`, `saver`, `no_network` or `quota`. `battery` is a percentage. `network` is at most 12 characters, such as `4G`. `left` is how many bytes the phone still allows, or null for no limit.
- `line` {`v`}: the first message of a connection that is a line, instead of `hello`.
- `ping`, every 30 seconds. The computer hangs up after 90 seconds of silence.

There is no field for a file, a folder, a header or a cookie.

## From the computer

- `welcome` {`v`, `name`, `addresses`, `port`, `auto_start`}
- `paired` {`v`, `name`}
- `added` {`links`: [{`id`, `status`, `download` | `reason`}]}, after `add`, and by itself when someone answers a waiting link on the computer. `status` is `added`, `waiting` (for an answer on the computer), `dismissed` or `refused`. `reason` is `scheme`, `not_a_link`, `this_computer`, `too_long` or `too_many`.
- `queue` {`downloads`: [{`id`, `name`, `status`, `total`, `done`, `speed`, `eta`, `mine`, `error`}]}, after `welcome` and at most once a second when something changed. Unfinished downloads and those of the last seven days, at most 100. No links and no paths.
- `lines` {`count`}: please open this many lines.
- `pong`
- `error` {`code`}: `pairing_refused`, `bad_certificate`, `bad_message`, `version`, `not_paired`, `too_fast`, `not_yours`, `cannot_pause`, `cannot_resume`

Both sides ignore fields they do not know, and the phone ignores messages it does not know.

## The phone as an internet connection

A phone can fetch parts of a file over its mobile data for the computer. The computer cannot dial a phone, so it sends `lines` and the phone opens that many more connections with its certificate, each starting with `line`. One that nobody asked for is closed.

A line carries one request at a time:

1. The computer sends `get` {`url`, `headers`}. The phone does this GET over mobile data only, never over Wi-Fi, changes no header, and does not follow redirects.
2. The phone answers `reply` {`status`, `headers`}, then the body in frames of kind 1, then `end`. Or `failed` {`code`} at any point: `network`, `quota`, `refused`, or a `state` from above.
3. The line waits for the next `get`. Either side may close it: the computer after 30 seconds without work, or at once when it needs no more of an answer.

There is no window to manage: TCP slows the phone down when the computer does.

- The phone's limits win. It counts its own bytes and stops by itself; `left` only spares it requests it would refuse. The computer has a quota of its own, and uses the lower one.
- `headers` may hold the cookies and logins of the site, because this is the person's own phone. It keeps them in memory, forgets them when the answer ends, and never logs them.
- When the message channel ends, every line ends, and the parts under way go back to the other connections.

## Links

Accepted: `http`, `https` and `magnet`, up to 4096 characters, without spaces. Refused: `localhost`, loopback, link-local, unspecified and multicast addresses, and unusual spellings of an address, so a phone cannot reach what listens only on the computer. Devices on the home network are allowed: downloading from a NAS is normal use, and the phone is there already.
