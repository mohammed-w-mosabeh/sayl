#!/usr/bin/env bash
# Download a Sayl release from GitHub, check it against SHA256SUMS, and install the .deb.
#
#   scripts/install-sayl.sh            the latest release
#   scripts/install-sayl.sh v1.1.0     a given one
set -euo pipefail

REPO="${SAYL_REPO:-mohammed-w-mosabeh/sayl}"
RELEASES="https://github.com/$REPO/releases"
# Not /tmp: on Debian 13 that is memory, and the package is large.
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/sayl/install"
TAG="${1:-}"

die() { printf 'install-sayl: %s\n' "$*" >&2; exit 1; }
fetch() { curl --proto '=https' --fail --location --retry 3 "$@"; }

for tool in curl sha256sum dpkg apt-get sudo; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
done

if [[ -z "$TAG" ]]; then
    # The page of the latest release has its tag in the address.
    page="$(fetch --silent --head --output /dev/null --write-out '%{url_effective}' "$RELEASES/latest")" ||
        die "no build found: $REPO has no published release, or GitHub cannot be reached"
    [[ "$page" == */tag/* ]] || die "no build found: $REPO has no published release"
    TAG="${page##*/tag/}"
fi
[[ "$TAG" =~ ^v[0-9]+(\.[0-9]+)*([.-][A-Za-z0-9.]+)?$ ]] || die "not a version tag: $TAG"

mkdir -p "$CACHE"
work="$(mktemp -d "$CACHE/XXXXXX")"
trap 'rm -rf -- "$work"' EXIT
cd "$work"

fetch --silent --output SHA256SUMS "$RELEASES/download/$TAG/SHA256SUMS" ||
    die "release $TAG does not exist or has no SHA256SUMS; not installing"
arch="$(dpkg --print-architecture)"
awk -v end="_$arch.deb" '
    { sub(/^\*/, "", $2) }
    $2 ~ /^[A-Za-z0-9._-]+$/ && substr($2, length($2) - length(end) + 1) == end { print $1 "  " $2 }
' SHA256SUMS > expected
[[ "$(wc -l < expected)" == 1 ]] || die "SHA256SUMS of $TAG does not list one .deb for $arch; not installing"
deb="$(awk '{ print $2 }' expected)"

echo "Downloading $deb ($TAG)"
fetch --progress-bar --output "$deb" "$RELEASES/download/$TAG/$deb" || die "the download failed"
sha256sum --check --strict --status expected ||
    die "$deb does not match SHA256SUMS; deleted, not installed"
echo "Checksum OK. Installing (sudo asks for your password)"
sudo apt-get install --yes "$work/$deb"
echo "Installed $TAG. Open Sayl from the applications menu, or run: sayl service install"
