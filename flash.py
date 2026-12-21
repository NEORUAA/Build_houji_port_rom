"""Houji data-preserving fastboot installer."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

# Review new physical targets before allowing writes. Never flash arbitrary files.
ORDER = """
abl xbl xbl_config cpucp_dtb shrm aop aop_config tz devcfg featenabler hyp
uefi uefisecapp spuservice modem modemfirmware bluetooth dsp keymaster qupfw
multiimgoem multiimgqti cpucp pdp_cdb soccp_debug soccp_dcd pdp xbl_ramdump
imagefv pvmfw init_boot idmanager super vendor_boot dtbo vm-bootsys
vbmeta_system vbmeta recovery boot countrycode
""".split()
SYSTEM = ("super", "vbmeta_system", "vbmeta")
REQUIRED = {"boot", "init_boot", "vendor_boot", "dtbo", "recovery"}
ROOT = Path(__file__).resolve().parent


def image(part, mode):
    if part in SYSTEM:
        return f"{part}.img"
    if part == "init_boot" and mode == "ksu":
        return "firmware-update/init_boot-kernelsu.img"
    return f"firmware-update/{part}.img"


def verify(root):
    sums = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if name in sums or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Invalid checksum manifest")
        sums[name] = digest
    info = json.loads((root / "build.json").read_text())
    parts = set(info["firmware"])
    if not REQUIRED <= parts <= set(ORDER).difference(SYSTEM):
        raise ValueError("Unexpected firmware layout")
    if info["houji"]["device"] != "houji" or info["target_slot"] not in ("a", "b"):
        raise ValueError("Unexpected device or slot")
    names = {image(p, "stock") for p in parts.union(SYSTEM)} | {"build.json", "flash.py"}
    if info.get("kernelsu"):
        names.add(image("init_boot", "ksu"))
    for name in sorted(names):
        path = root / name
        if path.is_symlink() or not path.stat().st_size:
            raise ValueError(f"Invalid file: {name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sums.get(name):
                raise ValueError(f"Checksum mismatch: {name}")
    if set(info["layout"]["devices"]) != {"super"}:
        raise ValueError("Expected a single-super fastboot package")
    for device in info["layout"]["devices"]:
        with (root / f"{device}.img").open("rb") as stream:
            magic, major, _, _, _, block, blocks = struct.unpack("<I4HII", stream.read(20))
        if magic != 0xed26ff3a or major != 1 or block * blocks != info["layout"]["devices"][device]:
            raise ValueError(f"Invalid sparse image: {device}")
    return info


def parse_vars(output):
    result = {}
    for line in output.splitlines():
        line = line.strip().removeprefix("(bootloader)").strip()
        match = re.fullmatch(r"([\w.-]+):\s*(\S+)", line)
        if match:
            result[match[1]] = match[2]
    return result


def plan(root, info, device, current, mode):
    if device != info["houji"]["device"]:
        raise ValueError(f"Wrong device: {device}")
    slot = info["target_slot"]
    if current not in ("a", "b"):
        raise ValueError("Cannot determine active slot")
    if mode == "ksu" and not info.get("kernelsu"):
        raise ValueError("No KernelSU image in this package")
    if current != slot and mode in ("keep", "update"):
        raise ValueError("Root cannot follow a slot switch. Select ksu or stock for the target slot.")
    parts = SYSTEM if mode == "update" else ORDER
    actions = []
    for part in parts:
        if part not in info["firmware"] and part not in SYSTEM:
            continue
        if part == "init_boot" and mode == "keep":
            continue
        target = part if part == "super" else f"{part}_{slot}"
        actions.append((target, root / image(part, mode)))
    return actions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial")
    parser.add_argument("--package-dir", type=Path, default=ROOT, help="Extracted ROM directory")
    parser.add_argument("--mode", choices=("update", "ksu", "stock", "keep"))
    parser.add_argument("--check", action="store_true", help="Preflight without writing")
    parser.add_argument("--verify-only", action="store_true", help="Verify local files only")
    parser.add_argument("--no-reboot", action="store_true")
    args = parser.parse_args()
    print("Verifying package...", flush=True)
    root = args.package_dir.resolve()
    info = verify(root)
    print("Base:", info["houji"]["version"], "Port:", info["hongkong"]["version"])
    if args.verify_only:
        return
    fastboot = shutil.which("fastboot")
    if not fastboot:
        raise ValueError("Add Android Platform Tools to PATH")
    devices = subprocess.check_output([fastboot, "devices"], text=True, timeout=15)
    serials = [s.split()[0] for s in devices.splitlines() if s.strip().endswith("fastboot")]
    if args.serial:
        serials = [s for s in serials if s == args.serial]
    if len(serials) != 1:
        raise ValueError("Connect one bootloader fastboot device or specify --serial")

    def run(*command, timeout=30):
        result = subprocess.run([fastboot, "-s", serials[0], *command], text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        if result.returncode or "FAILED" in result.stdout:
            raise RuntimeError(result.stdout)
        return result.stdout

    def getvar(key):
        return parse_vars(run("getvar", key)).get(key)

    device = getvar("product")
    current = getvar("current-slot")
    if device != info["houji"]["device"]:
        raise ValueError(f"Wrong device: {device}")
    print("Device:", serials[0], device, "Slot:", current, "->", info["target_slot"])
    mode = args.mode
    if mode is None:
        if current == info["target_slot"]:
            mode = "update"
            if not args.check:
                mode = input("Mode [update] / ksu / stock / keep: ").strip() or mode
        else:
            mode = "ksu" if args.check else input("Slot switch: select ksu or stock: ").strip()
    if mode not in ("update", "ksu", "stock", "keep"):
        raise ValueError("Unknown flash mode")
    actions = plan(root, info, device, current, mode)
    for target, path in actions:
        print(f"{target} <- {path.name}")
    if args.check:
        return
    if input("Type FLASH to proceed: ").strip() != "FLASH":
        raise ValueError("Cancelled")
    if getvar("product") != device or getvar("current-slot") != current:
        raise ValueError("Device or slot changed during confirmation")
    for target, path in actions:
        print("Flashing", target, flush=True)
        subprocess.run([fastboot, "-s", serials[0], "flash", target, str(path)], check=True, timeout=3600)
    slot = info["target_slot"]
    if mode != "update":
        run("set_active", slot)
    if getvar("current-slot") != slot:
        raise ValueError("Slot activation failed; stay in fastboot")
    if not args.no_reboot:
        run("reboot")
    print("Flash complete")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError, EOFError) as error:
        sys.exit(f"Stopped: {error}")
