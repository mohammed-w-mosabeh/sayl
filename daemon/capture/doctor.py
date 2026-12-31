"""Capture checks behind `sayl doctor`: listener, system proxy, CA, and a passthrough probe.

The checks are read only. `repair` undoes what Sayl itself left behind, without privileges:
the system proxy, proxy variables in the systemd user session, and the CA key's permissions.
Anything else, such as a line in ~/.bashrc, is named for the person to change.
"""

import os
import socket
import ssl
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from daemon.capture import ca
from daemon.capture.sysproxy import SystemProxy
from daemon.capture.trust import Trust
from daemon.config import Config, Paths
from daemon.doctor import Check, Status
from daemon.net import PROXY_VARIABLES, loopback_port, variables_on_port

PROBE_HOST = "api.anthropic.com"
CA_VARIABLES = (
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "PIP_CERT",
    "GIT_SSL_CAINFO",
)
FIX = "sayl doctor --fix"
RESTORE_PROXY = "restore-proxy"
CLEAN_SESSION = "clean-session"
HARDEN_CA = "harden-ca"
INSTALL_CA = "install-ca"  # Changes trust stores, so it is never part of `repair`.


@dataclass(frozen=True)
class Probe:
    """What a client saw for PROBE_HOST through the proxy."""

    issuer: str = ""
    error: str = ""


Listening = Callable[[int], bool]
Prober = Callable[[int, str], Probe]
GnomeMode = Callable[[], tuple[str, str] | None]


def listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _issuer_name(certificate: Mapping[str, object]) -> str:
    fields: dict[str, str] = {}
    for rdn in certificate.get("issuer", ()):  # type: ignore[attr-defined]
        for key, value in rdn:
            fields[key] = value
    return " / ".join(v for v in (fields.get("organizationName"), fields.get("commonName")) if v)


def probe(port: int, host: str = PROBE_HOST, timeout: float = 10) -> Probe:
    """CONNECT through the capture proxy, then verify TLS against the system's own roots.

    A passed-through host verifies and names its real issuer. An intercepted one fails with an
    unknown issuer, because the system bundle does not hold Sayl's CA, or names Sayl's CA if the
    person trusted it system-wide.
    """
    try:
        raw = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except OSError as error:
        return Probe(error=f"proxy not reachable: {error}")
    with raw:
        raw.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head and len(head) < 8192:
            chunk = raw.recv(1024)
            if not chunk:
                break
            head += chunk
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 200" not in status:
            return Probe(error=f"proxy answered {status or 'nothing'}")
        context = ssl.create_default_context()
        try:
            with context.wrap_socket(raw, server_hostname=host) as tls:
                certificate = tls.getpeercert() or {}
        except ssl.SSLCertVerificationError as error:
            return Probe(error=f"certificate rejected: {error.verify_message}")
        except (ssl.SSLError, OSError) as error:
            return Probe(error=f"TLS failed: {error}")
    return Probe(issuer=_issuer_name(certificate))


def _listener(config: Config, is_listening: Listening) -> Check:
    if is_listening(config.capture_port):
        return Check("capture listener", Status.OK, f"listening on 127.0.0.1:{config.capture_port}")
    return Check("capture listener", Status.OK, "not running (capture is off)")


def _system_proxy(
    config: Config, proxy: SystemProxy, gnome: GnomeMode, running: bool
) -> list[Check]:
    return [
        _proxy_setting(config, proxy, gnome, running),
        Check("redirect rules", Status.OK, "none: Sayl adds no nftables/iptables or hosts entries"),
    ]


