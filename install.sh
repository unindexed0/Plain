#!/bin/sh
# The latest release notes give the install command for Linux, macOS, and Windows with Git Bash.
#
# It downloads the newest release for this computer, checks its SHA-256, unpacks it into ~/.plain and puts the
# plain command in ~/.local/bin, adding that folder to PATH if it isn't there. A release carries its own C
# compiler and garbage collector, so nothing else needs installing. To remove plain: rm -rf ~/.plain ~/.local/bin/plain
#
# PLAIN_VERSION=v0.3.0 picks a release; PLAIN_HOME and PLAIN_INSTALL_DIR pick the two folders;
# PLAIN_NO_MODIFY_PATH=1 leaves PATH alone; PLAIN_DOWNLOAD is another place with the same files (a mirror).
set -eu

REPO="${PLAIN_REPO:-unindexed0/Plain}"
HOME_DIR="${PLAIN_HOME:-$HOME/.plain}"
BIN="${PLAIN_INSTALL_DIR:-$HOME/.local/bin}"
update=no
if [ "${1:-}" = --update ]; then
  update=yes
  version=$2
  HOME_DIR=$3
  previous_version=$4
fi
if [ -z "$REPO" ] && { [ -z "${PLAIN_DOWNLOAD:-}" ] || { [ "$update" = no ] && [ -z "${PLAIN_VERSION:-}" ]; }; }; then
  echo "Use the installer from a Plain release or set PLAIN_REPO to its GitHub repository." >&2
  exit 1
fi

case "$(uname -s)" in
  Linux) os=linux ;;
  Darwin) os=macos ;;
  MINGW* | MSYS* | CYGWIN*)
    if [ -z "$REPO" ]; then
      echo "Run install.ps1 from PowerShell when using a local release archive." >&2
      exit 1
    fi
    PLAIN_REPO="$REPO" exec powershell.exe -NoProfile -NonInteractive -Command \
      '$ErrorActionPreference = "Stop"; Invoke-Expression ((Invoke-WebRequest -UseBasicParsing "https://raw.githubusercontent.com/$env:PLAIN_REPO/main/install.ps1").Content)'
    ;;
  *) echo "Plain has builds for Linux, macOS, and 64-bit Windows." >&2; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64 | amd64) arch=x86_64 ;;
  arm64 | aarch64) arch=aarch64 ;;
  *) echo "There is no build of plain for $(uname -m); build it from the source: cargo install --path compiler-rs" >&2; exit 1 ;;
esac
# A terminal running under Rosetta on an Apple silicon Mac still gets the build for Apple silicon
if [ "$os" = macos ] && [ "$arch" = x86_64 ] && [ "$(sysctl -n sysctl.proc_translated 2>/dev/null || true)" = 1 ]; then
  arch=aarch64
fi

if [ "$update" = yes ]; then
  :
elif [ -n "${PLAIN_VERSION:-}" ]; then
  version="$PLAIN_VERSION"
else
  version=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n 1)
  # The API answers 60 requests an hour for each address; past that, the release page's own address says it
  [ -n "$version" ] || version=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest" | sed -n 's|.*/releases/tag/||p')
fi
case "$version" in
  "" | [!a-zA-Z0-9]* | *[!a-zA-Z0-9._-]*)
    echo "I couldn't find a release of plain. Build it from the source: cargo install --path compiler-rs" >&2
    exit 1 ;;
esac

name="plain-$version-$arch-$os"
url="${PLAIN_DOWNLOAD:-https://github.com/$REPO/releases/download}/$version/$name.tar.gz"
mkdir -p "$(dirname "$HOME_DIR")"
work=$(mktemp -d "$(dirname "$HOME_DIR")/.plain-stage.XXXXXXXX")
lock="$HOME_DIR.update-lock"
locked=no
legacy_stage=
cleanup() {
  if [ -d "$work/previous" ] && [ ! -e "$HOME_DIR" ]; then
    if ! mv "$work/previous" "$HOME_DIR"; then
      echo "I couldn't restore Plain. The previous installation is in $work/previous." >&2
      return
    fi
  fi
  rm -rf "$work"
  if [ -n "$legacy_stage" ]; then rm -f "$legacy_stage"; fi
  if [ "$locked" = yes ]; then rmdir "$lock"; fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
lock_install() {
  mkdir "$lock" 2>/dev/null || {
    echo "I couldn't lock the Plain installation at $lock. Another installer may be running." >&2
    exit 1
  }
  locked=yes
}
if [ "$update" = yes ]; then
  lock_install
  active=$("$HOME_DIR/bin/plain" --version)
  case "$active" in
    "plain ${version#v} "*) echo "Plain ${version#v} is up to date."; exit 0 ;;
    "plain $previous_version "*) ;;
    *) echo "This Plain installation changed. Run plain update again." >&2; exit 1 ;;
  esac
fi

