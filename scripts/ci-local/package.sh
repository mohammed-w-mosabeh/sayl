#!/usr/bin/env bash
# The Rust checks of ci.yml and the jobs of package.yml, run here.
#
#   scripts/ci-local/package.sh [tauri] [build] [smoke]    (default: all three)
#
# SMOKE_DEB=ubuntu:24.04 tries the .deb on that system only.
#
# smoke needs the bundles that build leaves in build/ci-local/dist. Not covered: `sayl service`
# against a real user manager, which needs a machine that boots systemd.
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd) # Not git: it refuses /src until told otherwise.
logs="$repo/build/ci-local"
dist="$logs/dist"
image=sayl-ci:jammy

if [[ ${1:-} == --inside ]]; then
  job=$2
  git config --global --add safe.directory /src
  cd /src
  git ls-files -z --cached --others --exclude-standard |
    while IFS= read -r -d '' file; do [[ -e $file ]] && printf '%s\0' "$file"; done |
    tar --null --files-from=- -cf - | tar -xf - -C /work
  cd /work
  git init --quiet && git add --all
  pnpm config set store-dir /cache/pnpm
  pnpm install --frozen-lockfile

  if [[ $job == tauri ]]; then
    pnpm --filter sayl-desktop build
    cd desktop/src-tauri
    status=0
    cargo fmt --check || status=1
    cargo clippy --all-targets --locked -- -D warnings || status=1
    cargo test --locked || status=1
    exit "$status"
  fi

  uv run --locked python packaging/build_runtime.py
  uv run --locked python packaging/third_party.py --check
  uv run --locked python packaging/third_party.py --full build/THIRD_PARTY_LICENSES.md
  rm -rf -- "$CARGO_TARGET_DIR/release/bundle" # Yesterday's bundles are in the cache.
  (cd desktop && APPIMAGE_EXTRACT_AND_RUN=1 NO_STRIP=true \
    pnpm tauri build --bundles deb,appimage --config src-tauri/tauri.bundle.json)
  cp "$CARGO_TARGET_DIR"/release/bundle/deb/*.deb "$CARGO_TARGET_DIR"/release/bundle/appimage/*.AppImage /out/
  python3 packaging/finish_deb.py /out/*.deb
  python3 packaging/finish_appimage.py /out/*.AppImage
  (cd /out && sha256sum -- *.deb *.AppImage >SHA256SUMS)

  dpkg-deb -x /out/*.deb /tmp/deb
  python3 packaging/check_bundle.py deb /tmp/deb
  dpkg-deb --ctrl-tarfile /out/*.deb | tar -xO ./prerm | cmp - packaging/deb/prerm
  desktop-file-validate /tmp/deb/usr/share/applications/*.desktop
  mkdir /tmp/appimage && cd /tmp/appimage
  /out/*.AppImage --appimage-extract >/dev/null
  python3 /work/packaging/check_bundle.py appimage squashfs-root
  exit 0
fi

jobs=("$@")
((${#jobs[@]})) || jobs=(tauri build smoke)
mkdir -p "$dist"
summary=()
failed=0

run() { # name, command...
  local name=$1
  shift
  echo "== $name (log: build/ci-local/$name.log)"
  if "$@" >"$logs/$name.log" 2>&1; then
    summary+=("pass  $name")
  else
    summary+=("FAIL  $name")
    failed=1
  fi
}

# The same for several at once: start each with `later`, then collect them with `finish`.
declare -A pids=()
later() { # name, command...
  local name=$1
  shift
  echo "== $name (log: build/ci-local/$name.log)"
  "$@" >"$logs/$name.log" 2>&1 &
  pids[$name]=$!
}
finish() {
  local name
  for name in "${!pids[@]}"; do
    if wait "${pids[$name]}"; then
      summary+=("pass  $name")
    else
      summary+=("FAIL  $name")
      failed=1
    fi
  done
  pids=()
}

# A clean system of each kind, keeping the downloaded packages between runs.
clean() { # image, script
  docker run --rm --env DEBIAN_FRONTEND=noninteractive \
    --volume "$repo:/src:ro" --volume "$dist:/dist:ro" \
    --volume "sayl-apt-${1//:/-}:/var/cache/apt/archives" "$1" bash -ec "
      rm -f /etc/apt/apt.conf.d/docker-clean
      mkdir /tmp/w && cp -r /src/packaging /tmp/w/ && cd /tmp/w
      # A network that drops out must not look like a package that cannot be installed.
      echo 'Acquire::Retries \"5\";' >/etc/apt/apt.conf.d/80-retries
      for wait in 5 20 60 0; do
        apt-get update --error-on=any && break
        [ \$wait != 0 ] || { echo 'no network: the package lists did not load'; exit 1; }
        sleep \$wait
      done
      $2"
}

smoke_appimage='
  cp /dist/*.AppImage /tmp/Sayl.AppImage && chmod +x /tmp/Sayl.AppImage && cd /tmp
  env -u DISPLAY -u WAYLAND_DISPLAY ./Sayl.AppImage --appimage-extract-and-run sayl --help
  ./Sayl.AppImage --appimage-extract >/dev/null
  python=squashfs-root/usr/lib/sayl/runtime/bin/python3
  $python -I w/packaging/smoke.py --sayl "squashfs-root/AppRun sayl" \
    --sayld "squashfs-root/AppRun sayld" --python "$python -I"'

for job in "${jobs[@]}"; do
  case $job in
  tauri | build)
    context=$(mktemp -d)
    cp "$repo/scripts/ci-local/Dockerfile.build" "$(command -v uv)" "$context/"
    docker build --tag "$image" --build-arg "UID=$(id -u)" --file "$context/Dockerfile.build" "$context"
    rm -rf -- "$context"
    [[ $job == build ]] && rm -f -- "$dist"/*.deb "$dist"/*.AppImage "$dist/SHA256SUMS"
    run "$job" docker run --rm --init --volume "$repo:/src:ro" --volume "$dist:/out" \
      --volume sayl-ci-cache:/cache "$image" bash /src/scripts/ci-local/package.sh --inside "$job"
    ;;
  smoke)
    if ! compgen -G "$dist/*.deb" >/dev/null || ! compgen -G "$dist/*.AppImage" >/dev/null; then
      echo "no bundles in $dist: the build failed or never ran" >&2
      summary+=("FAIL  smoke (no bundles)")
      failed=1
      continue
    fi
    for system in ${SMOKE_DEB:-debian:13 ubuntu:24.04 ubuntu:22.04}; do
      later "smoke-deb-${system//:/-}" clean "$system" '
        apt-get install --yes /dist/*.deb
        if [ "$(. /etc/os-release && echo "$ID")" = debian ]; then # Older validators miss new tags.
          apt-get install --yes appstream
          appstreamcli validate --no-net /usr/share/metainfo/io.github.*.xml
        fi
        /usr/lib/sayl/runtime/bin/python3 -I packaging/smoke.py
        packaging/smoke_remove.sh'
    done
    finish # Before the next ones: they share the package cache of the same systems.
    later smoke-appimage-headless clean ubuntu:22.04 "
      apt-get install --yes aria2 ffmpeg libnss3-tools python3
      $smoke_appimage"
    later smoke-appimage-debian clean debian:13 "
      apt-get install --yes aria2 ffmpeg libnss3-tools python3 libegl1 libgl1 libgles2
      $smoke_appimage"
    finish
    ;;
  *)
    echo "unknown job: $job" >&2
    exit 2
    ;;
  esac
done

printf '%s\n' "commit $(git -C "$repo" describe --always --dirty)" "${summary[@]}" |
  tee "$logs/summary-package.txt"
exit "$failed"
