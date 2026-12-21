import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

import apps
import erofs
import super_image
import features
import firmware
from flash import SYSTEM
import ota
import policy

WORK = Path("work")
AVB = WORK / "avbtool.py"
SCRIPTS = ("flash.py", "flash_keep_data.bat", "flash_keep_data.sh")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args):
    subprocess.run(args, check=True)


def avb(*args):
    run(sys.executable, AVB, *args)


def prepare():
    WORK.mkdir(exist_ok=True)
    if not AVB.exists():
        url = ("https://android.googlesource.com/platform/external/avb/+/"
               "761178607206f4cb2af79ed9eec52d8cbd814adb/avbtool.py?format=TEXT")
        AVB.write_bytes(base64.b64decode(subprocess.check_output(["curl", "-fsSL", url])))
    if digest(AVB) != "e5a664a38db623da00f080219bc0ee60a640a9dc4a872803616fae4938ac749b":
        raise ValueError("Unexpected avbtool.py")
    sys.path.insert(0, str(WORK.resolve()))


def parse(path):
    import avbtool

    handler = avbtool.ImageHandler(str(path), read_only=True)
    _, header, descriptors, _ = avbtool.Avb()._parse_image(handler)
    if not avbtool.verify_vbmeta_signature(header, path.read_bytes()):
        raise ValueError(f"Bad signature: {path}")
    return descriptors


def properties(folder, image="vbmeta_system.img"):
    import avbtool

    return {d.key: d.value.decode() for d in parse(folder / image)
            if isinstance(d, avbtool.AvbPropertyDescriptor)}


def version(props):
    fingerprint = props["com.android.build.product.fingerprint"]
    value = fingerprint.split(":")[1].split("/")[-1]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
        raise ValueError("Invalid product version")
    return value


def seal(image, source, props):
    part = image.stem
    run("fsck.erofs", "--extract", image)
    prefix = f"com.android.build.{part}."
    arguments = []
    for name, value in props.items():
        if name.startswith(prefix):
            arguments.extend(["--prop", f"{name}:{value}"])
    if prefix + "security_patch" not in props:
        raise ValueError(f"Missing patch level: {part}")
    avb("add_hashtree_footer", "--image", image, "--partition_name", part,
        "--hash_algorithm", "sha256",
        "--do_not_generate_fec", "--salt", digest(source), *arguments)
    avb("verify_image", "--image", image)


def sign(dest, base, indexes):
    original = base / "vbmeta.img"
    descriptors = parse(original)
    chain, = [d for d in descriptors if getattr(d, "partition_name", "") == "vbmeta_system"]
    # AVB RSA public keys contain an 8-byte header and two modulus-sized fields.
    bits = int.from_bytes(chain.public_key[:4], "big")
    if bits not in (2048, 4096, 8192) or len(chain.public_key) != 8 + bits // 4:
        raise ValueError("Unsupported AVB chain key format")
    key = WORK / f"port-{bits}.pem"
    if not key.exists():
        run("openssl", "genrsa", "-out", key, str(bits))
    public = dest / "port.avbpubkey"
    avb("extract_public_key", "--key", key, "--output", public)
    common = ["--algorithm", f"SHA256_RSA{bits}", "--key", key, "--padding_size", "4096"]
    child = dest / "vbmeta_system.img"
    product = dest / "product.img"
    avb("make_vbmeta_image", *common, "--output", child, "--rollback_index", str(indexes["vbmeta_system"]),
        "--include_descriptors_from_image", product,
        "--include_descriptors_from_image", dest / "system.img",
        "--include_descriptors_from_image", dest / "system_ext.img")
    avb("verify_image", "--image", child, "--key", key)

    # Preserve all hardware descriptors except the rebuilt mi_ext hash tree.
    import avbtool

    handler = avbtool.ImageHandler(str(dest / "mi_ext.img"), read_only=True)
    entries = avbtool.Avb()._parse_image(handler)[2]
    updated, = [d for d in entries if getattr(d, "partition_name", "") == "mi_ext"]
    before = chain.encode()
    chain.public_key = public.read_bytes()
    if len(chain.encode()) != len(before):
        raise ValueError("AVB descriptor size changed")
    template = dest / "template.img"
    data = original.read_bytes().replace(before, chain.encode(), 1)
    old, = [d for d in descriptors if getattr(d, "partition_name", "") == "mi_ext"]
    if len(old.encode()) != len(updated.encode()) or data.count(old.encode()) != 1:
        raise ValueError("Unexpected mi_ext descriptor layout")
    template.write_bytes(data.replace(old.encode(), updated.encode(), 1))
    descriptors[descriptors.index(old)] = updated
    top = dest / "vbmeta.img"
    avb("make_vbmeta_image", *common, "--output", top, "--rollback_index",
        str(indexes["vbmeta"]), "--include_descriptors_from_image", template)
    template.unlink()
    if sorted(d.encode() for d in descriptors) != sorted(d.encode() for d in parse(top)):
        raise ValueError("Unexpected changes to houji AVB descriptors")