echo "Downloading plain $version for $arch $os"
curl -fSL --progress-bar --proto '=https,file' --proto-redir '=https' --connect-timeout 10 --max-time 180 \
  "$url" -o "$work/$name.tar.gz" || {
  echo "Release $version has no build for $arch $os." >&2
  exit 1
}
curl -fsSL --proto '=https,file' --proto-redir '=https' --connect-timeout 10 --max-time 30 \
  --max-filesize 4096 "$url.sha256" -o "$work/$name.tar.gz.sha256"
expected=$(awk 'NR==1 {print tolower($1)}' "$work/$name.tar.gz.sha256")
if command -v sha256sum >/dev/null; then
  calculated=$(sha256sum < "$work/$name.tar.gz")
else
  calculated=$(shasum -a 256 < "$work/$name.tar.gz")
fi
if [ "${#expected}" -ne 64 ] || [ "$expected" != "${calculated%% *}" ]; then
  echo "The download does not match its SHA-256, so it was not installed." >&2
  exit 1
fi
tar xzf "$work/$name.tar.gz" -C "$work"
replace_install() {
  printf '%s\n' "$version" > "$work/$name/.plain-install"
  if [ -e "$HOME_DIR" ] || [ -L "$HOME_DIR" ]; then
    mv "$HOME_DIR" "$work/previous"
  fi
  mv "$work/$name" "$HOME_DIR"
}

if [ "$update" = yes ]; then
  if [ ! -x "$work/$name/bin/plain" ] || [ ! -x "$work/$name/lib/plain/zig/zig" ] ||
      [ ! -f "$work/$name/lib/plain/gc/lib/libgc.a" ]; then
    echo "The release does not contain Plain and its bundled compiler." >&2
    exit 1
  fi
  staged=$("$work/$name/bin/plain" --version)
  case "$staged" in
    "plain ${version#v} "*) ;;
    *) echo "The downloaded Plain does not report version $version." >&2; exit 1 ;;
  esac
  replace_install
  echo "Updated to $staged."
  exit 0
fi

mkdir -p "$BIN"

if [ -x "$work/$name/bin/plain" ]; then
  lock_install
  replace_install
  ln -sf "$HOME_DIR/bin/plain" "$BIN/plain"
  own_compiler=yes
else
  # releases before v0.3.0 hold only the plain command
  if [ ! -f "$work/$name/plain" ]; then
    echo "The release does not contain a Plain executable." >&2
    exit 1
  fi
  if [ -d "$BIN/plain" ]; then
    echo "The Plain command path is a directory: $BIN/plain" >&2
    exit 1
  fi
  legacy_stage=$(mktemp "$BIN/.plain-install.XXXXXXXX")
  cp "$work/$name/plain" "$legacy_stage"
  chmod a+rx "$legacy_stage"
  mv -f "$legacy_stage" "$BIN/plain"
  legacy_stage=
  own_compiler=no
fi
echo "Installed $("$BIN/plain" --version) in $BIN"

case ":$PATH:" in
  *":$BIN:"*) path_ready=yes ;;
  *) path_ready=no ;;
esac
if [ "$path_ready" = no ] && [ -z "${PLAIN_NO_MODIFY_PATH:-}" ]; then
  line="export PATH=\"$BIN:\$PATH\""
  case "${SHELL:-}" in
    */zsh) rc="${ZDOTDIR:-$HOME}/.zshrc" ;;
    */bash) if [ "$os" = macos ]; then rc="$HOME/.bash_profile"; else rc="$HOME/.bashrc"; fi ;;
    */fish) rc="$HOME/.config/fish/config.fish"; line="fish_add_path \"$BIN\"" ;;
    *) rc="$HOME/.profile" ;;
  esac
  mkdir -p "$(dirname "$rc")"
  if ! grep -qsF "$line" "$rc"; then
    printf '\n# plain\n%s\n' "$line" >> "$rc"
    echo "Added $BIN to PATH in $rc"
  fi
fi

if [ "$own_compiler" = yes ]; then
  # The first build prepares Zig's C library for this computer (once, a few seconds); do it now
  echo "Getting the C compiler ready"
  printf 'say "Plain is ready.".\n' > "$work/ready.eng"
  if "$BIN/plain" build "$work/ready.eng" -o "$work/ready" >/dev/null && "$work/ready"; then
    :
  else
    echo "Building a first program failed." >&2
    if [ -n "$REPO" ]; then
      echo "Please report it at https://github.com/$REPO/issues" >&2
    fi
    exit 1
  fi
else
  echo "This release needs clang and the Boehm GC to build programs (on Ubuntu or Debian: sudo apt install clang libgc-dev)."
fi

[ "$path_ready" = yes ] || echo "Open a new terminal (or run: export PATH=\"$BIN:\$PATH\") to use plain."
echo 'Try it: echo '\''say "Hello" five times.'\'' > hello.eng && plain run hello.eng'
