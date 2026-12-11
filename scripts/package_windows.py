"""Assemble the portable archive from a tested Windows PyInstaller build."""

import argparse
import hashlib
import os
import platform
import shutil
import sys
import tempfile
import tkinter
from importlib import metadata
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.utils import canonicalize_name

REPO = Path(__file__).resolve().parents[1]
LOCK = REPO / "requirements-windows-x64.lock"
MAX_ARCHIVE_PATH_UNITS = 80
MAX_ARCHIVE_DIRECTORY_UNITS = 72
BUILD_ONLY = {
    "altgraph", "pefile", "pyinstaller", "pyinstaller-hooks-contrib", "pywin32-ctypes"
}
SOURCE_ARCHIVES = (
    (
        "OCCT-7.9.3-source.tar.gz",
        "5ecf094ec6b12d5413dfb851d8c3590c354058aee556e32e408bdfbf8c357d57",
        "https://codeload.github.com/Open-Cascade-SAS/OCCT/tar.gz/refs/tags/V7_9_3",
    ),
    (
        "OCP-build-source-df2c31c.tar.gz",
        "b2a5330ae62d82269d9c9a5d25a21cf185bd2ae2c7716e461dde297e03c56aa2",
        "https://codeload.github.com/CadQuery/ocp-build-system/tar.gz/"
        "df2c31c25b8fce57c497895aa514e9c3550c9f02",
    ),
    (
        "CasADi-3.8.2-source.tar.gz",
        "095ddfc0b8e8a3d52b2ad2511bf9286c65eb3cb41d7ca9b904b8bfc0dc15d7f1",
        "https://codeload.github.com/casadi/casadi/tar.gz/refs/tags/3.8.2",
    ),
    (
        "FreeImage-3.18.0-source.zip",
        "f41379682f9ada94ea7b34fe86bf9ee00935a3147be41b6569c9605a53e438fd",
        "https://distfiles.macports.org/freeimage/FreeImage3180.zip",
    ),
    (
        "FreeImage-conda-recipe-56e6ef9.tar.gz",
        "426af4fa5ce739b0a2e6d9f69e5796d9540e29ee9229b07846ab09aac3996f94",
        "https://codeload.github.com/conda-forge/freeimage-feedstock/tar.gz/"
        "56e6ef910f7fc93cbbb1832fdde0aaeeafa1a4c3",
    ),
    (   # LGPL-2.1 / CDDL-1.0: raw-*.dll in the OCP wheel
        "LibRaw-0.21.5-source.tar.gz",
        "4b7f183a68f6e46e579e80ba32ab121687e75bd30a2e5566f34c36a6bcba1679",
        "https://codeload.github.com/LibRaw/LibRaw/tar.gz/refs/tags/0.21.5",
    ),
    (   # LGPL-2.1+ as compiled: the nlopt package CadQuery imports
        "NLopt-2.11.0-source.tar.gz",
        "53e552d83e9294d67db37f0f4a23f15933a9ef698485301a18b98b40004cf0de",
        "https://codeload.github.com/stevengj/nlopt/tar.gz/refs/tags/v2.11.0",
    ),
    (
        "nlopt-python-2.11.0-source.tar.gz",
        "39ef2d9e1fff7d8d8301ed1030c9a15023717828e0a03f7082d1266c0a65e49f",
        "https://codeload.github.com/DanielBok/nlopt-python/tar.gz/refs/tags/2.11.0",
    ),
)


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def windows_path_units(path):
    return len(path.encode("utf-16-le")) // 2


def validate_environment(lock):
    pinned = dict(
        (canonicalize_name(name), version)
        for name, version in (
            line.split("==") for line in lock.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        )
    )
    installed = {
        canonicalize_name(dist.metadata["Name"]): dist
        for dist in metadata.distributions()
        if canonicalize_name(dist.metadata["Name"]) != "pip"
    }
    actual = {name: dist.version for name, dist in installed.items()}
    if pinned != actual:
        differences = sorted(pinned.items() ^ actual.items())
        raise SystemExit(f"Build venv differs from the lock. Recreate .build-venv. Differences: {differences}")
    return installed