def rebuild(base, donor, dest, info, props):
    for root in (base, donor):
        for part, folder in (("product", "prod"), ("mi_ext", "mix")):
            run("fsck.erofs", "--no-preserve", f"--extract={root / folder}", root / f"{part}.img")
    changes, info["features"] = features.integrated(base, donor)
    changes["mi_ext"]["etc/build.prop"] = policy.version_file(
        donor / "mi_ext.img", base / "mi_ext.img", version(props))
    info["apps"] = apps.select(base / "prod", donor / "prod")
    removals = []
    for item in info["apps"]:
        path = item["path"]
        changes["product"][path] = donor / "prod" / path
        removals.append(str(Path(path).parent / "oat"))
    print(f"Integrating {len(info['apps'])} signed upgrades")
    for part, folder in (("mi_ext", "mix"), ("product", "prod")):
        image = dest / f"{part}.img"
        erofs.repack(base / image.name, base / folder, image, changes[part],
                     removals if part == "product" else [])
        for path, data in changes[part].items():
            expected = data if isinstance(data, bytes) else data.read_bytes()
            if policy.read_file(image, path) != expected:
                raise ValueError(f"Incorrect content: {path}")
        for root in (base, donor):
            shutil.rmtree(root / folder)
        source_props = properties(base, "vbmeta.img") if part == "mi_ext" else properties(base)
        seal(image, base / image.name, source_props)
    for part in ("system", "system_ext"):
        if props[f"com.android.build.{part}.security_patch"] != info["hongkong"]["patch"]:
            raise ValueError(f"Inconsistent donor patch level: {part}")
        image = dest / f"{part}.img"
        source = donor / image.name
        shutil.copyfile(source, image)
        avb("erase_footer", "--image", image)
        if part == "system_ext":
            policy.overlay(base / image.name, image)
            policy.restore_root_label(source, image)
        seal(image, source, props)


def package_images(base, donor, dest, info):
    base_props = properties(base)
    props = properties(donor)
    info["houji"]["version"] = version(base_props)
    info["hongkong"]["version"] = version(props)
    indexes = {part: ota.rollback(base, part) for part in ("boot", "vbmeta", "vbmeta_system")}
    donor_index = ota.rollback(donor, "vbmeta_system")
    if donor_index < indexes["vbmeta_system"]:
        raise ValueError("Donor vbmeta_system rollback index is lower than the base")
    indexes["vbmeta_system"] = donor_index
    info["rollback"] = indexes
    rebuild(base, donor, dest, info, props)
    sign(dest, base, indexes)
    info["partitions"] = super_image.pack(base, dest, info["layout"])
    return publish(dest, info, base), info


def publish(dest, info, base):
    info["target_slot"] = super_image.TARGET
    files = firmware.collect(base, dest, info)
    files.update({f"{part}.img": dest / f"{part}.img" for part in SYSTEM})
    files.update({script: Path(__file__).with_name(script) for script in SCRIPTS})
    files["build.json"] = dest / "build.json"
    files["build.json"].write_text(json.dumps(info, indent=2))
    output = Path("out")
    output.mkdir(exist_ok=True)
    name = f"houji-super-fastboot-{info['houji']['version']}_hongkong-{info['hongkong']['version']}.zip"
    package = dest / name
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_STORED) as archive:
        checksums = []
        for name_in_zip, path in files.items():
            archive.write(path, name_in_zip)
            checksums.append(f"{digest(path)}  {name_in_zip}\n")
        archive.writestr("SHA256SUMS", "".join(checksums))
    with zipfile.ZipFile(package) as archive:
        if archive.testzip() is not None:
            raise ValueError("ZIP verification failed")
    package.replace(output / name)
    print(output / name)
    return output / name


def main(base_zip, donor_zip, *, disposable=False):
    info = {"houji": ota.metadata(base_zip, "houji"),
            "hongkong": ota.metadata(donor_zip, "hongkong")}
    if info["houji"]["sdk"] != info["hongkong"]["sdk"]:
        raise ValueError("Android SDK levels differ")
    if info["hongkong"]["patch"] < info["houji"]["patch"]:
        raise ValueError("Donor security patch is older than the base")
    prepare()
    with tempfile.TemporaryDirectory(dir=WORK) as temp:
        dest = Path(temp)
        base = dest / "houji"
        donor = dest / "hongkong"
        parts = firmware.inventory(base_zip, super_image.HARDWARE + super_image.SYSTEM)
        info["houji"]["sha256"] = ota.extract(base_zip, base, parts)
        info["hongkong"]["sha256"] = ota.extract(donor_zip, donor, ("system", "system_ext", "vbmeta_system", "mi_ext", "product"))
        info["layout"] = ota.geometry(base_zip, super_image.HARDWARE + super_image.SYSTEM)
        if disposable:
            base_zip.unlink()
            donor_zip.unlink()
        return package_images(base, donor, dest, info)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("houji", type=Path, help="Base OTA ZIP or directory containing both OTAs")
    parser.add_argument("hongkong", type=Path, nargs="?", help="Donor OTA ZIP")
    args = parser.parse_args()
    if args.hongkong is None:
        directory = args.houji
        paths = []
        for device in ("houji", "hongkong"):
            matches = list(directory.glob(device + "-ota_full-*.zip"))
            if len(matches) != 1:
                parser.error("Specify both ZIP files explicitly when multiple versions are present")
            paths.append(matches[0])
        main(*paths)
    else:
        main(args.houji, args.hongkong)
