"""Extract only the expected flat files from a verified Kiwi Android build artifact."""

import argparse
import hashlib
from pathlib import Path
import re
import shutil
from zipfile import ZipFile

FILES = {
    "kiwinext-x64-dev.apk",
    "apk-details.txt",
    "chromium-commit.txt",
    "kiwi-workflow-commit.txt",
    "build-args.gn",
    "android-gn-patch-sha256.txt",
    "phone-menu-patch-sha256.txt",
    "depot-tools-commit.txt",
    "SHA256SUMS.txt",
}
APK_NAME = "kiwinext-x64-dev.apk"
CHROMIUM = "aa8057651dc34373e52d0a0cefd7904a11b3e130"
ANDROID_GN_PATCH = "f24303fa91425e2abf5d6431521898eb57a9cac459bbbd74d640cc511b8fb5e7"
PHONE_MENU_PATCH = "bf40538098849fa1fa653ee958a65869f1d60546c3887677e5c68a75b13726cb"
DEPOT_TOOLS = "ac31fc680158b9ad57e4020e53943a6abd85fcd7"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def unpack(archive: Path, output: Path, archive_sha: str, build_sha: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{64}", archive_sha) or digest(archive) != archive_sha:
        raise ValueError("Artifact archive SHA-256 mismatch")
    if not re.fullmatch(r"[a-f0-9]{40}", build_sha):
        raise ValueError("Invalid build commit SHA")

    with ZipFile(archive) as z:
        members = z.infolist()
        if len(members) != len(FILES) or {item.filename for item in members} != FILES:
            raise ValueError("Unexpected or duplicate artifact files")
        for item in members:
            max_bytes = 2 * 1024 * 1024 * 1024 if item.filename == APK_NAME else 512 * 1024
            if not 0 < item.file_size <= max_bytes:
                raise ValueError(f"Unexpected file size: {item.filename} ({item.file_size} bytes)")
        print(f"Exact archive contains {z.getinfo(APK_NAME).file_size} APK bytes")
        expected = {"chromium-commit.txt": CHROMIUM, "depot-tools-commit.txt": DEPOT_TOOLS,
                    "kiwi-workflow-commit.txt": build_sha,
                    "android-gn-patch-sha256.txt": ANDROID_GN_PATCH,
                    "phone-menu-patch-sha256.txt": PHONE_MENU_PATCH}
        for name, sha in expected.items():
            if z.read(name) != f"{sha}\n".encode("ascii"):
                raise ValueError(f"Provenance mismatch: {name}")
        checksum = re.fullmatch(rb"([a-f0-9]{64})  kiwinext-x64-dev\.apk\n", z.read("SHA256SUMS.txt"))
        if not checksum:
            raise ValueError("Unexpected APK checksum file")
        output.mkdir(mode=0o700)
        for item in members:
            with z.open(item) as src, (output / item.filename).open("xb") as dst:
                shutil.copyfileobj(src, dst)
    actual = digest(output / APK_NAME)
    if actual != checksum[1].decode("ascii"):
        raise ValueError("APK SHA-256 mismatch")
    return actual


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("archive", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("archive_sha")
    cli.add_argument("build_sha")
    args = cli.parse_args()
    print(f"APK SHA-256: {unpack(args.archive, args.output, args.archive_sha, args.build_sha)}")
