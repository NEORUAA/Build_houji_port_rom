"""Select software features for the houji product and mi_ext filesystems."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET
import zipfile

import apps

PRODUCT = {
    "support_limit_QRCode_brightness": "true",
    "support_travel_comfort_solution": "true",
    "gallery_support_print": "true",
    "gallery_screenshots_version": "1",
}
CUST = {
    "support_ble_smart_accessory": "true",
    "support_ble_ota_service": "true",
    "support_pocket_musician": "true",
}


def merge(base, donor, keys, nested=False):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
    root = ET.parse(base, parser).getroot()
    source = ET.parse(donor).getroot()
    target = root
    if nested:
        target = root.find("cust_feature")
        source = source.find("cust_feature")
    changes = []
    for name, value in keys.items():
        selector = f"./*[@name='{name}']"
        incoming = source.findall(selector)
        previous = target.findall(selector)
        tag = "bool" if value == "true" else "integer"
        if len(incoming) != 1 or incoming[0].tag != tag or incoming[0].text != value:
            continue
        if not previous:
            target.append(incoming[0])
        elif len(previous) == 1 and previous[0].tag == tag and previous[0].text in ("false", "0"):
            previous[0].text = value
        else:
            continue
        changes.append(name)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), changes


def wps(root, temp):
    config = root / "config/wps.json"
    data = json.loads(config.read_text())
    plugin = data["plugin"]
    if plugin["id"] != "wps" or not isinstance(plugin["version"], int):
        raise ValueError("Unexpected WPS plugin")
    folder = root / "plugin/wps" / str(plugin["version"])
    container, = folder.glob("*.taiyi")
    with zipfile.ZipFile(container) as archive:
        entry, = json.loads(archive.read("taiyi_hash.json"))
        apk = archive.read(entry["name"])
        if hashlib.sha256(apk).hexdigest() != entry["hash"] or len(apk) != entry["size"]:
            raise ValueError("WPS plugin hash mismatch")
    with zipfile.ZipFile(io.BytesIO(apk)) as package:
        if any(n.startswith("lib/") for n in package.namelist()):
            raise ValueError("WPS plugin has native code")
    temp.write_bytes(apk)
    return plugin, container, apps.signer(temp)


def has_icon_model(root):
    for path in (root / "config").glob("icon_isr*.json"):
        config = json.loads(path.read_text())
        plugin = config.get("plugin", {})
        if config.get("disabled") or plugin.get("id") != "icon_isr":
            continue
        folder = root / "plugin/icon_isr" / str(plugin["version"])
        models = config.get("models", [])
        if models and any(folder.glob("*.taiyi")) and all(
            any((root / "model" / m["id"] / str(m["version"])).glob("*.model")) for m in models
        ):
            return True
    return False


def integrated(base, donor):
    changes = {"product": {}, "mi_ext": {}}
    enabled = []
    ai = Path("mix/product/ai/taiyi")
    configs = [
        ("prod", "etc/device_features/houji.xml", PRODUCT),
        ("mix", "product/etc/cust_features/device_features.xml", CUST),
    ]
    if has_icon_model(base / ai):
        configs.append(("mix", "product/etc/cust_features/cust_features.xml", {"support_ai_hd_icon": "true"}))
    for part, path, keys in configs:
        original = base / part / path
        incoming = donor / part / path.replace("houji.xml", "hongkong.xml")
        if not original.exists() or not incoming.exists():
            continue
        xml, selected = merge(original, incoming, keys, part == "mix")
        if selected:
            enabled.extend(selected)
            partition = "product" if part == "prod" else "mi_ext"
            changes[partition][path] = xml
    if all((root / ai / "config/wps.json").exists() for root in (base, donor)):
        with tempfile.TemporaryDirectory() as temp:
            old, _, cert = wps(base / ai, Path(temp) / "old.apk")
            new, incoming, other = wps(donor / ai, Path(temp) / "new.apk")
        if new["version"] > old["version"] and cert == other and old["entry"] == new["entry"]:
            enabled.append(f"wps-v{new['version']}")
            for path in (donor / ai / "config/wps.json", incoming):
                changes["mi_ext"][str(path.relative_to(donor / "mix"))] = path.read_bytes()
    return changes, enabled
