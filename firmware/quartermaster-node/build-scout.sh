#!/bin/sh
# Run from an activated ESP-IDF 5.5 environment. No flashing is performed.
set -eu
cd "$(dirname "$0")"
unset IDF_TARGET
dir=build-scout-c5
idf.py -B "$dir" -D SDKCONFIG="$dir/sdkconfig" \
    -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.defaults.esp32c5;sdkconfig.defaults.scout' \
    set-target esp32c5
idf.py -B "$dir" build
idf.py -B "$dir" merge-bin -o quartermaster-node-merged.bin
python package.py --scout-build "$dir"
