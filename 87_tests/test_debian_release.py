from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import zipfile

import pytest
from packaging.requirements import Requirement

from watch_me import release


ROOT = Path(__file__).resolve().parents[1]


def wheel(directory, name="example", version="1.0", tag="py3-none-any", requires=(), requires_python=""):
    path = directory / f"{name}-{version}-{tag}.whl"
    content = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    content += "".join(f"Requires-Dist: {item}\n" for item in requires)
    if requires_python:
        content += f"Requires-Python: {requires_python}\n"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA", content)
    return path


def test_target_dependency_closure_does_not_use_mac_markers(tmp_path):
    wheel(tmp_path, requires=['greenlet>=3; platform_machine == "x86_64" and sys_platform == "linux"'])
    with pytest.raises(ValueError, match="Debian dependency"):
        release.verified_wheels(tmp_path, {"example": Requirement("example==1.0")})
    wheel(tmp_path, "greenlet", "3.3.2", "cp313-cp313-manylinux_2_17_x86_64")
    files, hashed = release.verified_wheels(tmp_path, {
        "example": Requirement("example==1.0"), "greenlet": Requirement("greenlet==3.3.2")})
    assert len(files) == 2
    assert b"greenlet==3.3.2 --hash=sha256:" in hashed
    for name, data in files.items():
        assert hashlib.sha256(data).hexdigest().encode() in hashed


@pytest.mark.parametrize("tag", ["cp313-cp313-macosx_14_0_arm64", "cp313-cp313-manylinux_2_17_aarch64",
                                     "cp314-cp314-manylinux_2_17_x86_64", "cp313-cp313t-manylinux_2_17_x86_64",
                                     "cp313-cp313-manylinux_2_99_x86_64"])
def test_reject_wrong_platform_or_python(tmp_path, tag):
    wheel(tmp_path, tag=tag)
    with pytest.raises(ValueError, match="incompatible wheel"):
        release.verified_wheels(tmp_path, {"example": Requirement("example==1.0")})


@pytest.mark.parametrize("tag", ["py3-none-any", "cp313-cp313-manylinux_2_28_x86_64",
                                     "cp311-abi3-manylinux_2_17_x86_64"])
def test_accept_debian_python_313_compatible_wheels(tmp_path, tag):
    wheel(tmp_path, tag=tag)
    assert len(release.verified_wheels(tmp_path, {"example": Requirement("example==1.0")})[0]) == 1


def test_missing_wrong_version_extra_and_symlink_wheels_fail(tmp_path):
    requirements = {"example": Requirement("example==1.0")}
    with pytest.raises(ValueError, match="Missing wheels"):
        release.verified_wheels(tmp_path, requirements)
    path = wheel(tmp_path, version="2.0")
    with pytest.raises(ValueError, match="match lock"):
        release.verified_wheels(tmp_path, requirements)
    path.unlink()
    path = wheel(tmp_path, name="surprise")
    with pytest.raises(ValueError, match="Unexpected"):
        release.verified_wheels(tmp_path, requirements)
    path.unlink()
    real = tmp_path / "real.bin"
    real.write_bytes(b"not a wheel")
    (tmp_path / "example-1.0-py3-none-any.whl").symlink_to(real)
    with pytest.raises(ValueError, match="symlink"):
        release.verified_wheels(tmp_path, requirements)


def test_recursive_pins_use_linux_python_environment(tmp_path):
    (tmp_path / "base.lock").write_text('example==1.0; python_version >= "3.13"\n')
    (tmp_path / "linux.lock").write_text('-r base.lock\ngreenlet==3.3.2; sys_platform == "linux"\n')
    pins = release.locked_requirements(tmp_path / "linux.lock")
    assert set(pins) == {"example", "greenlet"}
    (tmp_path / "unpinned.lock").write_text("example>=1.0\n")
    with pytest.raises(ValueError, match="exact version pin"):
        release.locked_requirements(tmp_path / "unpinned.lock")


def test_target_markers_never_inherit_host_implementation(tmp_path):
    wheel(tmp_path, requires=['missing>=1; implementation_version >= "3.13"'])
    with pytest.raises(ValueError, match="Debian dependency"):
        release.verified_wheels(tmp_path, {"example": Requirement("example==1.0")})


def test_requires_python_and_unsupported_extras_fail_closed(tmp_path):
    path = wheel(tmp_path, requires_python=">=3.14")
    with pytest.raises(ValueError, match="Requires-Python"):
        release.verified_wheels(tmp_path, {"example": Requirement("example==1.0")})
    path.unlink()
    wheel(tmp_path, requires=["needed[extra]>=1"])
    with pytest.raises(ValueError, match="extras are not supported"):
        release.verified_wheels(tmp_path, {"example": Requirement("example==1.0")})
    (tmp_path / "extras.lock").write_text("example[extra]==1.0\n")
    with pytest.raises(ValueError, match="Extras are not supported"):
        release.locked_requirements(tmp_path / "extras.lock")


