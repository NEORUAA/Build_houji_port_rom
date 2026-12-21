"""Read-only screening of an official houji OTA against a specific port build."""
import argparse
import json
from pathlib import Path
import tempfile
import zipfile

import ota


def check(port, candidate):
    with zipfile.ZipFile(port) as archive:
        if "build.json" not in archive.namelist():
            raise ValueError("Select a port ZIP containing build.json")
        info = json.loads(archive.read("build.json"))
    meta = ota.metadata(candidate, "houji")
    sources = (info["houji"], info["hongkong"])
    for field in ("sdk", "patch", "timestamp"):
        minimum = max(source[field] for source in sources)
        if meta[field] < minimum or (field == "timestamp" and meta[field] == minimum):
            raise ValueError(f"Incompatible {field}: candidate {meta[field]}, port {minimum}")
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp) / "houji"
        ota.extract(candidate, folder, ("vbmeta_system", "vbmeta", "boot", "init_boot"))
        for name in ("boot", "vbmeta", "vbmeta_system"):
            if ota.rollback(folder, name) < info["rollback"][name]:
                raise ValueError(f"Lower AVB rollback index: {name}")
    print("OTA metadata, signer and rollback checks passed.")
    print("Device acceptance, encrypted data migration and KernelSU still require testing.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("port", type=Path, help="The installed port ZIP")
    parser.add_argument("candidate", type=Path, help="New official houji full OTA")
    args = parser.parse_args()
    check(args.port, args.candidate)
