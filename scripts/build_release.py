import os
import platform
import re
import shutil
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from smoke_release import verify


ROOT = Path(__file__).resolve().parents[1]
SYSTEMS = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}
ARCHITECTURES = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def copy_licenses(bundle):
    licenses = bundle / "licenses"
    licenses.mkdir()
    for package in distributions():
        for file in package.files or ():
            if not file.parts[0].endswith(".dist-info") or len(file.parts) < 2:
                continue
            if file.parts[1].lower().startswith(("license", "copying", "notice", "copyright")):
                target = licenses / package.metadata["Name"] / Path(*file.parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(package.locate_file(file), target)

    python_license = licenses / "CPython.txt"
    candidates = (
        Path(sys.base_prefix) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE",
        Path(os.__file__).with_name("LICENSE.txt"),
    )
    for path in candidates:
        if path.is_file():
            shutil.copyfile(path, python_license)
            return
    url = f"https://raw.githubusercontent.com/python/cpython/v{platform.python_version()}/LICENSE"
    with urlopen(url, timeout=20) as response:
        python_license.write_bytes(response.read())


def build(version):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)?", version):
        raise SystemExit("Use a release version such as v0.1.0.")
    system = SYSTEMS[platform.system()]
    architecture = ARCHITECTURES[platform.machine().lower()]
    target = f"{system}-{architecture}"
    if os.getenv("PILOT_RELEASE_TARGET", target) != target:
        raise SystemExit(f"The Python runtime targets {target}, which differs from the release target.")
    label = f"pilot-rag-{version}-{target}"
    output = ROOT / "dist"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="pilot-rag-build-", dir=output) as directory:
        work = Path(directory)
        executable = "pilot-rag.exe" if system == "windows" else "pilot-rag"
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
            "--name", "pilot-rag", "--paths", str(ROOT), "--distpath", str(work / "bundles"),
            "--workpath", str(work / "build"), "--specpath", str(work),
            "--add-data", f"{ROOT / 'pilot/templates'}:pilot/templates",
            "--add-data", f"{ROOT / 'pilot/static'}:pilot/static",
            "--add-data", f"{ROOT / 'pilot/demo-schedule.pdf'}:pilot",
            "--collect-submodules", "uvicorn", "--copy-metadata", "mcp",
            "scripts/release_launcher.py",
        ], cwd=ROOT, check=True)
        bundle = work / "bundles" / "pilot-rag"
        shutil.copyfile(ROOT / "README.md", bundle / "README.md")
        copy_licenses(bundle)
        bundle = bundle.rename(bundle.with_name(label))
        format_ = "zip" if system == "windows" else "gztar"
        archive = shutil.make_archive(str(work / label), format_, bundle.parent, bundle.name)
        extracted = work / "extracted"
        shutil.unpack_archive(archive, extracted)
        verify(extracted / label / executable)
        Path(archive).replace(output / Path(archive).name)
    print(f"Verified {label}", flush=True)


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else os.getenv("PILOT_RELEASE_VERSION", ""))
