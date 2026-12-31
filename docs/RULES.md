# After a download

What Sayl does with a finished download, and the format of the sorting rules.

## The steps

One download at a time, in this order:

1. **Checksum.** If you gave one, or the server stated one, the file is checked against it. Otherwise Sayl looks for one that the site publishes (see below).
2. **Sorting.** The first rule that fits moves the file into its folder.
3. **Unpacking**, if you switched it on. The files go into a new folder beside the archive. Then, if you want, the archive goes to the trash.

A file that does not match its checksum is left where it is: no rule moves it, and it is not unpacked. If Sayl is stopped in the middle, it goes on at the next start. A shutdown planned for "when the queue is empty" waits until these steps are done.

In the app: **After a download**, the folder button in the main window. In a terminal: `sayl after`.

## Finding a checksum

For a download of 1 MB or more over HTTP or HTTPS, Sayl asks the site, in this order:

- the server itself, through the `Repr-Digest`, `Digest` or `X-Linked-ETag` header;
- `<link>.sha256`, `<link>.sha512`, `<link>.md5`;
- `SHA256SUMS`, `SHA512SUMS` and `sha256sums.txt` in the same folder.

The first that names the file counts. Sayl never sends cookies or logins with these requests, and does not ask at all when the download needed any, when the link looks as if it works only once, or when you chose to download through a phone. For a download caught from the browser it asks only for the files beside it, never for the link again.

A match proves that the file arrived as the site offers it. Someone who controls the site could change both.

## Rules

A rules file for `sayl after rule import`, or **Import rules** in the app:

```json
{
  "format": "sayl-rules",
  "version": 1,
  "rules": [
    {
      "name": "Linux images",
      "when": { "types": ["iso", "img"], "sites": ["debian.org", "ubuntu.com"], "min_size": 104857600 },
      "move_to": "~/ISOs"
    },
    {
      "name": "Invoices",
      "when": { "types": ["pdf"], "name": "^(invoice|فاتورة)[-_ ]" },
      "move_to": "~/Documents/Invoices"
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `name` | Optional, shown to you. |
| `enabled` | `false` switches the rule off. Default `true`. |
| `when.types` | File endings without the dot, such as `pdf` or `tar.gz`. One has to fit. |
| `when.sites` | Hosts. `debian.org` also covers `cdimage.debian.org`. The link, the address it led to, and the page it was on all count. |
| `when.name` | A regular expression (Python's `re`), searched for anywhere in the file name. `(?i)` at the start ignores case. |
| `when.min_size`, `when.max_size` | Bytes. `0` means no limit. |
| `move_to` | A folder that starts with `/` or `~/`. It is made if it does not exist. |

- Everything given in `when` has to fit, and at least one condition is needed.
- The first rule in the list that is switched on and fits counts.
- An unknown field is a mistake, and a file with a mistake changes nothing.
- A rule only moves. It cannot rename, delete or run anything, and `move_to` cannot lead into a hidden folder. So rules from someone else cannot put a download where your desktop would start it.
- A name pattern that takes longer than five seconds is passed over, and the preview says so.

A rule does not move a download

- whose folder you chose yourself. Only files in the usual download folder, or in the folder of a category, are sorted;
- that is not one single file, such as a playlist or a folder;
- that is a torrent, because it may still be shared from where it is.

Categories decide the folder by the kind of file alone. A rule comes after them and wins.

The **preview** shows what the rules would do to your last 500 finished downloads, and can then do it. `sayl after preview FILE` tries a rules file without saving it.

## Unpacking

| Kind | Needs |
|---|---|
| `.zip`, `.tar`, `.tar.gz`, `.tgz`, `.tar.bz2`, `.tbz2`, `.tbz`, `.tar.xz`, `.txz` | nothing |
| `.tar.zst`, `.tzst` | `zstd` |
| `.7z`, `.rar` | `bsdtar` (the `libarchive-tools` package) or 7-Zip |

An archive is written into a hidden folder first and gets its name only when all of it is right. Sayl refuses the whole archive, and leaves nothing behind, if it

- has a path or a link that leads out of its folder, a device or another special file, or a password;
- unpacks to more than 100 GB or 100,000 files, to more than 200 times its own size (1 GB is always allowed), or would leave less than 1 GB free on the disk;
- is damaged.

Nothing is overwritten: if the folder exists, the new one is `name (1)`.

## Undo

Every step is written into a journal before the files are touched. **Undo** takes a step back, and first any later step for the same download:

- a moved file goes back to where it was;
- an unpacked folder goes to the trash, not away for good, because you may have worked in it;
- an archive comes back out of the trash.

If something is no longer there, for example because you emptied the trash, Sayl says so and changes nothing more. The journal keeps the last 2000 steps.

## API

`GET` and `PUT /after` hold the options and rules, `POST /after/preview` and `POST /after/sort` are the preview and the move, `GET /after/journal` and `POST /after/journal/{id}/undo` are the journal, and `POST /downloads/{id}/extract` unpacks one archive. The WebSocket sends `after.updated` when a step starts or ends, `after.failed` with the reason, `after.changed` when the options change, and `download.verified` after a check.
