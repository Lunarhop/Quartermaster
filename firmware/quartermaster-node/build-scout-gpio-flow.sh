#!/bin/sh
# Explicit experimental record-flow build. No flash or release packaging.
set -eu
cd "$(dirname "$0")"
unset IDF_TARGET
# The reviewed image also depends on CMake's generated archive/link order.
if [ "$(cmake --version | sed -n '1p')" != 'cmake version 4.0.3' ]; then
    echo 'Scout GPIO requires the reviewed CMake 4.0.3 build tool.' >&2
    exit 1
fi
# The reviewed image embeds the numeric SDK spelling used by packaged IDF.
# IDF's supported version.txt input takes precedence over a Git tag's "v" prefix.
# Keep existing SDK files untouched; an isolated Git checkout needs a temporary override.
case "$(idf.py --version)" in
    'ESP-IDF 5.5.5'|'ESP-IDF v5.5.5') ;;
    *) echo 'Scout GPIO requires the reviewed ESP-IDF 5.5.5 toolchain.' >&2; exit 1 ;;
esac
sdk=$(cd "${IDF_PATH:?IDF_PATH is required}" && pwd -P)
version_file="$sdk/version.txt"
state=
created=0
cleanup_version() {
    result=$?
    trap - 0
    if [ "$created" -eq 1 ]; then
        if [ ! -L "$version_file" ] && [ "$version_file" -ef "$state/created" ] &&
                cmp -s "$state/expected" "$version_file"; then
            rm "$version_file"
        else
            echo 'SDK version.txt changed during the build; leaving it untouched.' >&2
            result=1
        fi
    fi
    if [ -n "$state" ]; then
        rm -f "$state/created" "$state/expected"
        rmdir "$state"
    fi
    exit "$result"
}
if [ -e "$version_file" ] || [ -L "$version_file" ]; then
    if [ -L "$version_file" ] || [ ! -f "$version_file" ] ||
            [ "$(tr -d '\r' < "$version_file")" != '5.5.5' ]; then
        echo 'SDK version.txt is not the reviewed numeric 5.5.5 input; leaving it untouched.' >&2
        exit 1
    fi
else
    state=$(mktemp -d "$sdk/.quartermaster-scout-version.XXXXXX")
    trap cleanup_version 0
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    printf '%s\n' '5.5.5' > "$state/expected"
    cp "$state/expected" "$state/created"
    # A concurrent creator wins: never overwrite a file that appeared after the check.
    ln "$state/created" "$version_file"
    created=1
fi
dir=build-scout-gpio-flow-c5
idf.py -B "$dir" -D SDKCONFIG="$dir/sdkconfig" \
    -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.esp32c5;sdkconfig.defaults.scout-gpio-flow' \
    set-target esp32c5
idf.py -B "$dir" build
idf.py -B "$dir" merge-bin -o quartermaster-node-merged.bin
python ../../tools/check_scout_gpio_build.py --flow "$dir"
