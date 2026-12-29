"""Build for ARM64 with the command-line Android SDK. No model weights in the APK."""

import concurrent.futures
import datetime
import argparse
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from build_info import RELEASE, REVISION, ROOT, TITLE, VERSION, checksum, zip_entry

OUT = Path(os.getenv("TRANSCRIBER_BUILD_DIR", ROOT / "dist"))
SDK = Path(os.environ["ANDROID_HOME"])
TOOLS = Path(os.getenv("ANDROID_BUILD_TOOLS", SDK / "build-tools/35.0.0"))
ANDROID = Path(os.getenv("ANDROID_JAR", SDK / "platforms/android-35/android.jar"))
ORT = "https://raw.githubusercontent.com/microsoft/onnxruntime/v1.22.0/"


def get(path, url, checksum):
    with urllib.request.urlopen(url, timeout=90) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"Checksum mismatch: {path.name}")
    path.write_bytes(data)


def run(*args):
    subprocess.run(args, check=True)


TINY = json.loads((ROOT / "transcriber/weights.json").read_text("utf-8"))["tinyasr"]
TINY_FILES = [
    "LICENSE",
    "include/tinyasr.h",
    *(
        "src/" + module + ".rs"
        for module in [
            "compat",
            "context",
            "fbank",
            "ffi",
            "file",
            "kernels",
            "lib",
            "lid/ffi",
            "lid/gemm",
            "lid/mod",
            "model",
            "no_std_runtime",
            "onnx",
            "par",
            "pool",
            "session",
            "text",
            "tinypar",
            "vad",
            "zapformer",
        ]
    ),
]


def tiny_catalog(tmp):
    # Generate Java constants from the same signed-off metadata as the desktop.
    output = tmp / "TinyCatalog.java"
    rows = []
    for key, (language, name, label) in TINY["languages"].items():
        size, digest = TINY["files"][name]
        rows.append(
            f'        new Model("tinyasr-{key}", "{language}", "{label}", '
            f'new Part("{name}", {size}, "{digest}"), VAD),'
        )
    size, digest = TINY["files"]["silero_vad.onnx.gz"]
    output.write_text(
        "package io.github.nelionix.transcriber;\n"
        "import io.github.nelionix.transcriber.Models.Model;\n"
        "import io.github.nelionix.transcriber.Models.Part;\n"
        "final class TinyCatalog {\n"
        f'    static final String URL = "{TINY["source"]}/resolve/{TINY["revision"]}/models/";\n'
        f'    static final Part VAD = new Part("silero_vad.onnx.gz", {size}, "{digest}");\n'
        "    static final Model[] LANGUAGES = {\n" + "\n".join(rows) + "\n    };\n}\n",
        encoding="utf-8",
    )
    return output


def build_tiny(tmp):
    # Fetch only the dependency-free library sources, never the upstream model tree.
    root = tmp / "tinyasr"
    clang = (
        Path(os.environ["ANDROID_NDK_HOME"])
        / "toolchains/llvm/prebuilt/linux-x86_64/bin/clang"
    )

    def fetch(name):
        url = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{TINY['runtime']}/{name}"
        with urllib.request.urlopen(url, timeout=90) as response:
            return response.read()

    checksum = hashlib.sha256()
    with concurrent.futures.ThreadPoolExecutor(4) as workers:
        for name, data in zip(TINY_FILES, workers.map(fetch, TINY_FILES), strict=True):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            checksum.update(f"{name} {len(data)}\n".encode() + data)
    if (
        checksum.hexdigest()
        != "5e95aab46b80d286a467c2f96d3217e5299b2b2ae5cc30639fe7203028409291"
    ):
        raise ValueError("Check pinned TinyASR sources")
    run(
        "rustc",
        "--crate-name",
        "tinyasr",
        "--edition",
        "2024",
        "--cfg",
        'feature="std"',
        "--cfg",
        'feature="c-api"',
        "--crate-type",
        "staticlib",
        "--target",
        "aarch64-linux-android",
        "-C",
        "opt-level=3",
        "-C",
        "panic=abort",
        "-C",
        "relocation-model=pic",
        root / "src/lib.rs",
        "-o",
        root / "libtinyasr.a",
    )
    run(
        clang,
        "--target=aarch64-linux-android26",
        "-O2",
        "-shared",
        "-fPIC",
        "-Wl,-z,max-page-size=16384,--no-undefined,--exclude-libs,ALL,-s",
        "-I",
        root / "include",
        HERE / "tinyasr.c",
        root / "libtinyasr.a",
        "-lz",
        "-ldl",
        "-lm",
        "-llog",
        "-o",
        tmp / "jni/arm64-v8a/libtinyasr.so",
    )


