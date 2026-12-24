#!/usr/bin/env python3
"""Generate offline flatpak-builder sources (generated/gradle-sources.json) for Plezy.

Runs Gradle online into a fresh temporary GRADLE_USER_HOME against the pinned Plezy
commit from flatpak.yml (with patches/plezy-offline-flatpak.patch applied and a stub
local mpv directory so no prebuilt libmpv binary is fetched), resolves every cached
artifact's exact upstream Maven repository URL and SHA-256, and writes a sorted
flatpak-builder source array into generated/gradle-sources.json.

Pass --verify-offline to also rebuild :app-desktop:createReleaseDistributable offline
using a fresh empty GRADLE_USER_HOME and the generated m2/ layout.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPOS = [
    "https://repo.maven.apache.org/maven2/",
    "https://dl.google.com/dl/android/maven2/",
    "https://plugins.gradle.org/m2/",
]
EDDE746_REPOS = [
    "https://maven.edde746.dev/",
    "https://edde746.github.io/maven/",
]


def parse_plezy_source_from_manifest(manifest_path: Path) -> tuple[str, str]:
    text = manifest_path.read_text(encoding="utf-8")
    m = re.search(
        r"-\s*name:\s*plezy\b.*?\n\s*sources:\s*\n\s*-\s*type:\s*git\s*\n"
        r"\s*url:\s*(\S+)(?:\s*\n\s*branch:\s*\S+)?\s*\n\s*commit:\s*([0-9a-f]{40})",
        text,
        re.DOTALL,
    )
    if not m:
        raise SystemExit(f"Could not parse plezy git url/commit from {manifest_path}")
    return m.group(1), m.group(2)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def find_flatpak_extension(name: str) -> Path | None:
    if not shutil.which("flatpak"):
        return None
    for ref in (f"{name}/x86_64/26.08", f"{name}//26.08"):
        res = subprocess.run(
            ["flatpak", "info", "--user", "--show-location", ref],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            return Path(res.stdout.strip()) / "files"
    return None


def find_sdk_openjdk() -> tuple[str | None, str | None, str | None]:
    gradle: str | None = None
    jdk27: str | None = None
    jdk25: str | None = None

    loc27 = find_flatpak_extension("org.freedesktop.Sdk.Extension.openjdk")
    if loc27:
        g = loc27 / "gradle" / "bin" / "gradle"
        j = loc27 / "jvm" / "openjdk-27"
        if g.is_file():
            gradle = str(g)
        if (j / "bin" / "java").is_file():
            jdk27 = str(j)

    loc25 = find_flatpak_extension("org.freedesktop.Sdk.Extension.openjdk25")
    if loc25:
        j = loc25 / "jvm" / "openjdk-25"
        if (j / "bin" / "java").is_file():
            jdk25 = str(j)

    return gradle, jdk27, jdk25


def head_exists(url: str, timeout: int = 20) -> bool:
    for attempt in range(4):
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "flatpak-plezy-gradle-sources/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return 200 <= resp.status < 400
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                return False
            if e.code == 405:
                # Some servers reject HEAD; fall back to a 1-byte GET
                req_get = urllib.request.Request(
                    url,
                    headers={"User-Agent": "flatpak-plezy-gradle-sources/1.0", "Range": "bytes=0-0"},
                )
                try:
                    with urllib.request.urlopen(req_get, timeout=timeout) as r2:
                        return 200 <= r2.status < 400
                except urllib.error.HTTPError as e2:
                    if e2.code in (404, 410):
                        return False
            if attempt == 3:
                return False
        except OSError:
            if attempt == 3:
                return False
        time.sleep(0.5 * (attempt + 1))
    return False


def build_module_url_map(items: list[tuple[str, str, str, str, Path]]) -> dict[tuple[str, str, str, str], str]:
    """Map (group, artifact, version, cached_name) -> remote_rel_path using Gradle .module metadata."""
    mapping: dict[tuple[str, str, str, str], str] = {}
    for group, artifact, version, filename, filepath in items:
        if not filename.endswith(".module"):
            continue
        try:
            meta = json.loads(filepath.read_text(encoding="utf-8"))
        except Exception:
            continue
        base_dir = f"{group.replace('.', '/')}/{artifact}/{version}"
        for variant in meta.get("variants") or []:
            for fentry in variant.get("files") or []:
                name = fentry.get("name")
                url = fentry.get("url")
                if name and url and name != url:
                    mapping[(group, artifact, version, name)] = posixpath.normpath(f"{base_dir}/{url}")
    return mapping


def resolve_artifact_entry(
    item: tuple[str, str, str, str, Path],
    module_url_map: dict[tuple[str, str, str, str], str],
) -> dict:
    group, artifact, version, filename, filepath = item
    group_path = group.replace(".", "/")
    default_rel = f"{group_path}/{artifact}/{version}/{filename}"
    rel_url = module_url_map.get((group, artifact, version, filename), default_rel)
    dest_rel_dir, dest_filename = posixpath.split(rel_url)
    repos = EDDE746_REPOS if (group == "dev.edde746" or group.startswith("dev.edde746.")) else DEFAULT_REPOS

    resolved_url = None
    for base in repos:
        candidate = base.rstrip("/") + "/" + rel_url
        if head_exists(candidate):
            resolved_url = candidate
            break
    if not resolved_url:
        raise RuntimeError(
            f"Could not resolve upstream URL for {group}:{artifact}:{version}/{filename} "
            f"(rel_url={rel_url}, tried {repos})"
        )

    return {
        "type": "file",
        "url": resolved_url,
        "sha256": sha256_file(filepath),
        "dest": f"m2/{dest_rel_dir}",
        "dest-filename": dest_filename,
    }


def collect_cached_artifacts(gradle_home: Path) -> list[tuple[str, str, str, str, Path]]:
    base = gradle_home / "caches" / "modules-2" / "files-2.1"
    if not base.is_dir():
        raise SystemExit(f"Gradle modules cache not found: {base}")

    seen: dict[tuple[str, str, str, str], Path] = {}
    for f in sorted(base.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(base)
        if len(rel.parts) != 5:
            continue
        group, artifact, version, _hash, filename = rel.parts
        key = (group, artifact, version, filename)
        if key in seen:
            existing_sha = sha256_file(seen[key])
            new_sha = sha256_file(f)
            if existing_sha != new_sha:
                raise SystemExit(
                    f"Conflicting duplicate artifact in cache for {key}: "
                    f"{seen[key]} ({existing_sha}) vs {f} ({new_sha})"
                )
            continue
        seen[key] = f

    return [(g, a, v, fn, fp) for (g, a, v, fn), fp in sorted(seen.items())]


def find_provisioned_jdks(gradle_home: Path) -> list[str]:
    jdks_dir = gradle_home / "jdks"
    found: list[str] = []
    if not jdks_dir.is_dir():
        return found
    for java in sorted(jdks_dir.rglob("bin/java")):
        if java.is_file() and os.access(java, os.X_OK):
            home = str(java.parent.parent)
            if home not in found:
                found.append(home)
    return found


def checkout_plezy(src_dir: Path, url: str, commit: str, patch_path: Path) -> None:
    src_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet"], cwd=src_dir, check=True)
    subprocess.run(["git", "remote", "add", "origin", url], cwd=src_dir, check=True)
    subprocess.run(["git", "fetch", "--depth", "1", "origin", commit], cwd=src_dir, check=True)
    subprocess.run(["git", "checkout", "--quiet", "--detach", "FETCH_HEAD"], cwd=src_dir, check=True)
    subprocess.run(["git", "apply", str(patch_path)], cwd=src_dir, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=REPO_ROOT / "flatpak.yml")
    parser.add_argument("--patch", type=Path, default=REPO_ROOT / "patches" / "plezy-offline-flatpak.patch")
    parser.add_argument("--plezy-url")
    parser.add_argument("--plezy-commit")
    parser.add_argument("--gradle", help="Path to gradle executable")
    parser.add_argument("--jdk27", help="Path to JDK 27 home")
    parser.add_argument("--jdk25", "--jbr25", dest="jdk25", help="Path to JDK 25 home (optional)")
    parser.add_argument("--output", type=Path, default=REPO_ROOT / "generated" / "gradle-sources.json")
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--verify-offline", action="store_true")
    parser.add_argument("--use-gradlew", action="store_true", help="Use ./gradlew instead of system/extension gradle")
    args = parser.parse_args()

    url, commit = (
        (args.plezy_url, args.plezy_commit)
        if args.plezy_url and args.plezy_commit
        else parse_plezy_source_from_manifest(args.manifest)
    )

    sdk_gradle, sdk_jdk27, sdk_jdk25 = find_sdk_openjdk()
    jdk27 = args.jdk27 or sdk_jdk27 or os.environ.get("JAVA_HOME")
    jdk25 = args.jdk25 or sdk_jdk25
    gradle_bin = None if args.use_gradlew else (args.gradle or sdk_gradle or shutil.which("gradle"))

    with tempfile.TemporaryDirectory(prefix="plezy-gradle-gen-") as tmp_str:
        tmp = Path(tmp_str)
        src_dir = tmp / "plezy"
        gradle_home = tmp / "gradle-home"
        gradle_home.mkdir()
        dummy_mpv = tmp / "dummy-mpv"
        (dummy_mpv / "licenses").mkdir(parents=True)
        (dummy_mpv / "licenses" / "stub.txt").write_text("stub\n", encoding="utf-8")

        print(f"Fetching {url} @ {commit}")
        checkout_plezy(src_dir, url, commit, args.patch.resolve())

        env = os.environ.copy()
        env["GRADLE_USER_HOME"] = str(gradle_home)
        env["PLEZY_ANDROID"] = "false"
        env["PLEZY_FLAVOR"] = "sideloaded"
        env.pop("PLEZY_SENTRY_DSN", None)
        if jdk27:
            env["JAVA_HOME"] = jdk27
            env["PATH"] = f"{Path(jdk27) / 'bin'}:{env.get('PATH', '')}"

        cmd = [gradle_bin if gradle_bin else "./gradlew"]
        cmd += [
            "--no-daemon",
            "--console=plain",
            f"-Pplezy.mpv.localDir={dummy_mpv}",
            f"-Pplezy.crashReports.commit={commit}",
        ]
        jdk_paths: list[str] = []
        if jdk27:
            jdk_paths.append(jdk27)
        if jdk25:
            jdk_paths.append(jdk25)
        if jdk_paths:
            cmd.append(f"-Porg.gradle.java.installations.paths={','.join(jdk_paths)}")
        if jdk27 and jdk25:
            cmd.append("-Porg.gradle.java.installations.auto-download=false")
        cmd.append(":app-desktop:createReleaseDistributable")

        print("Running Gradle to populate cache:", " ".join(cmd))
        try:
            subprocess.run(cmd, cwd=src_dir, env=env, check=True)
        finally:
            subprocess.run([cmd[0], "--stop"], cwd=src_dir, env=env, check=False)

        items = collect_cached_artifacts(gradle_home)
        module_url_map = build_module_url_map(items)
        if module_url_map:
            print(f"Found {len(module_url_map)} renamed artifact mapping(s) in .module metadata")
        print(f"Found {len(items)} cached artifacts; resolving upstream URLs with {args.workers} workers...")

        entries: list[dict] = []
        errors: list[str] = []
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(resolve_artifact_entry, item, module_url_map): item for item in items}
            for fut in as_completed(futs):
                try:
                    entries.append(fut.result())
                except Exception as exc:
                    errors.append(str(exc))

        if errors:
            for err in sorted(errors):
                print(f"ERROR: {err}")
            raise SystemExit(f"Failed to resolve {len(errors)} artifact(s)")

        entries.sort(key=lambda e: (e["dest"], e["dest-filename"]))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(entries)} entries to {args.output}")

        if args.verify_offline:
            print("Verifying 100% offline build against generated m2/ layout...")
            m2_dir = tmp / "m2"
            for group, artifact, version, filename, filepath in items:
                default_rel = f"{group.replace('.', '/')}/{artifact}/{version}/{filename}"
                rel_url = module_url_map.get((group, artifact, version, filename), default_rel)
                dest_rel_dir, dest_filename = posixpath.split(rel_url)
                dest = m2_dir / dest_rel_dir
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(filepath, dest / dest_filename)

            offline_home = tmp / "gradle-offline-home"
            offline_home.mkdir()
            all_jdks: list[str] = []
            for p in jdk_paths + find_provisioned_jdks(gradle_home):
                if p not in all_jdks:
                    all_jdks.append(p)

            offline_src = tmp / "plezy-offline"
            checkout_plezy(offline_src, url, commit, args.patch.resolve())

            offline_env = env.copy()
            offline_env["GRADLE_USER_HOME"] = str(offline_home)
            offline_cmd = [
                gradle_bin if gradle_bin else "./gradlew",
                "--offline",
                "--no-daemon",
                "--console=plain",
                f"-Pplezy.offlineRepo={m2_dir}",
                f"-Pplezy.mpv.localDir={dummy_mpv}",
                f"-Pplezy.crashReports.commit={commit}",
                f"-Porg.gradle.java.installations.paths={','.join(all_jdks)}",
                "-Porg.gradle.java.installations.auto-download=false",
                ":app-desktop:createReleaseDistributable",
            ]
            print("Running offline Gradle verification:", " ".join(offline_cmd))
            try:
                subprocess.run(offline_cmd, cwd=offline_src, env=offline_env, check=True)
            finally:
                subprocess.run([offline_cmd[0], "--stop"], cwd=offline_src, env=offline_env, check=False)
            print("OK: 100% offline Gradle build succeeded!")


if __name__ == "__main__":
    main()