def copy_wheel_licenses(installed, licenses):
    markers = ("license", "licence", "copying", "copyright", "notice", "authors", "credits")
    wheel_copies = {}
    index = ["Wheel license and notice files", "",
             "Each entry maps the packaged copy to its path in the original wheel.", ""]
    for name, dist in sorted(installed.items()):
        if name in BUILD_ONLY and name != "pyinstaller":
            continue
        for member in sorted(dist.files or [], key=lambda item: item.as_posix()):
            if any(marker in part.lower() for part in member.parts for marker in markers):
                if not any(part == ".." for part in member.parts):
                    source = Path(dist.locate_file(member))
                    if source.is_file():
                        target = licenses / name / f"{len(index) - 3:03d}-{member.name}"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(source, target)
                        index.append(f"{target.relative_to(licenses).as_posix()}  {member.as_posix()}")
                        wheel_copies[member.as_posix()] = target
    (licenses / "WHEEL_LICENSE_INDEX.txt").write_text("\n".join(index) + "\n", encoding="utf-8")
    return wheel_copies


def is_duplicate_license(relative, path, wheel_copies):
    prefix, _, wheel_path = relative.partition("/")
    parts = wheel_path.split("/")
    if (prefix != "_internal" or len(parts) < 3 or not parts[0].endswith(".dist-info")
            or parts[1] != "licenses" or wheel_path not in wheel_copies):
        return False
    # Leave the metadata and the runtime layout in place. Omit only copies
    # of license payloads which we have relocated and verified byte for byte.
    return sha256(path) == sha256(wheel_copies[wheel_path])


def copy_corresponding_sources(licenses):
    cache = REPO / ".build" / "license-sources"
    cache.mkdir(parents=True, exist_ok=True)
    sources = licenses / "sources"
    sources.mkdir()
    for name, expected, url in SOURCE_ARCHIVES:
        source = cache / name
        if not source.is_file() or sha256(source) != expected:
            print(f"Retrieving source for license compliance: {name}")
            temp = source.with_suffix(".download")
            try:
                with urlopen(url, timeout=60) as response, temp.open("wb") as stream:
                    shutil.copyfileobj(response, stream)
                if sha256(temp) != expected:
                    raise RuntimeError(f"Upstream archive checksum changed: {url}")
                os.replace(temp, source)
            finally:
                temp.unlink(missing_ok=True)
        shutil.copyfile(source, sources / name)


