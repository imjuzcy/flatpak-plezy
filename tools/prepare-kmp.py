#!/usr/bin/env python3
"""Prepare staged KMP desktop app artifacts for flatpak-builder.

Reads pinned upstream commit, JDK toolchains, and Ubuntu libraries from upstream.json,
builds `:app-desktop:createReleaseDistributable`, validates the image and licence notices
with upstream's `linux_image.py`, and stages:

  <output-dir>/Plezy
  <output-dir>/ubuntu-libs
  <output-dir>/hicolor
"""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent.parent


def detect_arch() -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "x64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise SystemExit(f"Unsupported architecture: {machine}")


def file_digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def download_verified(url: str, dest: Path, algo: str, expected_hash: str) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file():
        actual = file_digest(dest, algo)
        if actual == expected_hash:
            print(f"Cached (verified {algo}): {dest}")
            return dest
        print(f"Checksum mismatch for cached {dest}; re-downloading")
        dest.unlink()

    tmp = dest.with_suffix(dest.suffix + ".tmp")
    if tmp.exists():
        tmp.unlink()

    print(f"Downloading {url} -> {dest}")
    if shutil.which("curl"):
        subprocess.run(
            ["curl", "-fsSL", "--retry", "3", "-o", str(tmp), url],
            check=True,
        )
    else:
        urllib.request.urlretrieve(url, tmp)

    actual = file_digest(tmp, algo)
    if actual != expected_hash:
        tmp.unlink(missing_ok=True)
        raise SystemExit(
            f"Checksum mismatch for {url}: expected {algo}:{expected_hash}, got {actual}"
        )

    tmp.replace(dest)
    print(f"Verified {algo}: {dest}")
    return dest


def find_java_home(extract_dir: Path) -> Path:
    candidates = sorted(p.parent.parent for p in extract_dir.glob("*/bin/java"))
    if (extract_dir / "bin" / "java").is_file():
        return extract_dir
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        return candidates[0]
    raise SystemExit(f"Could not find bin/java under {extract_dir}")


def unpack_toolchain(archive: Path, extract_dir: Path, stamp_value: str) -> Path:
    stamp = extract_dir / ".stamp"
    if stamp.is_file() and stamp.read_text().strip() == stamp_value:
        java_home = find_java_home(extract_dir)
        print(f"Using cached toolchain: {java_home}")
        return java_home

    if extract_dir.exists():
        shutil.rmtree(extract_dir)
    extract_dir.mkdir(parents=True, exist_ok=True)

    print(f"Extracting {archive} -> {extract_dir}")
    with tarfile.open(archive, "r:gz") as tf:
        tf.extractall(extract_dir)

    java_home = find_java_home(extract_dir)
    stamp.write_text(stamp_value + "\n")
    return java_home


def checkout_upstream(src_dir: Path, url: str, commit: str) -> None:
    git_dir = src_dir / ".git"
    if not git_dir.is_dir():
        src_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init"], cwd=src_dir, check=True)
        subprocess.run(["git", "remote", "add", "origin", url], cwd=src_dir, check=True)
    else:
        subprocess.run(
            ["git", "remote", "set-url", "origin", url],
            cwd=src_dir,
            check=True,
        )

    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=src_dir,
        capture_output=True,
        text=True,
    )
    if head.returncode == 0 and head.stdout.strip() == commit:
        print(f"Upstream source already at {commit}: {src_dir}")
        subprocess.run(["git", "reset", "--hard", commit], cwd=src_dir, check=True)
        return

    print(f"Fetching {url} @ {commit}")
    subprocess.run(
        ["git", "fetch", "--depth", "1", "origin", commit],
        cwd=src_dir,
        check=True,
    )
    subprocess.run(
        ["git", "checkout", "--force", "FETCH_HEAD"],
        cwd=src_dir,
        check=True,
    )
    subprocess.run(
        ["git", "reset", "--hard", commit],
        cwd=src_dir,
        check=True,
    )