def _proxy_setting(config: Config, proxy: SystemProxy, gnome: GnomeMode, running: bool) -> Check:
    name = "system proxy"
    ours = proxy.points_at_sayl(config.port, config.capture_port)
    if (proxy.active() or ours) and not running:
        detail = "Sayl's setting is still applied but sayl-capture is not running"
        return Check(name, Status.FAIL, detail, FIX, RESTORE_PROXY)
    if ours and not proxy.active():
        detail = "points at Sayl, but what it replaced is not known"
        return Check(name, Status.WARN, detail, FIX, RESTORE_PROXY)
    live = gnome()
    if live is None:
        return Check(name, Status.OK, "applied" if proxy.active() else "not set by Sayl")
    mode, url = live
    if mode == "manual" and proxy.active():
        return Check(
            name,
            Status.FAIL,
            "GNOME manual mode: terminals export https_proxy, CLI tools hit the proxy",
            "restart sayld: it switches to PAC mode, which terminals ignore",
        )
    if mode == "auto" and f":{config.port}/capture/pac/" in url:
        return Check(name, Status.OK, "GNOME PAC mode (browsers only)")
    return Check(name, Status.OK, f"GNOME mode {mode}, not set by Sayl")


def _environment(config: Config, env: Mapping[str, str], is_listening: Listening) -> list[Check]:
    return [_proxy_variables(config, env, is_listening), _shadow(env), _ca_variables(env)]


def _proxy_variables(config: Config, env: Mapping[str, str], is_listening: Listening) -> Check:
    name = "proxy variables"
    unset = "open a new terminal, or: unset " + " ".join(PROXY_VARIABLES)
    if hits := variables_on_port(env, config.capture_port):
        detail = f"{', '.join(hits)} point at Sayl: curl, git and API clients will be intercepted"
        return Check(name, Status.WARN, detail, unset)
    for variable in PROXY_VARIABLES:
        port = loopback_port(env.get(variable, ""))
        if port is not None and not is_listening(port):
            detail = f"{variable} points at 127.0.0.1:{port}, where nothing listens"
            return Check(name, Status.WARN, detail, unset)
    return Check(name, Status.OK, "this shell does not route through Sayl")


def _shadow(env: Mapping[str, str]) -> Check:
    """curl and others read the lowercase name first, so a lowercase no_proxy hides NO_PROXY."""
    name = "no_proxy"
    lower, upper = env.get("no_proxy"), env.get("NO_PROXY")
    if lower is None or upper is None or not any(env.get(v) for v in PROXY_VARIABLES):
        return Check(name, Status.OK, "no conflict")
    known = {host.strip() for host in lower.split(",")}
    hidden = [h for h in (host.strip() for host in upper.split(",")) if h and h not in known]
    if not hidden:
        return Check(name, Status.OK, "no conflict")
    detail = f"lowercase no_proxy hides {', '.join(hidden)} from NO_PROXY"
    return Check(name, Status.WARN, detail, 'export no_proxy="$NO_PROXY"')


def _ca_variables(env: Mapping[str, str]) -> Check:
    name = "CA variables"
    for variable in CA_VARIABLES:
        value = env.get(variable, "")
        if not value:
            continue
        if "/.mount_" in value:
            return Check(
                name, Status.WARN, f"{variable} leaked from an AppImage", f"unset {variable}"
            )
        if not Path(value).exists():
            detail = f"{variable} names a missing file: {value}"
            return Check(name, Status.WARN, detail, f"unset {variable}")
    return Check(name, Status.OK, "none broken")


