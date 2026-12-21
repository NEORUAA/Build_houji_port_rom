"""Package only reviewed physical houji partitions from the signed base OTA."""
import gzip
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from flash import ORDER, REQUIRED, SYSTEM


def inventory(ota, dynamic):
    output = subprocess.check_output(["payload-dumper-go", "-l", "-m", ota], text=True)
    names = set()
    for line in output.splitlines():
        name, size = line.strip().split(":")
        if not re.fullmatch(r"[a-z0-9_-]+", name) or not size.isdigit() or name in names:
            raise ValueError(f"Unexpected partition listing: {line}")
        names.add(name)
    if not set(dynamic).union(REQUIRED, {"vbmeta", "vbmeta_system"}) <= names:
        raise ValueError("Incomplete base payload")
    unknown = names.difference(dynamic, ORDER)
    if unknown or "super" in names:
        raise ValueError(f"Review changed OTA partition layout before flashing: {unknown}")
    return sorted(names)


def kernel_kmi(boot):
    data = boot.read_bytes()
    if data[:8] != b"ANDROID!" or int.from_bytes(data[40:44], "little") not in (3, 4):
        raise ValueError("Unsupported boot header")
    kernel = data[4096:4096 + int.from_bytes(data[8:12], "little")]
    if kernel.startswith(b"\x1f\x8b"):
        kernel = gzip.decompress(kernel)
    elif kernel.startswith((b"\x02\x21\x4c\x18", b"\x04\x22\x4d\x18")):
        kernel = subprocess.check_output(["lz4", "-dc"], input=kernel)
    matches = set(re.findall(rb"Linux version (\d+\.\d+)\.\d+-(android\d+)-", kernel))
    if len(matches) != 1:
        raise ValueError("Cannot identify a unique KMI in the base boot image")
    version, android = matches.pop()
    return android.decode() + "-" + version.decode()


def collect(base, dest, info):
    names = [p for p in ORDER if p not in SYSTEM and (base / f"{p}.img").is_file()]
    if not REQUIRED.issubset(names):
        raise ValueError("Incomplete firmware")
    info["firmware"] = names
    files = {f"firmware-update/{name}.img": base / f"{name}.img" for name in names}
    ksud = os.environ.get("KSUD") or shutil.which("ksud")
    if not ksud:
        raise ValueError("Install official ksud or set KSUD to its executable path")
    kmi = kernel_kmi(base / "boot.img")
    original = base / "init_boot.img"
    with tempfile.TemporaryDirectory(dir=dest) as output:
        subprocess.run([ksud, "boot-patch", "-b", original.resolve(), "--kmi", kmi,
                        "-o", Path(output).resolve()], check=True)
        patched, = Path(output).glob("*.img")
        data = patched.read_bytes()
        if not data.startswith(b"ANDROID!") or data == original.read_bytes() or len(data) > original.stat().st_size:
            raise ValueError("Invalid KernelSU patch")
        target = dest / "init_boot-kernelsu.img"
        patched.replace(target)
    files["firmware-update/init_boot-kernelsu.img"] = target
    info["kernelsu"] = {"kmi": kmi, "version": subprocess.check_output([ksud, "--version"], text=True).strip()}
    return files
