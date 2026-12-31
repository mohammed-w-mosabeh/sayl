#!/usr/bin/env bash
# Run the jobs of .github/workflows/ci.yml here, for when GitHub Actions cannot.
#
#   scripts/ci-local/run.sh [python] [capture-lab] [desktop] [secrets]    (default: all four)
#
# Tests the working tree: tracked files and new ones that are not ignored. The repository is
# mounted read-only. package.sh covers the Rust shell and the packages. Logs: build/ci-local/.
#
# Each job has a container, so a network, of its own. They run side by side, except the timing
# tests: those measure speed and need the machine to themselves.
set -euo pipefail

repo=$(cd "$(dirname "$0")/../.." && pwd) # Not git: it refuses /src until told otherwise.
logs="$repo/build/ci-local"
image=sayl-ci:noble
parts=4

if [[ ${1:-} != --inside ]]; then
  jobs=("$@")
  ((${#jobs[@]})) || jobs=(python capture-lab desktop secrets)
  mkdir -p "$logs/coverage"
  find "$logs/coverage" -type f -name '.coverage*' -delete

  context=$(mktemp -d)
  trap 'rm -rf -- "$context"' EXIT
  cp "$repo/scripts/ci-local/Dockerfile" "$(command -v uv)" "$context/"
  docker build --quiet --tag "$image" --build-arg "UID=$(id -u)" "$context"

  declare -A result=()
  in_container() { # job name inside the container
    if [[ $1 == secrets ]]; then
      docker run --rm --volume "$repo:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.30.1 \
        git --redact=100 --log-opts=--all /repo
    else
      # Unconfined: Swarm's tests and the browser sandbox make namespaces of their own.
      docker run --rm --init --shm-size=1g \
        --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
        --security-opt systempaths=unconfined \
        --volume "$repo:/src:ro" --volume sayl-ci-cache:/cache --volume "$logs/coverage:/out" \
        "$image" bash /src/scripts/ci-local/run.sh --inside "$1"
    fi
  }
  together() { # Runs its arguments side by side and waits for all of them.
    local -A pids=()
    local name
    for name in "$@"; do
      in_container "$name" >"$logs/$name.log" 2>&1 &
      pids[$name]=$!
    done
    for name in "$@"; do
      if wait "${pids[$name]}"; then result[$name]=pass; else result[$name]=FAIL; fi
      echo "${result[$name]}  $name"
    done
  }

  first=() second=() last=()
  for job in "${jobs[@]}"; do
    case $job in
    python)
      first+=(static)
      for ((part = 0; part < parts; part++)); do first+=("tests-$part"); done
      last+=(coverage timing)
      ;;
    capture-lab) second+=(lab-chromium lab-firefox) ;;
    desktop) second+=(desktop) ;;
    secrets) first+=(secrets) ;;
    *)
      echo "unknown job: $job" >&2
      exit 2
      ;;
    esac
  done
  ((${#first[@]})) && together "${first[@]}"
  ((${#second[@]})) && together "${second[@]}"
  for job in "${last[@]}"; do together "$job"; done

  {
    echo "commit $(git -C "$repo" describe --always --dirty)"
    for job in "${!result[@]}"; do echo "${result[$job]}  $job"; done | sort -k2
  } >"$logs/summary.txt"
  if grep -q '^FAIL' "$logs/summary.txt"; then exit 1; fi
  exit 0
fi

# Inside the container from here on.
job=$2
git config --global --add safe.directory /src
cd /src
git ls-files -z --cached --others --exclude-standard |
  while IFS= read -r -d '' file; do if [[ -e $file ]]; then printf '%s\0' "$file"; fi; done |
  tar --null --files-from=- -cf - | tar -xf - -C /work
cd /work
git init --quiet && git add --all

status=0
step() {
  echo "--- $*"
  "$@" || status=1
}

[[ $job == desktop ]] || uv sync --locked --quiet

case $job in
static)
  step uv run ruff check .
  step uv run ruff format --check .
  step uv run mypy
  ;;
tests-*)
  files=(tests/test_*.py)
  mine=()
  for i in "${!files[@]}"; do
    if ((i % parts == ${job#tests-})); then mine+=("${files[$i]}"); fi
  done
  # Coverage is judged over all parts together, in the job of that name.
  export COVERAGE_FILE="/out/.coverage.$job" SAYL_LARGE_TEST=1 SAYL_REQUIRE_TOOLS=1
  step uv run pytest --cov-report= --cov-fail-under=0 --durations=8 "${mine[@]}"
  ;;
coverage)
  export COVERAGE_FILE=/tmp/.coverage # combine looks for this name plus a suffix.
  step uv run coverage combine --keep /out
  step uv run coverage report --fail-under=80
  ;;
timing)
  SAYL_REQUIRE_TOOLS=1 step uv run pytest -m timing --no-cov
  ;;
lab-*)
  for protocol in http1 http2; do
    for target in poc daemon capture; do
      step timeout 600 uv run python poc/lab/run_matrix.py "${job#lab-}" "$protocol" --target "$target"
    done
  done
  step timeout 120 uv run python poc/lab/guests.py "${job#lab-}"
  ;;
desktop)
  pnpm config set store-dir /cache/pnpm
  pnpm install --frozen-lockfile
  step pnpm --filter sayl-desktop lint
  step pnpm --filter sayl-desktop typecheck
  step pnpm --filter sayl-desktop test
  pnpm --filter sayl-desktop api
  step git diff --exit-code desktop/src/lib/api/schema.d.ts
  step pnpm --filter sayl-desktop build
  ;;
*)
  echo "unknown job: $job" >&2
  exit 2
  ;;
esac
exit "$status"
