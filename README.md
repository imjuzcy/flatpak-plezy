# flatpak-plezy

Flatpak packaging repository for [Plezy](https://github.com/edde746/plezy) (`kmp-rewrite` branch, Kotlin Multiplatform + Compose Multiplatform desktop build).

Note: Copilot is used in this repository. I (the human) check and verify the code proposed by Copilot thoroughly before merging, but if you oppose Copilot being used at all, this repository might not be for you.

## Contents

- `upstream.json`: Pinned upstream `edde746/plezy` commit, JDK toolchains (Temurin 27 and JetBrains Runtime 25), and Ubuntu 24.04 `.deb` compatibility libraries required by `libmpv`.
- `tools/prepare-kmp.py`: Downloads and verifies the pinned source and toolchains, builds `:app-desktop:createReleaseDistributable`, validates the image and licence notices using upstream's `linux_image.py`, and stages artifacts into `generated/`.
- `flatpak.yml`: Flatpak manifest matching upstream's `desktop/app/packaging/linux/com.edde746.plezy.json` (uses `org.freedesktop.Platform//26.08` and bundles static hinted Noto Sans TTFs).
- `extra/`: Desktop file and AppStream metadata.

## Local build

Prerequisites (Ubuntu 24.04):

```bash
sudo apt-get install -y --no-install-recommends \
  git python3 flatpak flatpak-builder unzip binutils zstd dbus ca-certificates desktop-file-utils appstream
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user --noninteractive -y flathub org.freedesktop.Platform//26.08 org.freedesktop.Sdk//26.08
```

Stage the KMP app image, build the Flatpak, verify it inside the runtime, and export a bundle:

```bash
python3 tools/prepare-kmp.py --arch x64
flatpak-builder --arch=x86_64 --force-clean --sandbox --user --disable-rofiles-fuse --repo=./repo --install build flatpak.yml
dbus-run-session -- python3 generated/src/desktop/app/packaging/linux/check-flatpak.py --arch x64
mkdir -p release
flatpak build-bundle -vv --arch=x86_64 --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo ./repo ./release/com.edde746.plezy.flatpak com.edde746.plezy
```

## Build and release

This repository builds the Flatpak bundle with GitHub Actions using `.github/workflows/build.yml`.

## License

This repository is licensed under **GPL-3.0-only**. See [LICENSE](./LICENSE).
