"""Select signed HyperOS app upgrades from extracted product partitions."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import zipfile

# Only portable apps reviewed for houji. Camera, MiAON, launcher, AOD,
# payments, authentication, device drivers and the updater stay on the base.
PORTABLE = set("""
com.xiaomi.aiservice com.xiaomi.aicr com.xiaomi.aiasst.vision com.xiaomi.misettings
com.miui.contentextension com.miui.contentcatcher com.miui.personalassistant
com.miui.screenshot com.miui.screenrecorder com.miui.touchassistant com.miui.phrase
com.miui.securitycenter com.miui.securityadd com.miui.securitymanager com.miui.cleanmaster
com.miui.backup com.miui.cloudbackup com.miui.cloudservice com.miui.micloudsync
com.miui.newmidrive com.miui.huanji com.miui.weather2 com.miui.notes com.miui.calculator
com.android.calendar com.android.deskclock com.android.fileexplorer com.android.soundrecorder
com.android.email com.miui.compass com.miui.qr com.miui.mediaviewer com.miui.gallery
com.hyper.gallery.plugin com.xiaomi.bestphotos com.miui.mediaeditor com.miui.thirdappassistant
com.xiaomi.continuity.sdkapp com.miui.mishare.connectivity com.milink.service
com.xiaomi.mi_connect_service com.xiaomi.mirror com.miui.carlink com.miui.notification
com.miui.voiceassist com.xiaomi.mibrain.speech com.miui.voicetrigger com.miui.themestore
com.android.thememanager com.android.quicksearchbox cn.wps.moffice_eng.xiaomi.lite
com.miui.greenguard com.miui.yellowpage com.miui.video com.xiaomi.macro
com.miui.bugreport com.miui.guardprovider com.miui.packageinstaller miui.systemui.plugin
""".split())


def tool(name):
    binary = shutil.which(name)
    if binary:
        return binary
    sdk = Path(os.environ.get("ANDROID_HOME", Path.home() / "Library/Android/sdk"))
    candidates = [p for p in sdk.glob(f"build-tools/*/{name}") if re.fullmatch(r"[0-9.]+", p.parent.name)]
    if not candidates:
        raise FileNotFoundError(f"Missing Android build tool {name}")
    return max(candidates, key=lambda p: tuple(map(int, p.parent.name.split("."))))


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def signer(path):
    output = subprocess.check_output([tool("apksigner"), "verify", "--print-certs", path],
                                     text=True, stderr=subprocess.PIPE)
    certs = set(re.findall(r"certificate SHA-256 digest: ([0-9a-f]{64})", output))
    if not certs:
        raise ValueError(f"No signing certificate for {path}")
    return certs


def manifest(path):
    text = subprocess.check_output([tool("aapt2"), "dump", "badging", path],
                                    text=True, errors="replace", stderr=subprocess.PIPE)
    package = re.search(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']*)'", text)
    if not package:
        raise ValueError(f"Missing package name in {path}")
    libraries = set(re.findall(r"uses-(?:native-)?library: (?:name=)?'([^']+)'", text))
    return package[1], int(package[2]), package[3], libraries


def select(base, donor):
    def inspect(path):
        relative = path.relative_to(donor)
        original = base / relative
        if not original.is_file() or len(list(path.parent.glob("*.apk"))) != 1:
            return
        name, code, version, libs = manifest(path)
        if name not in PORTABLE:
            return
        prior, old, old_version, existing_libs = manifest(original)
        if name != prior or code <= old or libs - existing_libs:
            return
        if re.search(r"flip|fold", old_version + version, re.I):
            return
        if (original.parent / "lib").exists() or (path.parent / "lib").exists():
            return
        with zipfile.ZipFile(path) as apk:
            native = [n for n in apk.namelist() if n.startswith("lib/")]
            if native and not any(n.startswith("lib/arm64-v8a/") for n in native):
                return
        if signer(original) != signer(path):
            return
        return {"package": name, "code": code, "version": version, "base": old,
                "path": str(relative), "sha256": sha(path)}

    with ThreadPoolExecutor(max_workers=4) as workers:
        results = workers.map(inspect, sorted(donor.glob("*app/*/*.apk")))
        return [item for item in results if item]
