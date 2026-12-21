import io
import re
import struct
import subprocess
import tarfile

POLICY = {
    "system_ext_sepolicy.cil": "system_file",
    "system_ext_sepolicy_and_mapping.sha256": "system_file",
    "system_ext_hwservice_contexts": "hwservice_contexts_file",
    "system_ext_keystore2_key_contexts": "keystore2_key_contexts_file",
    "system_ext_mac_permissions.xml": "mac_perms_file",
    "system_ext_tee_service_contexts": "tee_service_contexts_file",
    "system_ext_file_contexts": "file_contexts_file",
    "system_ext_property_contexts": "property_contexts_file",
    "system_ext_seapp_contexts": "seapp_contexts_file",
    "system_ext_service_contexts": "service_contexts_file",
    "userdebug_plat_sepolicy.cil": "sepolicy_file",
}


def read_file(image, path):
    return subprocess.check_output(["dump.erofs", "--cat", "--path=/" + path, image])


def mapping_files(image):
    listing = subprocess.check_output(
        ["dump.erofs", "--ls", "--path=/etc/selinux/mapping", image], text=True)
    names = re.findall(r"^ *[0-9]+ +1 +([0-9.]+(?:compat[.])?cil)$", listing, re.M)
    if not names:
        raise ValueError("Missing SELinux mappings")
    return sorted(names)


def overlay(base, target):
    mappings = mapping_files(base)
    if mappings != mapping_files(target):
        raise ValueError("SELinux mapping sets differ; review vendor compatibility")
    labels = POLICY | {"mapping/" + name: "system_file" for name in mappings}
    files = {}
    for name, label in labels.items():
        path = "etc/selinux/" + name
        content = read_file(base, path)
        if content != read_file(target, path):
            files[path] = (label, content)
    if files:
        write_files(target, (".", "etc", "etc/selinux", "etc/selinux/mapping"), files)


def version_file(donor, target, version):
    path = "etc/build.prop"
    keys = {"ro.mi.os.version." + field for field in
            ("publish", "beta", "code", "name", "incremental")}
    keys.add("ro.build.version.incremental")
    values = {}
    for line in read_file(donor, path).decode().splitlines():
        key, _, value = line.partition("=")
        if key in keys:
            values[key] = value
    if values.keys() != keys or values["ro.mi.os.version.incremental"] != version:
        raise ValueError("Missing or inconsistent donor HyperOS properties")
    lines = read_file(target, path).decode().splitlines()
    lines = [line for line in lines if line.partition("=")[0] not in keys]
    lines.extend(f"{key}={value}" for key, value in values.items())
    return ("\n".join(lines) + "\n").encode()


def write_files(target, directories, files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for directory in directories:
            info = tarfile.TarInfo(directory)
            info.type = tarfile.DIRTYPE
            info.mode = 0o755
            info.mtime = 1230768000
            if directory != ".":
                info.pax_headers["SCHILY.xattr.security.selinux"] = "u:object_r:system_file:s0\0"
            archive.addfile(info)
        for path, (label, content) in files.items():
            info = tarfile.TarInfo(path)
            info.size = len(content)
            info.mtime = 1230768000
            info.pax_headers["SCHILY.xattr.security.selinux"] = f"u:object_r:{label}:s0\0"
            archive.addfile(info, io.BytesIO(content))
    subprocess.run(["mkfs.erofs", "--incremental=data", "--tar=f", "-zlz4hc",
                    "-T1230768000", "-b4096", target], input=data.getvalue(), check=True)
    for path, (_, content) in files.items():
        if read_file(target, path) != content:
            raise ValueError(f"Failed to restore {path}")


def root_xattrs(image):
    image.seek(1024)
    sb = image.read(128)
    if sb[:4].hex() != "e2e1f5e0" or sb[12] != 12:
        raise ValueError("Expected a 4 KiB EROFS image")
    nid = struct.unpack_from("<H", sb, 14)[0]
    metadata, shared = struct.unpack_from("<II", sb, 40)
    inode = metadata * 4096 + nid * 32
    image.seek(inode)
    layout, count = struct.unpack("<HH", image.read(4))
    if not count:
        raise ValueError("Missing root xattr space")
    offset = inode + (64 if layout & 1 else 32)
    image.seek(offset)
    return offset, shared, image.read(12 + 4 * (count - 1))


def restore_root_label(source, target):
    # Incremental tar import can clear the root's shared xattr reference.
    with source.open("rb") as original, target.open("r+b") as result:
        offset, shared, label = root_xattrs(original)
        new_offset, new_shared, current = root_xattrs(result)
        if (new_offset, new_shared, len(current)) != (offset, shared, len(label)):
            raise ValueError("EROFS root xattr layout changed")
        if current == label:
            return
        if any(current[4:]) or not label[4]:
            raise ValueError("Unexpected EROFS root xattrs")
        result.seek(offset)
        result.write(label)
        if offset < 4096:
            update_checksum(result)


def update_checksum(image):
    image.seek(1024)
    block = bytearray(image.read(3072))
    block[4:8] = bytes(4)
    crc = 0xffffffff
    for value in block:
        crc ^= value
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    image.seek(1028)
    image.write(crc.to_bytes(4, "little"))
