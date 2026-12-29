"""Install a verified build on an explicitly selected Android test device."""

import argparse
import hashlib
import subprocess
import time
import tomllib
from pathlib import Path

PACKAGE = "io.github.nelionix.transcriber"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True)
    parser.add_argument("apk", type=Path)
    args = parser.parse_args()
    version = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text("utf-8")
    )["project"]["version"]
    expected = args.apk.with_suffix(".apk.sha256").read_text("ascii").split()[0]
    with args.apk.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            parser.error("APK checksum mismatch")

    def adb(*command):
        return subprocess.check_output(
            ["adb", "-s", args.serial, *command], text=True, timeout=180
        ).strip()

    if "arm64-v8a" not in adb("shell", "getprop", "ro.product.cpu.abilist").split(","):
        parser.error("Requires ARM64")
    if "Success" not in adb("install", "-r", str(args.apk.resolve())):
        parser.error("Android rejected the update")
    package = adb("shell", "dumpsys", "package", PACKAGE)
    if f"versionName={version}" not in (line.strip() for line in package.splitlines()):
        parser.error("Unexpected version")
    result = adb("shell", "am", "start", "-W", "-n", PACKAGE + "/.MainActivity")
    time.sleep(3)
    if "Status: ok" not in result or not adb("shell", "pidof", PACKAGE):
        parser.error("Application failed to start")
    print(f"Transcriber {version} started on the selected device")


if __name__ == "__main__":
    main()
