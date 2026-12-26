# What is installed, as `key=value` lines, one at a time, so that whatever was found
# before a timeout is kept. `runthere check` runs this same script on both machines,
# from an empty folder.

# macOS has stand-ins in /usr/bin that open an installer window when they are run.
developer_tools=yes
java_runtime=yes
if [ "$(uname -s)" = Darwin ]; then
    xcode-select -p >/dev/null 2>&1 || developer_tools=no
    /usr/libexec/java_home >/dev/null 2>&1 || java_runtime=no
fi

usable() {
    found=$(command -v "$1" 2>/dev/null) || return 1
    case $found in
        /usr/bin/java) [ "$java_runtime" = yes ] ;;
        /usr/bin/python3 | /usr/bin/gcc | /usr/bin/g++ | /usr/bin/clang | /usr/bin/make | /usr/bin/git)
            [ "$developer_tools" = yes ] ;;
    esac
}

# report NAME COMMAND [ARGUMENT...]: the first version number the command prints
report() {
    name=$1
    shift
    usable "$1" || return 0
    version=$("$@" 2>&1 | grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)*' | head -n 1)
    if [ -n "$version" ]; then
        printf '%s=%s\n' "$name" "$version"
    fi
}

if usable python3; then
    report python3 python3 -I --version
    if python3 -I -c 'import ensurepip, venv' >/dev/null 2>&1; then
        echo venv=yes
    else
        echo venv=no
    fi
    # Read from the package metadata: importing them can take very long.
    python3 -I -c '
from importlib.metadata import version

for name in ("torch", "tensorflow", "jax", "numpy"):
    try:
        print(name + "=" + version(name), flush=True)
    except Exception:
        pass
' 2>/dev/null
fi
report node node --version
report gcc gcc --version
report g++ g++ --version
report clang clang --version
report make make --version
report cmake cmake --version
report cargo cargo --version
report go go version
report java java -version
report docker docker --version
report nvcc nvcc --version
report git git --version
report uv uv --version
report ffmpeg ffmpeg -version
