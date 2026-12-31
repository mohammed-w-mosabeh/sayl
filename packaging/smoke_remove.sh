#!/bin/sh
# In a throwaway container, as root, with the .deb installed: a user has capture on, sayld and
# sayl-capture are killed so that nothing cleans up, and the package is removed. The user's proxy
# setting must be back, and no store may still trust the CA.
set -eu

export DEBIAN_FRONTEND=noninteractive
apt-get install --yes libnss3-tools gsettings-desktop-schemas libglib2.0-bin \
    dconf-gsettings-backend dbus ca-certificates procps

useradd --create-home tester
home=/home/tester
as_tester() { runuser -u tester -- env -i "HOME=$home" PATH=/usr/bin:/bin LANG=C.UTF-8 "$@"; }
mode() { as_tester dbus-run-session -- gsettings get org.gnome.system.proxy mode; }
fail() { echo "FAIL: $*"; exit 1; }

as_tester mkdir -p "$home/.mozilla/firefox/x.default" "$home/.config/sayl"
as_tester certutil -N -d "sql:$home/.mozilla/firefox/x.default" --empty-password
as_tester sh -c 'printf "port = 6991\ncapture_port = 6992\nytdlp_index = \"http://127.0.0.1:9\"\n" \
    > "$HOME/.config/sayl/config.toml"'

echo "== capture on, then everything killed"
# [.] keeps pkill from matching, and killing, the shell whose command line holds this script.
as_tester XDG_CURRENT_DESKTOP=GNOME dbus-run-session -- sh -ec '
    sayld & sayld=$!
    for _ in $(seq 120); do sayl capture status >/dev/null 2>&1 && break; sleep 0.5; done
    sayl capture install-ca --no-system --yes
    sayl capture enable
    pkill -KILL -f "daemon.capture[.]run" & kill -KILL $sayld
    sleep 2
    pkill -KILL -f "daemon.capture[.]run" || true
'
# If the watchdog was faster than the kill, put the leftover back: this test is about removal.
if [ "$(mode)" != "'auto'" ]; then
    as_tester XDG_CURRENT_DESKTOP=GNOME dbus-run-session -- /usr/lib/sayl/runtime/bin/python3 -I -c '
import os
from daemon.capture.sysproxy import SystemProxy
from daemon.config import Paths
state = Paths.from_env().data / "capture"
assert SystemProxy(state, os.environ).enable(6992, "http://127.0.0.1:6991/capture/pac/x.pac").applied'
fi
[ "$(mode)" = "'auto'" ] || fail "the setup did not leave a proxy behind"

ca="$home/.local/share/sayl/ca"
[ -e "$ca/mitmproxy-ca.pem" ] || fail "the setup made no CA"
cert="$(grep -l 'BEGIN CERTIFICATE' "$ca"/*.pem | head -n 1)"
anchor=/usr/local/share/ca-certificates/sayl-0123456789abcdef.crt
sed -n '/BEGIN CERTIFICATE/,/END CERTIFICATE/p' "$cert" > "$anchor"
update-ca-certificates
[ -e /etc/ssl/certs/sayl-0123456789abcdef.pem ] || fail "the setup did not trust the CA"

echo "== remove the package"
apt-get remove --yes sayl

[ "$(mode)" = "'none'" ] || fail "the proxy is still $(mode)"
for store in "$home/.pki/nssdb" "$home/.mozilla/firefox/x.default"; do
    ! as_tester certutil -L -d "sql:$store" | grep -i sayl || fail "$store still trusts the CA"
done
[ ! -e "$anchor" ] && [ ! -e /etc/ssl/certs/sayl-0123456789abcdef.pem ] || fail "the system still trusts the CA"
# Only the CA: the phone link's own key stays with the user's data, and no store trusts it.
[ -z "$(ls -A "$ca")" ] || fail "the CA's files are still there: $(ls -A "$ca")"
echo "OK: nothing is left behind"
