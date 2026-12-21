"""Build a sparse houji Virtual A/B super image and verify every active partition."""
import json
from pathlib import Path
import subprocess
import tempfile

from apps import sha

# Physical geometry and group ceiling from houji LP metadata, independent of OTA version.
TARGET = "a"
HARDWARE = ("odm", "vendor", "vendor_dlkm", "system_dlkm", "mi_product")
SYSTEM = ("system", "system_ext", "product", "mi_ext")


def pack(base, dest, layout):
    devices = layout["devices"]
    limit = layout["limit"]
    images = {name: base / f"{name}.img" for name in HARDWARE}
    images.update({name: dest / f"{name}.img" for name in SYSTEM})
    sizes = {name: path.stat().st_size for name, path in images.items()}
    if any(size <= 0 or size % 4096 for size in sizes.values()):
        raise ValueError("Logical partitions must be nonempty and block aligned")
    used = sum(sizes.values())
    if used > limit:
        raise ValueError(f"houji group exceeds capacity by {used - limit} bytes")
    print(f"Logical partitions: {used} bytes, {limit - used} bytes available")
    args = ["lpmake", "--metadata-size", "65536", "--metadata-slots", "3",
            "--block-size", "4096", "--virtual-ab", "--sparse", "--output", dest]
    for device, capacity in devices.items():
        args.extend(["--device", f"{device}:{capacity}:4096:0"])
    for slot in ("a", "b"):
        group = f"qti_dynamic_partitions_{slot}"
        args.extend(["--group", f"{group}:{limit}"])
        for name, path in images.items():
            size = sizes[name] if slot == TARGET else 0
            args.extend(["--partition", f"{name}_{slot}:readonly:{size}:{group}"])
            if size:
                args.extend(["--image", f"{name}_{slot}={path}"])
    subprocess.run(args, check=True)
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        for device, capacity in devices.items():
            output = dest / f"{device}.img"
            (dest / f"super_{device}.img").replace(output)
            expanded = Path(temp) / device
            subprocess.run(["simg2img", output, expanded], check=True)
            if expanded.stat().st_size != capacity:
                raise ValueError(f"Unexpected expanded {device} size")
        raw = Path(temp) / "super"
        other = "b" if TARGET == "a" else "a"
        for slot in ("0", "1"):
            layout = json.loads(subprocess.check_output(["lpdump", "-j", "-s", slot, raw]))
            actual = {p["name"]: int(p.get("size", 0)) for p in layout["partitions"]}
            for name, size in sizes.items():
                if actual.get(f"{name}_{TARGET}") != size or actual.get(f"{name}_{other}") != 0:
                    raise ValueError(f"Incorrect {name} allocation in metadata {slot}")
        for name, path in images.items():
            subprocess.run(["lpunpack", "-i", Path(temp) / "super_ext", "-p", f"{name}_{TARGET}", raw, temp], check=True)
            unpacked = Path(temp) / f"{name}_{TARGET}.img"
            if sha(unpacked) != sha(path):
                raise ValueError(f"Super round trip failed: {name}")
            unpacked.unlink()
            print(f"Verified {name}: {sizes[name]}")
    return sizes