def package(app, output):
    installed = validate_environment(LOCK)
    internals = app / "_internal"
    if not all(
        path.is_file()
        for path in (
            app / "Demeshify.exe", internals / "python312.dll",
            internals / "vcruntime140.dll", internals / "vcruntime140_1.dll", internals / "msvcp140.dll",
            internals / "_tcl_data" / "init.tcl", internals / "_tk_data" / "tk.tcl",
            internals / "tcl86t.dll", internals / "tk86t.dll",
        )
    ) or not all(
        any(internals.glob(pattern))
        for pattern in (
            "OCP/*.pyd", "cadquery_ocp.libs/TKernel-*.dll", "vtk.libs/vtkCommonCore-*.dll",
            "numpy.libs/*.dll", "scipy.libs/*.dll",
            "vtkmodules/vtkFiltersCore*.pyd", "vtkmodules/vtkImagingHybrid*.pyd",
            "vtkmodules/vtkImagingStencil*.pyd", "flatface/_native*.pyd",
        )
    ):
        raise SystemExit("Frozen app is missing a required runtime file. See the PyInstaller build log.")

    docs = REPO / "docs"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".demeshify-package-") as staging:
        app_docs = Path(staging)
        shutil.copyfile(docs / "RELEASE_README.txt", app_docs / "README_RELEASE.txt")
        shutil.copyfile(docs / "THIRD_PARTY_NOTICES.txt", app_docs / "THIRD_PARTY_NOTICES.txt")
        shutil.copyfile(REPO / "LICENSE", app_docs / "LICENSE.txt")      # Demeshify's own license (MIT)
        example = app_docs / "examples"
        example.mkdir()
        for filename in ("example_plate_with_hole.stl", "example_twisted_boss.stl", "example_filleted_pocket.stl",
                         "example_mitred_block.stl", "example_s_bend_plate.stl", "example_set_screw_boss.stl",
                         "example_channel_with_free_form_end.stl"):
            shutil.copyfile(REPO / "examples" / filename, example / filename)

        licenses = app_docs / "licenses"
        shutil.copytree(docs / "third_party_licenses", licenses)
        shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "CPython-LICENSE.txt")
        wheel_copies = copy_wheel_licenses(installed, licenses)
        copy_corresponding_sources(licenses)
        interpreter = tkinter.Tcl()
        runtime = [
            f"CPython {platform.python_version()} (Windows x64)",
            f"Tcl {interpreter.call('info', 'patchlevel')} / Tk {tkinter.TkVersion:g}",
            "Open CASCADE Technology 7.9.3",
            "Microsoft Visual C++ runtime DLLs (app-local)",
        ]
        freeze = [
            f"{dist.metadata['Name']}=={dist.version}"
            for name, dist in sorted(installed.items()) if name not in BUILD_ONLY
        ]
        tools = [
            f"{dist.metadata['Name']}=={dist.version}"
            for name, dist in sorted(installed.items()) if name in BUILD_ONLY
        ]
        (app_docs / "DEPENDENCIES.txt").write_text(
            "\n".join(runtime + ["", "Pinned application dependency graph (build inputs)"]
                      + freeze + ["", "Build tools"] + tools + [""]),
            encoding="utf-8",
        )
        files = {
            path.relative_to(root).as_posix(): path
            for root in (app, app_docs) for path in root.rglob("*") if path.is_file()
        }
        files = {relative: path for relative, path in files.items()
                 if not is_duplicate_license(relative, path, wheel_copies)}
        manifest = app_docs / "SHA256SUMS.txt"
        longest = max(files, key=windows_path_units)
        length = windows_path_units(longest)
        if length > MAX_ARCHIVE_PATH_UNITS:
            raise SystemExit(f"ZIP path exceeds the {MAX_ARCHIVE_PATH_UNITS}-character budget: {longest}")
        longest_directory = max((name.rpartition("/")[0] for name in files), key=windows_path_units)
        if windows_path_units(longest_directory) > MAX_ARCHIVE_DIRECTORY_UNITS:
            raise SystemExit(f"ZIP directory exceeds the {MAX_ARCHIVE_DIRECTORY_UNITS}-character budget: "
                             f"{longest_directory}")
        temp_zip = app_docs / output.name
        manifest.write_text(
            "".join(f"{sha256(path)}  {relative}\n" for relative, path in sorted(files.items())),
            encoding="utf-8",
        )
        files[manifest.name] = manifest
        with ZipFile(temp_zip, mode="w", compression=ZIP_DEFLATED, compresslevel=5) as archive:
            for relative, path in sorted(files.items()):
                archive.write(path, relative)
        os.replace(temp_zip, output)
    print(f"Portable ZIP built: {output.resolve()}")
    print(f"Longest ZIP member path: {length} UTF-16 code units")
    print(f"Archive SHA-256: {sha256(output)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-lock", type=Path)
    parser.add_argument("app", nargs="?", type=Path)
    parser.add_argument("zip", nargs="?", type=Path)
    args = parser.parse_args()
    if args.check_lock:
        validate_environment(args.check_lock)
    elif args.app and args.zip:
        package(args.app, args.zip)
    else:
        parser.error("provide --check-lock or the frozen app folder and ZIP destination")


if __name__ == "__main__":
    main()

