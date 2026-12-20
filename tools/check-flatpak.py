#!/usr/bin/env python3
"""Check the installed from-source Plezy Flatpak against its runtime and sandbox permissions.

Run after `flatpak install`, under a session bus (`dbus-run-session -- ...`).
Inside the sandbox, verifies:
  - /app/bin/plezy and /app/plezy/bin/Plezy are executable;
  - the bundled runtime is JetBrains Runtime;
  - libmpv.so.2 is in /app/plezy/lib/app/resources/mpv;
  - every ELF object under /app/plezy and /app/lib resolves all dependencies;
  - all app and mpv-build licence texts are present and non-empty in both resources/ and /app/share/licenses;
  - the sandbox can write to the host's Videos/Plezy folder and own its MPRIS name (and not an outside one).
"""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

APP_ID = "com.edde746.plezy"
MPRIS_NAME = f"org.mpris.MediaPlayer2.{APP_ID}"

CHECK = r"""
set -euo pipefail
for executable in /app/bin/plezy /app/plezy/bin/Plezy; do
    test -x "$executable" || { echo "Not executable: $executable" >&2; exit 1; }
done
grep -aq 'JetBrains s.r.o.' /app/plezy/lib/runtime/lib/modules ||
    { echo "The bundled runtime is not JetBrains Runtime" >&2; exit 1; }
test -n "$(find /app/plezy/lib/app/resources/mpv -name libmpv.so.2)" ||
    { echo "No libmpv.so.2 in the app resources" >&2; exit 1; }
count=0
while IFS= read -r -d '' object; do
    magic=$(od -An -tx1 -N4 "$object")
    if [[ "$magic" != *"7f 45 4c 46"* ]]; then continue; fi
    server=
    if [[ $object == /app/plezy/lib/runtime/* ]]; then server=/app/plezy/lib/runtime/lib/server; fi
    dependencies=$(LD_LIBRARY_PATH=$server ldd "$object" 2>&1) || { echo "$object: $dependencies" >&2; exit 1; }
    if [[ "$dependencies" == *"not found"* ]]; then
        printf 'Unresolved dependency in %s:\n%s\n' "$object" "$dependencies" >&2
        exit 1
    fi
    count=$((count + 1))
done < <(find /app/plezy /app/lib -type f -print0)
test "$count" -gt 0
printf 'Resolved all dependencies for %s ELF objects in the installed runtime.\n' "$count"
"""

LICENSES = rf"""
set -euo pipefail
for pair in \
  "/app/plezy/lib/app/resources/licenses:/app/share/licenses/{APP_ID}" \
  "/app/plezy/lib/app/resources/mpv/licenses:/app/share/licenses/{APP_ID}/mpv-build"; do
    resources="${{pair%%:*}}"
    shared="${{pair#*:}}"
    count=0
    while IFS= read -r -d '' f; do
        rel="${{f#$resources/}}"
        test -s "$shared/$rel" || {{ echo "Missing or empty licence text: $shared/$rel" >&2; exit 1; }}
        count=$((count + 1))
    done < <(find "$resources" -type f -print0)
    test "$count" -gt 0 || {{ echo "No licence texts found in $resources" >&2; exit 1; }}
    printf 'All %s licence texts present in %s and %s.\n' "$count" "$resources" "$shared"
done
"""

SANDBOX = r"""
set -euo pipefail
videos=$(xdg-user-dir VIDEOS)
test "$videos" = "$1" || { echo "The sandbox's Videos folder is $videos, not the host's $1" >&2; exit 1; }
test -d "$videos/Plezy" || { echo "The sandbox has no $videos/Plezy" >&2; exit 1; }
echo plezy > "$videos/Plezy/$2"
bus() {
    gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
        --method org.freedesktop.DBus.RequestName "$1" 4 2>&1
}
owned=$(bus "$3") || { echo "The session bus refused $3: $owned" >&2; exit 1; }
[[ "$owned" == "(uint32 1,)" ]] || { echo "Requesting $3 answered $owned" >&2; exit 1; }
if outside=$(bus org.mpris.MediaPlayer2.plezy); then
    echo "The session bus isn't the sandbox's filtered one: it gave org.mpris.MediaPlayer2.plezy ($outside)" >&2
    exit 1
fi
printf 'The sandbox writes to the host'\''s Videos/Plezy and may own %s.\n' "$3"
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arch", choices=("x64", "arm64"), help="defaults to the host architecture")
    args = parser.parse_args()
    architecture = {"x64": "x86_64", "arm64": "aarch64"}.get(args.arch)
    run = ["flatpak", "run", "--user", *([f"--arch={architecture}"] if architecture else []), "--command=bash", APP_ID, "-c"]

    subprocess.run([*run, CHECK], check=True)
    subprocess.run([*run, LICENSES], check=True)

    with tempfile.TemporaryDirectory(prefix=".check-flatpak-", dir=Path.home()) as temporary:
        host = Path(temporary)
        videos = host / "Videos"
        videos.mkdir()
        (host / "config").mkdir()
        (host / "config" / "user-dirs.dirs").write_text(f'XDG_VIDEOS_DIR="{videos}"\n', encoding="utf-8")
        probe = ".check-flatpak"
        sandbox = subprocess.run(
            [*run, SANDBOX, "sandbox", str(videos), probe, MPRIS_NAME],
            env={**os.environ, "XDG_CONFIG_HOME": str(host / "config")},
        )
        if sandbox.returncode != 0:
            raise SystemExit(f"The sandbox's check failed ({sandbox.returncode}): check finish-args")
        written = videos / "Plezy" / probe
        if not written.is_file() or written.read_text(encoding="utf-8") != "plezy\n":
            raise SystemExit(f"The sandbox's write to its Videos/Plezy didn't reach the host's {written}")
        print(f"The host has the file the sandbox wrote into {videos / 'Plezy'}.")


if __name__ == "__main__":
    main()
