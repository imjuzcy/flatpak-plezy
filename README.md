# flatpak-plezy

Flatpak packaging repository for [Plezy](https://github.com/edde746/plezy) (`kmp-beta` branch (`3.0.0-beta.*`), Kotlin Multiplatform + Compose Multiplatform desktop build), built **from source** offline inside `flatpak-builder --sandbox`.

Note: Copilot is used in this repository. I (the human) check and verify the code proposed by Copilot thoroughly before merging, but if you oppose Copilot being used at all, this repository might not be for you.

## What is built from source

- **OpenJDK 27 & Gradle** via Flathub's `org.freedesktop.Sdk.Extension.openjdk//26.08` and boot JDK 25 via `org.freedesktop.Sdk.Extension.openjdk25//26.08`.
- **JetBrains Runtime 25** (`jbr-release-25.0.5.1b635.117`) compiled from source for Linux Wayland support and slimmed into the app image by `jlink` (the build JDK is removed in `cleanup`).
- **`libmpv` stack** (`hwdata`, `libdisplay-info`, `lua5.2`, `mujs`, `nv-codec-headers`, patched `ffmpeg`, patched `libplacebo`, patched `libass`, and patched `mpv` matching `edde746/mpv-build`'s Linux series, reusing `dav1d`, `shaderc`, `wayland`, and `libbz2` from `org.freedesktop.Platform//26.08`). No Ubuntu `.deb` compatibility libraries or prebuilt `libmpv` binaries are used.
- **Plezy desktop app** compiled offline with `gradle --offline :app-desktop:createReleaseDistributable` using `generated/gradle-sources.json` and `patches/plezy-offline-flatpak.patch`.

## Contents

- `flatpak.yml`: Flatpak manifest building Noto Sans, native dependencies, `libmpv`, JetBrains Runtime 25, and Plezy from source.
- `patches/`: Patches for JetBrains Runtime 25 compatibility and Plezy's offline local-repo / local-`libmpv` hooks.
- `tools/generate-gradle-sources.py`: Generates the gitignored `generated/gradle-sources.json` offline Maven source list (supports `--verify-offline`).
- `tools/check-flatpak.py`: Verifies ELF dependencies, licence notices, and sandbox permissions inside the installed Flatpak runtime.
- `extra/`: Desktop file and AppStream metadata.

## Local build

Prerequisites (Ubuntu 24.04):

```bash
sudo apt-get install -y \
  git python3 flatpak flatpak-builder elfutils patch unzip dbus ca-certificates desktop-file-utils appstream
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user --noninteractive -y flathub \
  org.freedesktop.Platform//26.08 \
  org.freedesktop.Sdk//26.08 \
  org.freedesktop.Sdk.Extension.openjdk//26.08 \
  org.freedesktop.Sdk.Extension.openjdk25//26.08
```

Generate offline Gradle sources, build the Flatpak, verify it inside the runtime, and export a bundle:

```bash
python3 tools/generate-gradle-sources.py
flatpak-builder --arch=x86_64 --force-clean --sandbox --user --disable-rofiles-fuse --repo=./repo --install build flatpak.yml
dbus-run-session -- python3 tools/check-flatpak.py --arch x64
mkdir -p release
flatpak build-bundle -vv --arch=x86_64 --runtime-repo=https://flathub.org/repo/flathub.flatpakrepo ./repo ./release/com.edde746.plezy.flatpak com.edde746.plezy
```

## Build and release

This repository builds the Flatpak bundle with GitHub Actions using `.github/workflows/build.yml`.

## License

This repository is licensed under **GPL-3.0-only**. See [LICENSE](./LICENSE).