def test_archive_manifest_commit_identity_and_no_live_data(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "watch_me/deployment").mkdir(parents=True)
    # A concurrent working-tree edit must not change the pins read from the commit.
    (source / "watch_me/deployment/requirements-debian13.lock").write_text("example==99.0\n")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    wheel(wheels)
    committed = {
        "watch_me/__init__.py": b"", "web/index.html": b"watch.me",
        "00_infos/runbooks/debian13-install.md": b"Installation instructions",
        "watch_me/deployment/install-debian13.sh": b"#!/bin/bash\n",
        "watch_me/deployment/requirements-debian13.lock": b"example==1.0\n",
    }
    (source / "data").mkdir()
    (source / "data/private.key").write_text("NEVER SHIP THIS")

    def git(args, *, text=False):
        command = args[3:]
        if command[0] == "status":
            value = ""
        elif command[0] == "rev-parse":
            value = "a" * 40
        elif command[0] == "ls-files":
            assert tuple(command[2:]) == release.SOURCE_PATHS
            value = "\n".join(committed)
        else:
            assert command[0] == "show"
            return committed[command[1].split(":", 1)[1]]
        return value if text else value.encode()

    monkeypatch.setattr(release.subprocess, "check_output", git)
    bundle = release.build_bundle(source, wheels, tmp_path / "dist", "0.1.0-rc.1")
    with tarfile.open(bundle) as archive:
        files = {item.name.split("/", 1)[1]: archive.extractfile(item).read() for item in archive}
        script = next(item for item in archive.getmembers() if item.name.endswith("install-debian13.sh"))
        assert script.mode == 0o755
    assert not any(name.startswith("data/") for name in files)
    assert b"NEVER SHIP THIS" not in b"".join(files.values())
    assert json.loads(files["RELEASE.json"])["commit"] == "a" * 40
    assert files["INSTALL.md"] == committed["00_infos/runbooks/debian13-install.md"]
    for line in files["SHA256SUMS"].decode().splitlines():
        digest, name = line.split("  ", 1)
        assert digest == hashlib.sha256(files[name]).hexdigest()
    digest, filename = bundle.with_name(bundle.name + ".sha256").read_text().split()
    assert filename == bundle.name
    assert digest == hashlib.sha256(bundle.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="overwrite"):
        release.build_bundle(source, wheels, tmp_path / "dist", "0.1.0-rc.1")
    committed["watch_me/private.pem"] = b"NEVER SHIP THIS EITHER"
    with pytest.raises(ValueError, match="Unsafe release file"):
        release.build_bundle(source, wheels, tmp_path / "dist", "0.2.0")


def test_refuse_dirty_commit_and_invalid_version(tmp_path, monkeypatch):
    monkeypatch.setattr(release.subprocess, "check_output", lambda *a, **k: " M tracked.py")
    with pytest.raises(ValueError, match="Commit tracked changes"):
        release.build_bundle(tmp_path, tmp_path, tmp_path, "1.0")
    with pytest.raises(ValueError, match="Invalid release version"):
        release.build_bundle(tmp_path, tmp_path, tmp_path, "../../unsafe")


def test_deployment_templates_are_isolated_and_offline():
    directory = ROOT / "watch_me/deployment"
    script = (directory / "install-debian13.sh").read_text()
    service = (directory / "watchme.service").read_text()
    nginx = (directory / "watchme.nginx.conf").read_text()
    assert "--no-index" in script and "--require-hashes" in script
    assert "SHA256SUMS" in script and "sha256sum" in script
    assert "apt install" not in script and "apt-get" not in script
    assert "systemctl reload nginx" not in script
    assert "runuser --user watchme" in script and "upgrade head" in script
    assert "--host 127.0.0.1 --port 8787" in service
    assert "User=watchme" in service and "UMask=0077" in service
    assert "ReadWritePaths=/var/lib/watchme" in service
    assert "AF_NETLINK" in service
    assert "server_name watchme.lan;" in nginx
    assert "allow 192.168.0.0/24;" in nginx and "deny all;" in nginx
    assert "default_server" not in nginx
    assert "proxy_set_header Upgrade" in nginx
    subprocess.run(["bash", "-n", str(directory / "install-debian13.sh")], check=True)
    blocks = re.findall(r"<<'PY'\n(.*?)\nPY", script, re.DOTALL)
    assert len(blocks) >= 5
    for block in blocks:
        compile(block, "install-debian13.sh Python preflight", "exec")
