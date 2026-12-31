# shellcheck shell=bash
# AppRun (bash) sources this. `Sayl.AppImage sayl ...` and `Sayl.AppImage sayld` become the
# bundled Python right here, so they need no display and none of the window's GPU libraries.
# desktop/src-tauri/src/runtime.rs does the same for any AppRun that skips its hooks.
case "${1:-}" in
sayl) sayl_module=cli.main ;;
sayld) sayl_module=daemon.launch ;;
*) sayl_module='' ;;
esac
if [ -n "$sayl_module" ]; then
    sayl_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    if [ -x "$sayl_dir/usr/lib/sayl/runtime/bin/python3" ]; then
        shift
        export APPDIR="$sayl_dir"
        if [ -z "${APPIMAGE:-}" ]; then
            # Run unpacked, some runtimes do not say which file this is. They wait as our parent.
            sayl_file="$(readlink "/proc/$PPID/exe" || true)"
            if [ "$(tail -c +9 "$sayl_file" 2>/dev/null | head -c 2 | tr -d '\0')" = AI ]; then
                export APPIMAGE="$sayl_file"
            fi
        fi
        unset PYTHONHOME PYTHONPATH
        # Programs sayld starts (aria2c, ffmpeg, certutil) must not load the AppImage's libraries.
        for sayl_name in $(compgen -e); do
            case "$sayl_name" in APPDIR | APPIMAGE | ARGV0 | OWD) continue ;; esac
            sayl_value="${!sayl_name}"
            case "$sayl_value" in *"$sayl_dir"*) ;; *) continue ;; esac
            sayl_kept=''
            IFS=: read -r -d '' -a sayl_parts < <(printf '%s\0' "$sayl_value") || true
            for sayl_part in "${sayl_parts[@]}"; do
                case "$sayl_part" in '' | "$sayl_dir"*) ;; *) sayl_kept="$sayl_kept:$sayl_part" ;; esac
            done
            if [ -n "$sayl_kept" ]; then
                export "$sayl_name=${sayl_kept#:}"
            else
                unset "$sayl_name"
            fi
        done
        exec "$sayl_dir/usr/lib/sayl/runtime/bin/python3" -I -m "$sayl_module" "$@"
    fi
fi
unset sayl_module
