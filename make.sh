#!/usr/bin/env bash
set -euo pipefail

# Preserve the original Houji workflow argument order.
donor=${1:?Expected hongkong full OTA URL}
base=${2:?Expected houji full OTA URL}
env_file=${3:-}
cd "${4:-$(dirname "$0")}"
mkdir -p work
ota=$(mktemp -d work/ota.XXXXXXXX)
trap 'rm -r -- "$ota"' EXIT

fetch_ota() {
    curl --proto '=https' --fail --location --retry 3 --connect-timeout 30 \
        --speed-limit 1024 --speed-time 120 --output "$2" -- "$1"
}

fetch_ota "$base" "$ota/houji.zip"
fetch_ota "$donor" "$ota/hongkong.zip"
python3 -u - "$ota" "$env_file" <<'PYTHON'
from pathlib import Path
import sys
import build

folder = Path(sys.argv[1])
package, info = build.main(folder / "houji.zip", folder / "hongkong.zip", disposable=True)
if sys.argv[2]:
    with open(sys.argv[2], "a") as env:
        print("rom_name=" + package.stem, file=env)
        print("port_os_version=" + info["hongkong"]["version"], file=env)
        print("vendor_os_version=" + info["houji"]["version"], file=env)
PYTHON
