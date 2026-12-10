"""Build a clean, hash-checked Debian bundle from committed, allowlisted files."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.parser import BytesParser
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import zipfile

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename


SOURCE_PATHS = ("watch_me", "web", "config/metric_catalog.yaml", "migrations", "alembic.ini", "requirements.lock",
                "00_infos/runbooks/debian13-install.md")
TARGET = {"os_name": "posix", "sys_platform": "linux", "platform_release": "", "platform_version": "",
          "platform_system": "Linux", "platform_machine": "x86_64", "python_version": "3.13",
          "python_full_version": "3.13.5", "implementation_name": "cpython", "implementation_version": "3.13.5",
          "platform_python_implementation": "CPython", "extra": ""}
PLATFORMS = [f"manylinux_2_{minor}_x86_64" for minor in range(5, 42)] + [
    "manylinux1_x86_64", "manylinux2010_x86_64", "manylinux2014_x86_64"]
TARGET_TAGS = set(cpython_tags((3, 13), abis=["cp313"], platforms=PLATFORMS)) | set(
    compatible_tags((3, 13), interpreter="cp313", platforms=PLATFORMS))


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def locked_requirements(path: Path, *, read_text=None) -> dict[str, Requirement]:
    read_text = read_text or (lambda path: path.read_text())
    result = {}
    for line in read_text(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-r "):
            result.update(locked_requirements((path.parent / line[3:]).resolve(), read_text=read_text))
            continue
        requirement = Requirement(line)
        if requirement.extras:
            raise ValueError(f"Extras are not supported by this target lock: {line}")
        if requirement.marker and not requirement.marker.evaluate(TARGET):
            continue
        pins = list(requirement.specifier)
        if requirement.url or len(pins) != 1 or pins[0].operator != "==" or "*" in pins[0].version:
            raise ValueError(f"Not an exact version pin: {line}")
        result[canonicalize_name(requirement.name)] = requirement
    return result


def verified_wheels(directory: Path, requirements: dict[str, Requirement]) -> tuple[dict[str, bytes], bytes]:
    files, metadata, versions = {}, {}, {}
    for path in sorted(directory.glob("*.whl")):
        if path.is_symlink():
            raise ValueError(f"Wheel symlink forbidden: {path.name}")
        name, version, _, tags = parse_wheel_filename(path.name)
        if not tags.intersection(TARGET_TAGS) or name in versions or name not in requirements:
            raise ValueError(f"Unexpected or incompatible wheel: {path.name}")
        if version not in requirements[name].specifier:
            raise ValueError(f"Wheel does not match lock: {path.name}")
        data = path.read_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = [item for item in archive.namelist() if item.endswith(".dist-info/METADATA")]
            if len(entries) != 1:
                raise ValueError(f"Invalid wheel metadata: {path.name}")
            info = BytesParser().parsebytes(archive.read(entries[0]))
        if canonicalize_name(info["Name"]) != name or info["Version"] != str(version):
            raise ValueError(f"Mismatched wheel metadata: {path.name}")
        if TARGET["python_full_version"] not in SpecifierSet(info.get("Requires-Python", "")):
            raise ValueError(f"Incompatible Requires-Python: {path.name}")
        versions[name], metadata[name] = version, info
        files[f"wheelhouse/{path.name}"] = data
    if set(versions) != set(requirements):
        raise ValueError(f"Missing wheels: {sorted(set(requirements) - set(versions))}")
    # pip's cross-download evaluates some markers on the Mac; check Linux closure explicitly.
    for info in metadata.values():
        for line in info.get_all("Requires-Dist", []):
            dependency = Requirement(line)
            if dependency.marker and not dependency.marker.evaluate(TARGET):
                continue
            if dependency.extras:
                raise ValueError(f"Dependency extras are not supported: {line}")
            name = canonicalize_name(dependency.name)
            if name not in versions or versions[name] not in dependency.specifier:
                raise ValueError(f"Missing/incompatible Debian dependency: {line}")
    lines = []
    for name in sorted(versions):
        wheel = next(key for key in files if canonicalize_name(Path(key).name.split("-")[0]) == name)
        lines.append(f"{name}=={versions[name]} --hash=sha256:{sha256(files[wheel])}\n")
    return files, "".join(lines).encode()


def build_bundle(root: Path, wheelhouse: Path, output: Path, version: str) -> Path:
    root = root.resolve()
    if not re.fullmatch(r"[0-9][A-Za-z0-9.-]*", version):
        raise ValueError("Invalid release version")
    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Commit tracked changes before building a release")
    commit = git("rev-parse", "HEAD")
    names = git("ls-files", "--", *SOURCE_PATHS).splitlines()
    files = {}
    for name in names:
        path = root / name
        if (path.is_symlink() or "__pycache__" in path.parts or path.name == ".env"
                or path.suffix.lower() in {".pyc", ".key", ".db", ".sqlite", ".sqlite3", ".pem", ".p12", ".pfx", ".der"}):
            raise ValueError(f"Unsafe release file: {name}")
        # Read the commit, never an untracked or concurrently edited file.
        files[name] = subprocess.check_output(["git", "-C", str(root), "show", f"{commit}:{name}"])
    def committed_text(path: Path) -> str:
        try:
            return files[path.relative_to(root).as_posix()].decode()
        except (KeyError, ValueError) as exc:
            raise ValueError(f"Lock include is outside the committed release: {path}") from exc
    requirements = locked_requirements(root / "watch_me/deployment/requirements-debian13.lock", read_text=committed_text)
    wheels, hashed = verified_wheels(wheelhouse, requirements)
    files.update(wheels)
    files["wheelhouse/requirements-hashed.txt"] = hashed
    files["INSTALL.md"] = files["00_infos/runbooks/debian13-install.md"]
    files["RELEASE.json"] = json.dumps({
        "version": version, "commit": commit, "target": "Debian 13 amd64 / CPython 3.13",
        "built_at": datetime.now(timezone.utc).isoformat(), "prerelease": True,
        "contains_live_data": False, "wheel_count": len(wheels),
    }, indent=2).encode() + b"\n"
    files["SHA256SUMS"] = "".join(f"{sha256(data)}  {name}\n" for name, data in sorted(files.items())).encode()
    output.mkdir(parents=True, exist_ok=True)
    archive_path = output / f"watchme-{version}-debian13-amd64.tar.gz"
    if archive_path.exists():
        raise ValueError(f"Refusing to overwrite {archive_path}")
    prefix = archive_path.name.removesuffix(".tar.gz")
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(f"{prefix}/{name}")
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            archive.addfile(info, io.BytesIO(data))
    checksum_path = archive_path.with_name(archive_path.name + ".sha256")
    checksum_path.write_text(f"{sha256(archive_path.read_bytes())}  {archive_path.name}\n")
    return archive_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("dist"))
    args = parser.parse_args()
    try:
        print(build_bundle(Path(__file__).resolve().parent.parent, args.wheelhouse, args.output, args.version))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"watch.me release: {exc}\n")


if __name__ == "__main__":
    main()
