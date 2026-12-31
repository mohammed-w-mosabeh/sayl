# Contributing to Sayl

Thank you for looking. By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Contributions are accepted under the project's licence, [GPL-3.0-or-later](LICENSE).

## Before you write code

- **A vulnerability** is never an issue or a pull request: see [SECURITY.md](SECURITY.md).
- **A bug**: open an issue with the output of `sayl doctor` and the steps.
- **A feature**: open an issue first. Browser extensions and anything that gets around DRM are out of scope.
- [docs/SPEC.md](docs/SPEC.md) explains how the parts fit together and why.

## Set up

You need Linux, [uv](https://docs.astral.sh/uv/), `aria2` and `ffmpeg`. The desktop app also needs Node.js 22, pnpm, Rust and `libwebkit2gtk-4.1-dev`.

```bash
git clone https://github.com/mohammed-w-mosabeh/sayl.git && cd sayl
uv sync
uv run sayld                # the daemon
uv run sayl doctor          # what is missing on this machine
cd desktop && pnpm install && pnpm tauri dev
```

`pnpm tauri dev` needs `dev_origins = ["http://localhost:3210"]` in `~/.config/sayl/config.toml`.

## Checks

| Command | What it does |
|---|---|
| `uv run ruff check . && uv run ruff format --check .` | lint and format |
| `uv run mypy` | types, strict |
| `uv run pytest` | tests, with at least 80% coverage |
| `uv run pytest -m timing --no-cov` | speed limits; run it with nothing else going |
| `cd desktop && pnpm lint && pnpm typecheck && pnpm test` | the desktop app |
| `cd desktop/src-tauri && cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo test` | the Rust shell |
| `scripts/ci-local/run.sh` | the CI jobs in local containers |
| `scripts/ci-local/android.sh` | the Android app (JDK 17, Android SDK) |

After an API change run `uv run python -m daemon.openapi > docs/openapi.json` and `cd desktop && pnpm api`. After a dependency change run `uv run python packaging/third_party.py`.

## Rules for a change

1. **Local only.** Services listen on `127.0.0.1`. The phone link and the guest page are the only exceptions.
2. **No shell.** Every subprocess gets a list of arguments.
3. **Nothing blocks the event loop.**
4. **Never log** bodies, cookies, tokens or login headers.
5. **UI strings** go in `en.json` and `ar.json`. Every screen must work right to left.
6. **Tests** come with the change.
7. **No data from a real machine** in tests or screenshots.

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/): `fix(aria2): keep the port after a restart`.

## Where things are

- `daemon/`: `sayld`, with the queue, the engines, capture, and the phone and guest links.
- `cli/`: the `sayl` command. `desktop/`: the Tauri and Next.js app. `android/`: Sayl Helper.
- `packaging/`: the `.deb` and AppImage. `poc/lab/`: the browser tests for capture.