def certificate_check(key):
    """Reject a wrong or expired release identity before downloading build inputs."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes

    alias = os.getenv("ANDROID_KEY_ALIAS")
    command = [
        "keytool",
        "-list",
        "-rfc",
        "-keystore",
        key,
        "-storepass:env",
        "KS_PASS",
    ]
    if alias:
        command.extend(["-alias", alias])
    output = subprocess.check_output(command, stdin=subprocess.DEVNULL)
    start = output.find(b"-----BEGIN CERTIFICATE-----")
    end = b"-----END CERTIFICATE-----"
    if start < 0 or end not in output:
        raise ValueError("No Android signing certificate")
    if not alias and output.count(end) != 1:
        raise ValueError("Select the signing key with ANDROID_KEY_ALIAS")
    cert = x509.load_pem_x509_certificate(output[start : output.index(end) + len(end)])
    now = datetime.datetime.now(datetime.timezone.utc)
    if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
        raise ValueError("Android signing certificate is not valid at this date")
    if "CN=Android Debug" in cert.subject.rfc4514_string():
        raise ValueError("Android debug key cannot sign a release")
    expected = os.environ["ANDROID_CERT_SHA256"].replace(":", "").strip().lower()
    if cert.fingerprint(hashes.SHA256()).hex() != expected:
        raise ValueError("Unexpected Android signing certificate")


def check_config():
    manifest = ElementTree.parse(HERE / "AndroidManifest.xml").getroot()
    ns = "{http://schemas.android.com/apk/res/android}"
    major, minor, patch = map(int, VERSION.split("."))
    if manifest.get(ns + "versionName") != VERSION or manifest.get(
        ns + "versionCode"
    ) != str(major * 10000 + minor * 100 + patch):
        raise ValueError("AndroidManifest.xml does not match pyproject.toml")
    key = os.getenv("ANDROID_KEYSTORE")
    if RELEASE and (not key or not os.getenv("ANDROID_CERT_SHA256")):
        raise ValueError(
            "Release requires ANDROID_KEYSTORE, KS_PASS and ANDROID_CERT_SHA256"
        )
    if key and (not Path(key).is_file() or not os.getenv("KS_PASS")):
        raise ValueError("Check ANDROID_KEYSTORE and KS_PASS")
    if RELEASE:
        certificate_check(key)


def build(tmp):
    check_config()
    OUT.mkdir(exist_ok=True, parents=True)
    (tmp / "BuildInfo.java").write_text(
        "package io.github.nelionix.transcriber;\n"
        f'final class BuildInfo {{ static final String TITLE = "{TITLE}"; }}\n',
        "utf-8",
    )
    get(
        tmp / "ort.aar",
        "https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/1.22.0/onnxruntime-android-1.22.0.aar",
        "04a4617a9c797cf49225595e45b5546081cb34c86ac817581141577d3b7dbfe2",
    )
    get(
        tmp / "ORT-LICENSE",
        ORT + "LICENSE",
        "2f07c72751aed99790b8a4869cf2311df85a860b22ded05fa22803587a48922c",
    )
    get(
        tmp / "ORT-NOTICES",
        ORT + "ThirdPartyNotices.txt",
        "e9e90971a8e75a9a8ac0c6412e29c1202d079998389915aa485f46c816c3b4cc",
    )
    with ZipFile(tmp / "ort.aar") as aar:
        for name in aar.namelist():
            if name == "classes.jar" or name.startswith("jni/arm64-v8a/"):
                aar.extract(name, tmp)
    build_tiny(tmp)
    dist = importlib.metadata.distribution("onnx-asr")
    graph = Path(dist.locate_file("onnx_asr/preprocessors/data/gigaam_v4.onnx"))
    if (
        hashlib.sha256(graph.read_bytes()).hexdigest()
        != "0196a5ba14af53db9ed37b8647d2c8f10ecdedaf643c758e30fbd9f1fa84b56f"
    ):
        raise ValueError("Check onnx-asr version in uv.lock")
    resources = tmp / "resources.zip"
    run(TOOLS / "aapt2", "compile", "--dir", HERE / "res", "-o", resources)
    raw = tmp / "app.apk"
    run(
        TOOLS / "aapt2",
        "link",
        "-I",
        ANDROID,
        "--manifest",
        HERE / "AndroidManifest.xml",
        "-o",
        raw,
        resources,
    )
    compiler = [
        "javac",
        "-source",
        "8",
        "-target",
        "8",
        "-bootclasspath",
        os.pathsep.join(map(str, [ANDROID, TOOLS / "core-lambda-stubs.jar"])),
    ]
    if os.getenv("ECJ_JAR"):
        compiler = [
            "java",
            "-jar",
            os.environ["ECJ_JAR"],
            "-8",
            "-bootclasspath",
            os.pathsep.join(map(str, [ANDROID, TOOLS / "core-lambda-stubs.jar"])),
        ]
    run(
        *compiler,
        "-proc:none",
        "-encoding",
        "UTF-8",
        "-cp",
        tmp / "classes.jar",
        "-d",
        tmp / "classes",
        *sorted(HERE.glob("*.java")),
        tiny_catalog(tmp),
        tmp / "BuildInfo.java",
    )
    run(
        TOOLS / "d8",
        "--min-api",
        "26",
        "--lib",
        ANDROID,
        "--output",
        tmp,
        tmp / "classes.jar",
        *sorted((tmp / "classes").rglob("*.class")),
    )
    with ZipFile(raw, "a", ZIP_DEFLATED) as apk:

        def add(source, name):
            apk.writestr(zip_entry(name), Path(source).read_bytes())

        add(tmp / "classes.dex", "classes.dex")
        add(tmp / "tinyasr/LICENSE", "assets/TinyASR-LICENSE")
        add(graph, "assets/gigaam_v4.onnx")
        add(ROOT / "LICENSE", "assets/LICENSE")
        apk.writestr(zip_entry("assets/revision.txt"), REVISION + "\n")
        for name in ("ORT-LICENSE", "ORT-NOTICES"):
            add(tmp / name, "assets/" + name)
        license_file = next(
            f for f in dist.files if f.name == "LICENSE" and "dist-info" in str(f)
        )
        add(dist.locate_file(license_file), "assets/onnx-asr-LICENSE")
        for lib in sorted((tmp / "jni/arm64-v8a").glob("*.so")):
            add(lib, "lib/arm64-v8a/" + lib.name)
    aligned = tmp / "aligned.apk"
    run(TOOLS / "zipalign", "-f", "-P", "16", "4", raw, aligned)
    if os.getenv("ANDROID_KEYSTORE"):
        key = Path(os.environ["ANDROID_KEYSTORE"])
        apkfile = OUT / f"Transcriber-{VERSION}-arm64.apk"
    else:
        key = OUT / "debug.keystore"
        os.environ["KS_PASS"] = "android"
        if not key.exists():
            run(
                "keytool",
                "-genkeypair",
                "-keystore",
                key,
                "-storepass:env",
                "KS_PASS",
                "-keypass:env",
                "KS_PASS",
                "-alias",
                "androiddebugkey",
                "-keyalg",
                "RSA",
                "-keysize",
                "3072",
                "-validity",
                "3650",
                "-dname",
                "CN=Android Debug,O=Android,C=US",
            )
        apkfile = OUT / f"Transcriber-{VERSION}-arm64-debug.apk"
    run(
        TOOLS / "apksigner",
        "sign",
        "--ks",
        key,
        "--ks-pass",
        "env:KS_PASS",
        *(
            ["--ks-key-alias", os.environ["ANDROID_KEY_ALIAS"]]
            if os.getenv("ANDROID_KEYSTORE") and os.getenv("ANDROID_KEY_ALIAS")
            else []
        ),
        *(
            ["--key-pass", "env:ANDROID_KEY_PASS"]
            if os.getenv("ANDROID_KEYSTORE") and os.getenv("ANDROID_KEY_PASS")
            else []
        ),
        "--out",
        tmp / "signed.apk",
        aligned,
    )
    signed = tmp / "signed.apk"
    result = subprocess.check_output(
        [TOOLS / "apksigner", "verify", "--verbose", "--print-certs", signed], text=True
    )
    print(result)
    if RELEASE:
        expected = os.environ["ANDROID_CERT_SHA256"].replace(":", "").strip().lower()
        digests = [
            line.split(": ", 1)[1].strip().lower()
            for line in result.splitlines()
            if " certificate SHA-256 digest: " in line
        ]
        if digests != [expected] or "CN=Android Debug" in result:
            raise ValueError("Unexpected signing certificate or Android debug key")
    run(TOOLS / "aapt", "dump", "badging", signed)
    with tempfile.TemporaryDirectory(dir=OUT) as staging:
        staged = Path(staging) / apkfile.name
        staged.write_bytes(signed.read_bytes())
        staged.replace(apkfile)
    checksum(apkfile)
    print(apkfile)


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
        check_config()
        print("Release signing configuration checked")
        sys.exit(0)
    with tempfile.TemporaryDirectory() as work:
        build(Path(work))