def load_linux_image_module(src_dir: Path):
    module_path = src_dir / "desktop" / "app" / "packaging" / "linux" / "linux_image.py"
    if not module_path.is_file():
        raise SystemExit(f"Missing upstream linux_image.py: {module_path}")
    spec = importlib.util.spec_from_file_location("linux_image", module_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Failed to load spec for {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def replace_dir(src: Path, dst: Path, symlinks: bool = False) -> None:
    if dst.exists() or dst.is_symlink():
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    shutil.copytree(src, dst, symlinks=symlinks)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--arch",
        choices=("x64", "arm64"),
        default=detect_arch(),
        help="Target architecture (default: host architecture)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "upstream.json",
        help="Path to upstream.json",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPO_ROOT / "generated",
        help="Output staging directory (default: generated/)",
    )
    args = parser.parse_args()

    config = json.loads(args.config.read_text(encoding="utf-8"))
    arch = args.arch
    output_dir = args.output_dir.resolve()
    src_dir = output_dir / "src"
    cache_dir = output_dir / "cache"
    output_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    plezy_cfg = config["plezy"]
    checkout_upstream(src_dir, plezy_cfg["url"], plezy_cfg["commit"])

    jdk27_cfg = config["jdk27"][arch]
    jdk27_archive = download_verified(
        jdk27_cfg["url"],
        cache_dir / f"jdk27-{arch}.tar.gz",
        "sha256",
        jdk27_cfg["sha256"],
    )
    jdk27_home = unpack_toolchain(jdk27_archive, cache_dir / f"jdk27-{arch}", jdk27_cfg["sha256"])

    jbr25_cfg = config["jbr25"][arch]
    jbr25_archive = download_verified(
        jbr25_cfg["url"],
        cache_dir / f"jbr25-{arch}.tar.gz",
        "sha512",
        jbr25_cfg["sha512"],
    )
    jbr25_home = unpack_toolchain(jbr25_archive, cache_dir / f"jbr25-{arch}", jbr25_cfg["sha512"])

    gradle_env = os.environ.copy()
    gradle_env["JAVA_HOME"] = str(jdk27_home)
    gradle_env["PATH"] = f"{jdk27_home / 'bin'}:{gradle_env.get('PATH', '')}"
    gradle_env["PLEZY_ANDROID"] = "false"
    gradle_env["PLEZY_FLAVOR"] = "sideloaded"
    gradle_env.pop("PLEZY_SENTRY_DSN", None)

    print(f"Building :app-desktop:createReleaseDistributable with JAVA_HOME={jdk27_home} and JBR={jbr25_home}")
    try:
        subprocess.run(
            [
                "./gradlew",
                "--console=plain",
                f"-Porg.gradle.java.installations.paths={jbr25_home},{jdk27_home}",
                "-Porg.gradle.java.installations.auto-download=false",
                ":app-desktop:createReleaseDistributable",
            ],
            cwd=src_dir,
            env=gradle_env,
            check=True,
        )
    finally:
        subprocess.run(
            ["./gradlew", "--stop"],
            cwd=src_dir,
            env=gradle_env,
            check=False,
        )

    app_image = src_dir / "desktop" / "app" / "build" / "compose" / "binaries" / "main-release" / "app" / "Plezy"
    if not app_image.is_dir():
        raise SystemExit(f"Expected built app image not found: {app_image}")

    ubuntu_cfg = config["ubuntu_libs"]
    base_url = ubuntu_cfg["base_url"].rstrip("/")
    deb_cache = cache_dir / "debs"
    unpacked_dir = cache_dir / "ubuntu-unpacked" / arch
    if unpacked_dir.exists():
        shutil.rmtree(unpacked_dir)
    unpacked_dir.mkdir(parents=True, exist_ok=True)

    for entry in ubuntu_cfg[arch]:
        deb_file = entry["file"]
        deb_path = download_verified(
            f"{base_url}/{deb_file}",
            deb_cache / deb_file,
            "sha256",
            entry["sha256"],
        )
        print(f"Unpacking {deb_path} -> {unpacked_dir}")
        subprocess.run(["dpkg-deb", "-x", str(deb_path), str(unpacked_dir)], check=True)

    linux_image = load_linux_image_module(src_dir)
    problems = linux_image.check_image(app_image, arch)
    if problems:
        raise SystemExit("Image validation failed:\n" + "\n".join(f"  - {p}" for p in problems))

    architecture, machine = linux_image.ARCHITECTURES[arch]
    resolved_libs: dict[str, Path] = {}
    for soname, (package, folder) in linux_image.UBUNTU_LIBS.items():
        found = sorted(unpacked_dir.rglob(soname))
        if not found or linux_image.elf_machine(found[0].resolve()) != machine:
            raise SystemExit(f"{unpacked_dir}: no {architecture} {soname}")
        notice = sorted(unpacked_dir.rglob(f"doc/{package}/copyright"))
        if not notice:
            raise SystemExit(f"{unpacked_dir}: no usr/share/doc/{package}/copyright")
        problem = linux_image.notice_problem(app_image, package, folder, notice[0])
        if problem:
            raise SystemExit(f"Licence notice check failed: {problem}")
        resolved_libs[soname] = found[0].resolve()

    print("Staging Plezy/, ubuntu-libs/, and hicolor/ into", output_dir)
    replace_dir(app_image, output_dir / "Plezy", symlinks=True)

    libs_out = output_dir / "ubuntu-libs"
    if libs_out.exists():
        shutil.rmtree(libs_out)
    libs_out.mkdir(parents=True, exist_ok=True)
    for soname, lib_path in resolved_libs.items():
        dest = libs_out / soname
        shutil.copyfile(lib_path, dest)
        dest.chmod(0o644)

    replace_dir(src_dir / "desktop" / "app" / "icons" / "hicolor", output_dir / "hicolor")
    print(f"Prepared KMP Flatpak artifacts for {arch} in {output_dir}")


if __name__ == "__main__":
    main()
