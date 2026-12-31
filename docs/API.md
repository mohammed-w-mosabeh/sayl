# The API for other programs

A program on the same computer, such as a dashboard, can show what Sayl does and, if you allow it,
add, pause and resume downloads. This page describes `/v1`, the part made for that. The schema is in
[`openapi.json`](openapi.json), under the paths that begin with `/v1`.

Within v1, fields and events may be added. None is renamed or removed, so ignore what you do not know.

## Getting in

The address is `http://127.0.0.1:6971`, or the `port` in `~/.config/sayl/config.toml`. Sayl listens on
this computer only.

1. Make a token: **Settings → API access for other programs**, or `sayl token create Hearth`. It is
   shown once. Sayl keeps only a hash of it.
2. Send it with every request: `Authorization: Bearer sayl_…`

| Token | May |
| --- | --- |
| Read | `GET` under `/v1`, and `/v1/events` |
| Read and control (`--control`) | Also add, pause and resume |

A token opens nothing outside `/v1`. Revoke it in the same place, or with `sayl token revoke Hearth`. It
stops at once, and open connections are closed.

Do not use the token in `~/.config/sayl/token` for other programs. It opens everything.

**From a web page:** not possible. Requests with a web `Origin`, or with a `Host` other than
`127.0.0.1`, `localhost` or `[::1]`, get 403, even with a valid token. A dashboard has to ask from its
server, which also keeps the token out of the browser.

## What it does not tell

No links, only the site's host name. No folders, settings, cookies, logins or phone details. In error
texts, links and folders are replaced by `[hidden]`. File names are shown.

## Endpoints

| Request | Token | Answer |
| --- | --- | --- |
| `GET /v1/status` | read | All a dashboard card needs |
| `GET /v1/downloads?state=&limit=` | read | Downloads, the newest first. `limit`: 1 to 500, else 100 |
| `GET /v1/downloads/{id}` | read | One download |
| `POST /v1/downloads` | control | 201 and the new download |
| `POST /v1/downloads/{id}/pause` | control | The download |
| `POST /v1/downloads/{id}/resume` | control | The download. Also tries a failed one again |
| `WS /v1/events` | read | See below |

### Status

```json
{
  "version": "1.0.0",
  "speed": 5242880,
  "queue": {"running": true, "hold": "", "hold_until": null},
  "counts": {"queued": 2, "probing": 0, "active": 1, "paused": 0, "completed": 40,
             "failed": 1, "canceled": 0, "needs_refresh": 0},
  "active": [{
    "id": "5f0c…", "name": "debian.iso", "site": "cdimage.debian.org", "status": "active",
    "total_bytes": 660602880, "done_bytes": 330301440, "speed": 5242880, "eta": 63,
    "error": "", "created_at": "2026-12-29T14:00:00Z", "finished_at": null
  }],
  "sources": [{"name": "wlan0", "kind": "wifi", "state": "ok", "metered": false, "speed": 5242880}],
  "schedule": {
    "speed_limit": null,
    "next_cut": "2026-12-30T01:00:00Z",
    "next": [{"name": "Night", "action": "start_queue", "at": "2026-12-30T02:00:00+02:00"}]
  }
}
```

- Sizes are bytes, speeds bytes per second, `eta` seconds. `total_bytes` is 0 and `eta` null while unknown.
- `queue.running` is false when the person stopped the queue. `hold` says why downloads wait all the
  same: `cut`, `power_out`, `low_battery`, `battery`, `window` or `connection`; `""` if they do not.
  `hold_until` is null when that depends on the power and not on the clock.
- `status` is one of the keys of `counts`. `needs_refresh`: the link expired.
- `active` holds at most 50 downloads. `sources` are the internet connections.
- `schedule.speed_limit` is that of the download window that counts now.

### Adding

```json
{"url": "https://example.org/file.iso", "filename": "", "start_paused": false}
```

Only `url` is needed: `http`, `https`, `ftp`, `sftp`, or a magnet link. The file goes where Sayl puts files
of its type; another program cannot choose the folder, or use the browser's cookies.

### Errors

The body is `{"detail": …}`: a text, or for 422 a list that names the fields.

| Code | Meaning |
| --- | --- |
| 401 | No token, a wrong one, or a revoked one |
| 403 | The token may not do this, or the request came from a web page |
| 404 | No such download |
| 409 | Not possible now, such as pausing a finished download |
| 422 | A value is wrong |

## Events

Connect to `ws://127.0.0.1:6971/v1/events` with the same `Authorization` header, or with the
subprotocol `bearer.<token>`. Messages are JSON:

- `{"event": "status", "status": {…}}`: first at once, then after changes, at most once per second.
- `{"event": "download.added", "id": "…"}`, and the same with `download.updated`, `download.completed`,
  `download.failed`, `download.needs_refresh` and `download.removed`.

A client that reads too slowly loses download events, never the latest status. When `sayld` stops the
connection closes; connect again after a few seconds. Code 1008 means the token was revoked.

## Examples

```bash
TOKEN=$(sayl token create Hearth --control)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:6971/v1/status
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"url": "https://example.org/file.iso"}' http://127.0.0.1:6971/v1/downloads
```

```python
import asyncio, json, os, websockets


async def main():
    headers = {"Authorization": f"Bearer {os.environ['SAYL_TOKEN']}"}
    async with websockets.connect(
        "ws://127.0.0.1:6971/v1/events", additional_headers=headers
    ) as feed:
        async for message in feed:
            event = json.loads(message)
            if event["event"] == "status":
                print(event["status"]["speed"], event["status"]["counts"]["active"])


asyncio.run(main())
```
