"""Cross-build the Windows x64 runtime using the locked dependency graph and NSIS."""

import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = Path(os.getenv("TRANSCRIBER_BUILD_DIR", ROOT / "dist"))
CACHE = Path(os.getenv("TRANSCRIBER_SDK_CACHE", OUT / "downloads"))
NAME = "Transcriber-2.0.2"


def download(name, url, sha):
    CACHE.mkdir(exist_ok=True, parents=True)
    file = CACHE / name
    if not file.exists():
        with (
            urllib.request.urlopen(url, timeout=120) as source,
            file.open("xb") as target,
        ):
            shutil.copyfileobj(source, target)
    with file.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ValueError(f"Check the pinned version and SHA-256 of {file}")
    return ZipFile(file)


def build(tmp):
    OUT.mkdir(exist_ok=True)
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
    run(*install, "pystray==0.19.5", "pillow==13.0.0", "six==1.17.0")
    run("uv", "build", "--wheel", "--out-dir", tmp)
    with ZipFile(next(tmp.glob("transcriber-*.whl"))) as wheel:
        wheel.extractall(packages)
    # Windows entry points from a cross-build are not relocatable. Use python -m.
    for folder in ["bin", "Scripts"]:
        if (packages / folder).is_dir():
            shutil.rmtree(packages / folder)
    shutil.copy(HERE / "desktop.py", runtime)
    shutil.copy(ROOT / "LICENSE", app)
    for script in ("launcher", "setup"):
        shutil.copy(HERE / (script + ".nsi"), tmp)
        subprocess.run(["makensis", "-V2", script + ".nsi"], cwd=tmp, check=True)
        if script == "launcher":
            shutil.move(tmp / "Transcriber.exe", app)
    setup = NAME + "-Setup-x64.exe"
    shutil.copy(tmp / setup, OUT / setup)
    with ZipFile(
        OUT / (NAME + "-Portable-x64.zip"), "w", ZIP_DEFLATED, compresslevel=5
    ) as archive:
        for file in sorted(app.rglob("*")):
            if file.is_file():
                archive.write(file, Path("Transcriber") / file.relative_to(app))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        build(Path(work))
