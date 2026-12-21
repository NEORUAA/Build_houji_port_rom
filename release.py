"""Split the verified ROM, then publish a complete GitHub release."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import zipfile

VOLUME_SIZE = 1536 * 1024**2


def prepare(package, folder):
    with zipfile.ZipFile(package) as archive:
        info = json.loads(archive.read("build.json"))
    folder.mkdir()
    package_hash = hashlib.sha256()
    checksums = []
    with package.open("rb") as source:
        while source.peek(1):
            part = folder / f"{package.name}.{len(checksums) + 1:03d}"
            digest = hashlib.sha256()
            remaining = VOLUME_SIZE
            with part.open("wb") as target:
                while remaining:
                    block = source.read(min(remaining, 4 * 1024**2))
                    if not block:
                        break
                    target.write(block)
                    package_hash.update(block)
                    digest.update(block)
                    remaining -= len(block)
            checksums.append(f"{digest.hexdigest()}  {part.name}\n")
    (folder / "SHA256SUMS.txt").write_text("".join(checksums))
    base = info["houji"]["version"]
    donor = info["hongkong"]["version"]
    notes = f"""Xiaomi 14（houji）实验版，尚待真机验证。包含底包 OTA 固件及保数据线刷脚本，自动识别当前槽位。

- 构建底包 `{base}`
- 移植源 `{donor}`
- 内置 {len(info['apps'])} 个应用更新，功能配置随系统加载。

下载全部 {len(checksums)} 个分卷到同一目录，使用 7-Zip 从 `.zip.001` 打开并解压。
Linux 或 macOS 可先合并为完整 ZIP。

```sh
cat {package.name}.[0-9][0-9][0-9] > {package.name}
```

分卷校验见 `SHA256SUMS.txt`。合并后 ZIP 的 SHA-256 为 `{package_hash.hexdigest()}`。

完整解压后，使用 Python 3.11+ 和 Android Platform Tools。Windows 运行 `flash_keep_data.bat`，macOS 和 Linux 运行 `sh flash_keep_data.sh`。同槽默认 `update` 仅更新 super、super_ext 和配套 vbmeta，保留固件和 KernelSU。需要更新固件时按 README 选择 `ksu`、`stock` 或 `keep`。
"""
    return donor, notes


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True).strip()


def publish(folder, donor, notes):
    tag = f"{donor}-{os.environ['GITHUB_RUN_ID']}.{os.environ['GITHUB_RUN_ATTEMPT']}"
    gh("release", "create", tag, "--draft", "--target", os.environ["GITHUB_SHA"],
       "--title", f"Xiaomi 14 · {donor}", "--notes", notes)
    expected = {}
    for path in sorted(folder.iterdir()):
        with path.open("rb") as source:
            expected[path.name] = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()
        print(f"Uploading {path.name}", flush=True)
        for attempt in range(3):
            try:
                gh("release", "upload", tag, str(path), "--clobber")
                break
            except subprocess.CalledProcessError:
                if attempt == 2:
                    raise
                time.sleep(10)
    assets = json.loads(gh("release", "view", tag, "--json", "assets"))["assets"]
    if {a["name"]: a["digest"] for a in assets if a["state"] == "uploaded"} != expected:
        raise ValueError("Release asset verification failed")
    print(gh("release", "edit", tag, "--draft=false", "--prerelease"))


if __name__ == "__main__":
    package, = Path("out").glob("houji-super-*_hongkong-*.zip")
    folder = Path("release")
    publish(folder, *prepare(package, folder))
