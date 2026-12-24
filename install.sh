#!/bin/sh
# Install runthere with uv, on Linux or macOS.
#
#     sh install.sh            the newest code from the GitHub repository
#     sh install.sh SPEC       anything else `uv tool install` accepts
#
# This script downloads and runs nothing by itself. It asks uv to install runthere;
# uv fetches it, and the one library it needs, as for any package. It does not
# install uv, start a worker, install a service or change your shell's files.

set -eu

REPOSITORY=https://github.com/ApoorvSaxena0109/runthere

say() { printf '%s\n' "$*"; }
stop() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

main() {
    [ "$#" -le 1 ] || stop "give at most one thing to install"
    case ${1:-} in
        -*) stop "usage: sh install.sh [SPEC]" ;;
    esac

    command -v uv >/dev/null 2>&1 || stop "uv is needed and was not found. This script does not install it for you.
See https://docs.astral.sh/uv/getting-started/installation/ and run this again,
or install the latest release with pipx:  pipx install runthere"

    source=${1:-}
    if [ -z "$source" ]; then
        # A Mac without the developer tools has a git that only offers to install them.
        if command -v git >/dev/null 2>&1 &&
            { [ "$(uname -s 2>/dev/null)" != Darwin ] || xcode-select -p >/dev/null 2>&1; }; then
            source=git+$REPOSITORY
        else
            source=$REPOSITORY/archive/refs/heads/main.tar.gz
        fi
    fi

    say "Running: uv tool install $source"
    uv tool install "$source"

    say ""
    if command -v runthere >/dev/null 2>&1; then
        say "Installed. Check it with:  runthere --version"
    else
        say "Installed, but its folder is not on your PATH. Run \`uv tool update-shell\`,"
        say "then open a new terminal."
    fi
    say "On the machine that will do the work:  runthere serve"
}

# Called last, so that a half-downloaded copy of this file does nothing.
main "$@"
