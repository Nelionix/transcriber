"""Cross-build the Windows x64 runtime using the locked dependency graph and NSIS."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from build_info import RELEASE, REVISION, ROOT, VERSION, checksum, zip_entry

OUT = Path(os.getenv("TRANSCRIBER_BUILD_DIR", ROOT / "dist"))
CACHE = Path(os.getenv("TRANSCRIBER_SDK_CACHE", OUT / "downloads"))
NAME = f"Transcriber-{VERSION}"


def download(name, url, sha):
    CACHE.mkdir(exist_ok=True, parents=True)
    file = CACHE / name

    def verified(path):
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == sha

    if not verified(file):
        with tempfile.TemporaryDirectory(dir=CACHE) as stage:
            partial = Path(stage) / name
            with (
                urllib.request.urlopen(url, timeout=120) as source,
                partial.open("xb") as target,
            ):
                shutil.copyfileobj(source, target)
            if not verified(partial):
                raise ValueError(f"Check the pinned version and SHA-256 of {file}")
            partial.replace(file)
    return ZipFile(file)


def signing_identity():
    thumbprint = os.getenv("WINDOWS_CERT_SHA1", "").replace(" ", "")
    if RELEASE or thumbprint:
        if not re.fullmatch(r"[a-fA-F0-9]{40}", thumbprint) or not shutil.which(
            "signtool"
        ):
            raise ValueError(
                "Signing requires WINDOWS_CERT_SHA1 and Windows SDK signtool"
            )
        # SignTool chooses from CurrentUser/My. Fail early for expired identities or missing keys.
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$cert = Get-ChildItem Cert:\\CurrentUser\\My -CodeSigningCert -ErrorAction Stop | "
                f"Where-Object Thumbprint -eq '{thumbprint}'; "
                "if (!$cert.HasPrivateKey -or $cert.NotAfter -le (Get-Date) -or "
                "$cert.NotBefore -gt (Get-Date)) { exit 1 }",
            ],
            check=True,
        )
    return thumbprint


def sign(file, identity):
    if identity:
        subprocess.run(
            [
                "signtool",
                "sign",
                "/sha1",
                identity,
                "/fd",
                "SHA256",
                "/tr",
                "http://timestamp.digicert.com",
                "/td",
                "SHA256",
                file,
            ],
            check=True,
        )
        subprocess.run(["signtool", "verify", "/pa", file], check=True)


def inventory(archive):
    def normalize(name):
        return re.sub(r"[-_.]+", "-", name).lower()

    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    locked = {(normalize(p["name"]), p["version"]) for p in lock["package"]}
    packages = {}
    for entry in archive.namelist():
        if entry.endswith(".dist-info/METADATA"):
            metadata = BytesParser().parsebytes(archive.read(entry), headersonly=True)
            name, version = normalize(metadata["Name"]), metadata["Version"]
            if (name, version) not in locked or name in packages:
                raise ValueError(
                    f"Unexpected package in Portable ZIP: {name} {version}"
                )
            packages[name] = version
    if (
        not {"transcriber", "pystray", "pillow", "six", "onnxruntime"}
        <= packages.keys()
    ):
        raise ValueError("Incomplete Windows runtime")
    return {
        "version": VERSION,
        "revision": REVISION,
        "python": "3.12.10",
        "ffmpeg": "9.1-essentials",
        "packages": packages,
    }


def build(tmp):
    identity = signing_identity()
    OUT.mkdir(exist_ok=True, parents=True)
    app = tmp / "app"
    runtime = app / "runtime"
    packages = runtime / "packages"
    runtime.mkdir(parents=True)
    with download(
        "python.zip",
        "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip",
        "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3",
    ) as python:
        python.extractall(runtime)
    (runtime / "python312._pth").write_text(
        "python312.zip\n.\npackages\nimport site\n", encoding="ascii"
    )
    with download(
        "ffmpeg.zip",
        "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip",
        "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
    ) as tools:
        for name in ("bin/ffmpeg.exe", "bin/ffprobe.exe", "LICENSE", "README.txt"):
            file = runtime / (
                Path(name).name if name.startswith("bin/") else "ffmpeg-" + name
            )
            with (
                tools.open("ffmpeg-9.1-essentials_build/" + name) as src,
                file.open("wb") as target,
            ):
                shutil.copyfileobj(src, target)

    def run(*cmd):
        subprocess.run(cmd, cwd=ROOT, check=True)

    run(
        "uv",
        "export",
        "--locked",
        "--no-dev",
        "--group",
        "windows",
        "--no-emit-project",
        "--no-header",
        "--quiet",
        "-o",
        tmp / "requirements.txt",
    )
    install = [
        "uv",
        "pip",
        "install",
        "--target",
        packages,
        "--only-binary=:all:",
        "--python-platform",
        "x86_64-pc-windows-msvc",
        "--python-version",
        "3.12",
    ]
    run(*install, "--require-hashes", "-r", tmp / "requirements.txt")
    run("uv", "build", "--no-sources", "--wheel", "--out-dir", tmp)
    with ZipFile(next(tmp.glob("transcriber-*.whl"))) as wheel:
        wheel.extractall(packages)
    # Windows entry points from a cross-build are not relocatable. Use python -m.
    for folder in ["bin", "Scripts"]:
        if (packages / folder).is_dir():
            shutil.rmtree(packages / folder)
    shutil.copy(HERE / "desktop.py", runtime)
    shutil.copy(ROOT / "LICENSE", app)
    (runtime / "revision.txt").write_text(REVISION + "\n", encoding="ascii")
    manifest = {}
    for path in sorted(runtime.rglob("*")):
        if path.is_file():
            with path.open("rb") as stream:
                manifest[path.relative_to(runtime).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    (runtime / "integrity.json").write_text(
        json.dumps(manifest, sort_keys=True), "utf-8"
    )
    switch = "/" if os.name == "nt" else "-"
    flags = [switch + "V2", switch + "DVERSION=" + VERSION]
    if identity:
        flags.append(switch + "DCERT=" + identity)
    for script in ("launcher", "setup"):
        shutil.copy(HERE / (script + ".nsi"), tmp)
        subprocess.run(["makensis", *flags, script + ".nsi"], cwd=tmp, check=True)
        if script == "launcher":
            sign(tmp / "Transcriber.exe", identity)
            shutil.move(tmp / "Transcriber.exe", app)
    setup = tmp / (NAME + "-Setup-x64.exe")
    sign(setup, identity)
    portable = tmp / (NAME + "-Portable-x64.zip")
    with ZipFile(portable, "w", ZIP_DEFLATED) as archive:
        for file in sorted(app.rglob("*")):
            if file.is_file():
                entry = zip_entry(Path("Transcriber") / file.relative_to(app))
                with file.open("rb") as source, archive.open(entry, "w") as target:
                    shutil.copyfileobj(source, target)
    with ZipFile(portable) as archive:
        manifest = inventory(archive)
    components = tmp / (NAME + "-Components-x64.json")
    components.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", "utf-8"
    )
    for artifact in (setup, portable, components):
        shutil.copyfile(artifact, OUT / artifact.name)
        checksum(OUT / artifact.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-signing",
        action="store_true",
        help="Validate release signing configuration and exit",
    )
    if parser.parse_args().check_signing:
        if not RELEASE:
            parser.error("Set TRANSCRIBER_RELEASE=1 for the release signing check")
        signing_identity()
        print("Release signing configuration checked")
        sys.exit(0)
    with tempfile.TemporaryDirectory() as work:
        build(Path(work))