# The systemd user session: every app and service started from it inherits these.

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def run_command(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 - argument list
            list(argv), capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return subprocess.CompletedProcess(list(argv), 1, "", str(error))


def _session_variables(config: Config, runner: Runner) -> list[str]:
    shown = runner(["systemctl", "--user", "show-environment"])
    if shown.returncode != 0:
        return []
    pairs = (line.partition("=") for line in shown.stdout.splitlines())
    return variables_on_port({key: value for key, _, value in pairs}, config.capture_port)


def _session(config: Config, runner: Runner) -> Check:
    name = "session environment"
    if hits := _session_variables(config, runner):
        detail = f"{', '.join(hits)} send every new app through Sayl"
        return Check(name, Status.FAIL, detail, FIX, CLEAN_SESSION)
    return Check(name, Status.OK, "no Sayl proxy in the systemd user session")


def _authority(directory: Path, trust: Trust) -> list[Check]:
    authority = ca.load(directory)
    if authority is None:
        return [Check("capture CA", Status.OK, "not created yet")]
    status = trust.status(authority)
    stores = [str(entry.get("store")) for entry in status["stores"]]  # type: ignore[attr-defined]
    if status["system"]:
        stores.append("system")
    if stores:
        trusted = Check("capture CA", Status.OK, f"trusted by {', '.join(sorted(set(stores)))}")
    else:
        trusted = Check(
            "capture CA", Status.WARN, "trusted nowhere", "sayl capture install-ca", INSTALL_CA
        )
    mode = ca.private_key_mode(directory)
    key = directory / ca.KEY_FILE
    owner = key.stat().st_uid if key.exists() else os.geteuid()
    if mode == 0o600 and owner == os.geteuid():
        private = Check("CA private key", Status.OK, "0600, owned by you")
    else:
        private = Check(
            "CA private key",
            Status.FAIL,
            f"mode {mode:o}, uid {owner}" if mode is not None else "missing",
            FIX,
            HARDEN_CA,
        )
    return [trusted, private]


def _passthrough(config: Config, running: bool, prober: Prober) -> Check:
    name = f"{PROBE_HOST} passthrough"
    if not running:
        return Check(name, Status.OK, "skipped: capture is off")
    result = prober(config.capture_port, PROBE_HOST)
    if result.error:
        return Check(name, Status.FAIL, result.error, "add it to capture_passthrough")
    if "sayl" in result.issuer.lower():
        return Check(name, Status.FAIL, f"re-signed by {result.issuer}", "check capture_bypass")
    return Check(name, Status.OK, f"untouched, issuer {result.issuer}")


def capture_checks(
    *,
    paths: Paths,
    config: Config,
    env: Mapping[str, str] = os.environ,
    is_listening: Listening = listening,
    prober: Prober = probe,
    gnome: GnomeMode | None = None,
    proxy: SystemProxy | None = None,
    runner: Runner = run_command,
) -> list[Check]:
    proxy = proxy or SystemProxy(paths.data / "capture", env)
    running = is_listening(config.capture_port)
    home = Path(env.get("HOME") or Path.home())
    return [
        _listener(config, is_listening),
        *_system_proxy(config, proxy, gnome or proxy.gnome_mode, running),
        *_environment(config, env, is_listening),
        _session(config, runner),
        *_authority(ca.ca_dir(paths.data), Trust(home)),
        _passthrough(config, running, prober),
    ]


@dataclass(frozen=True)
class Repaired:
    repair: str
    ok: bool
    detail: str


def repair(
    checks: Sequence[Check],
    *,
    paths: Paths,
    config: Config,
    env: Mapping[str, str] = os.environ,
    proxy: SystemProxy | None = None,
    runner: Runner = run_command,
) -> list[Repaired]:
    """Run the repair behind each failing check, once each. INSTALL_CA is left to the caller."""
    wanted = {check.repair for check in checks if check.status is not Status.OK}
    done: list[Repaired] = []
    if RESTORE_PROXY in wanted:
        system = proxy or SystemProxy(paths.data / "capture", env)
        result = system.repair(config.port, config.capture_port)
        done.append(Repaired(RESTORE_PROXY, result.applied, result.detail or "proxy restored"))
    if CLEAN_SESSION in wanted:
        names = _session_variables(config, runner)
        unset = runner(["systemctl", "--user", "unset-environment", *names])
        detail = f"removed {', '.join(names)}" if unset.returncode == 0 else unset.stderr.strip()
        done.append(Repaired(CLEAN_SESSION, unset.returncode == 0, detail))
    if HARDEN_CA in wanted:
        try:
            changed = ca.harden(ca.ca_dir(paths.data))
            done.append(Repaired(HARDEN_CA, True, f"{len(changed)} permissions tightened"))
        except OSError as error:
            done.append(Repaired(HARDEN_CA, False, str(error)))
    return done
