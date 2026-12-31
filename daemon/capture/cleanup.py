"""Remove everything capture put on this machine, without a running sayld.

`sayl service uninstall` and the .deb's prerm use it. The order matters: the browser is taken off
the proxy first, so whatever fails afterwards, nothing is left pointing at a dead port.
"""

import contextlib
from collections.abc import Mapping
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from daemon.capture import ca
from daemon.capture.manager import ENABLED, SYSTEM_PROXY
from daemon.capture.sysproxy import SystemProxy
from daemon.capture.trust import Outcome, Report, Trust
from daemon.config import Config, Paths
from daemon.db import make_engine
from daemon.store import Store


def clean(
    paths: Paths, config: Config, env: Mapping[str, str], trust: Trust | None = None
) -> Report:
    report = Report()
    proxy = SystemProxy(paths.data / "capture", env)
    was_ours = proxy.active()
    result = proxy.repair(config.port, config.capture_port)
    if result.applied:
        report.add("proxy", result.desktop, Outcome.REMOVED, "restored the previous setting")
    elif was_ours:
        report.add("proxy", result.desktop, Outcome.FAILED, result.detail)
    else:
        report.add("proxy", result.desktop, Outcome.ABSENT)

    if paths.database.exists():  # A later install must not switch capture back on by itself.
        with contextlib.suppress(SQLAlchemyError):  # Best effort: the CA matters more.
            Store(make_engine(paths.database)).put_settings({ENABLED: False, SYSTEM_PROXY: False})

    directory = ca.ca_dir(paths.data)
    authority = ca.load(directory)
    if authority is not None:
        trust = trust or Trust(Path(env.get("HOME") or Path.home()))
        removed = trust.uninstall(authority)
        report.steps += removed.steps
        if removed.ok:
            ca.remove(directory)
    return report
