# Security policy

Sayl can open your browsers' encrypted connections on your own computer, and it keeps cookies and logins for downloads. Security reports are handled before anything else.

## Reporting a vulnerability

Report privately through GitHub: on the repository page open **Security → Report a vulnerability** ([private vulnerability reporting](https://github.com/mohammed-w-mosabeh/sayl/security/advisories/new)). Please do not open a public issue.

A useful report says:

- the Sayl version, how it was installed, and the distribution;
- what an attacker needs (a web page, a hostile download, a device on the same network, another local user);
- the steps, and what happens.

This is a one-maintainer project, so allow about a week for a first reply.

## Supported versions

Only the latest release gets security fixes. If you have 1.0.0, upgrade: it can send a site's cookies to another host on a redirect.

## Scope

In scope:

- reaching the local API or the capture proxy from a web page, another computer or another local user;
- the capture certificate's private key leaving its folder, or a certificate accepted for a host it must not sign for;
- cookies, logins or tokens sent to the wrong host, or written to a log;
- an archive, file name or link that writes outside its folder or runs something;
- a phone or guest that does more than it was allowed to.

Out of scope:

- what a program running as your own user can do: Linux does not separate it from Sayl;
- the trade-offs listed under "Accepted" in [the security review](docs/SECURITY_REVIEW.md).

Packages are not signed. Check a download against the release's `SHA256SUMS`; `scripts/install-sayl.sh` does it for you.
