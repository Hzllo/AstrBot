"""Exercise the setup.py build command without importing the runtime package."""

import ast
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def command(tmp_path, monkeypatch, *, x86=False):
    source = Path(__file__).parents[1] / "third_party/openviking/setup.py"
    tree = ast.parse(source.read_text())
    node = next(
        item
        for item in tree.body
        if isinstance(item, ast.ClassDef) and item.name == "OpenVikingBuildExt"
    )
    namespace = {
        "build_ext": object,
        "Path": Path,
        "os": os,
        "sys": sys,
        "shutil": shutil,
        "ENGINE_BUILD_CONFIG": SimpleNamespace(
            is_x86=x86, cmake_variants=("sse3", "avx2", "avx512")
        ),
        "SKIP_CPP_BUILD": False,
        "CMAKE_PATH": "cmake",
    }
    exec(
        compile(ast.Module(body=[node], type_ignores=[]), str(source), "exec"),
        namespace,
    )
    result = namespace["OpenVikingBuildExt"]()
    result.build_lib = str(tmp_path / "wheel")
    result.extensions = ["native"]
    result.build_ov_cli_artifact = lambda: None
    result.build_ragfs_python_artifact = lambda: pytest.fail(
        "cached native artifacts must not compile"
    )
    result.build_extension = lambda extension: pytest.fail(
        "cached native artifacts must not compile"
    )
    root = tmp_path / "native"
    root.mkdir()
    monkeypatch.setenv("OV_PREBUILT_NATIVE_DIR", str(root))
    return result, root


def native_files(root, *, x86=False):
    suffix = ".pyd" if sys.platform == "win32" else ".abi3.so"
    names = ["openviking/lib/ragfs_python" + suffix]
    names += [
        f"openviking/storage/vectordb/engine/{name}{suffix}"
        for name in (
            ["_x86_caps", "_x86_sse3", "_x86_avx2", "_x86_avx512"]
            if x86
            else ["_native"]
        )
    ]
    for name in names:
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(name.encode())
    return names


@pytest.mark.parametrize("x86", [False, True])
def test_prebuilt_native_extensions_are_copied_without_compiling(
    tmp_path, monkeypatch, x86
):
    build, root = command(tmp_path, monkeypatch, x86=x86)
    names = native_files(root, x86=x86)
    build.run()
    for name in names:
        assert (Path(build.build_lib) / name).read_bytes() == (root / name).read_bytes()


@pytest.mark.parametrize("mutation", ["missing", "python", "symlink"])
def test_prebuilt_native_extensions_reject_incomplete_or_untrusted_files(
    tmp_path, monkeypatch, mutation
):
    build, root = command(tmp_path, monkeypatch)
    names = native_files(root)
    if mutation == "missing":
        (root / names[-1]).unlink()
    elif mutation == "python":
        (root / "openviking/injected.py").write_text("injected")
    else:
        if sys.platform == "win32":
            pytest.skip("creating symlinks needs Windows developer privileges")
        artifact = root / names[0]
        artifact.unlink()
        artifact.symlink_to(root / names[-1])
    with pytest.raises(RuntimeError, match="[Pp]rebuilt"):
        build.run()
    assert not Path(build.build_lib).exists()


def test_no_cache_keeps_normal_native_builds(tmp_path, monkeypatch):
    build, _ = command(tmp_path, monkeypatch)
    monkeypatch.delenv("OV_PREBUILT_NATIVE_DIR")
    calls = []
    build.build_ragfs_python_artifact = lambda: calls.append("ragfs")
    build.build_extension = lambda extension: calls.append(extension)
    build.run()
    assert calls == ["ragfs", "native"]
