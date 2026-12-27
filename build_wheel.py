"""Build one package from tracked files, without reusing a previous build directory.
从版本库登记的文件制作安装包，隔离以往构建目录。
"""
from argparse import ArgumentParser
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from zipfile import ZipFile


def build(root: Path, output: Path):
    source = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    if source["project"]["name"] == "elden-ring-path-tools":
        # Catch a stale sample or embedded version before spending time on a full rebuild.
        # 在全量制作前核对样例与内置版本，避免到安装时才发现版本过期。
        recipe = json.loads((root / "examples/forsaken-ruins/recipe.json").read_bytes())
        expected = source["project"]["version"].replace("a", "-alpha.")
        versions = (root / "scripts/editions.py").read_text(encoding="utf-8").splitlines()
        if recipe["toolVersion"] != expected or f'TOOL_VERSION = "{expected}"' not in versions:
            raise ValueError(f"Producer and sample must both declare {expected}")
    packages = {name.replace(".", "/") for name in source["tool"]["setuptools"]["packages"]}

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    paths = [p.decode() for p in git("ls-files", "-z").split(b"\0") if p]
    standalone = {f"{name}.py" for name in source["tool"]["setuptools"].get("py-modules", [])}
    if not standalone.issubset(paths):
        raise ValueError("Missing top-level modules")
    modules = standalone | {p for p in paths if p.endswith(".py") and Path(p).parent.as_posix() in packages}
    files = sorted(modules | {"pyproject.toml", "LICENSE"})
    if not modules or git("status", "--porcelain", "--", *files):
        raise ValueError("Commit the package sources before building")
    tag = git("rev-parse", "HEAD").decode().strip()
    # Use the earliest archive date so a new commit to the lockfile cannot change the wheel.
    # 统一使用归档格式允许的最早日期，避免提交锁定文件时改变安装包摘要。
    epoch = "315532800"
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        for name in files:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(git("show", f"{tag}:./{name}"))
        subprocess.run(["uv", "build", "--offline", "--wheel", "--python", sys.executable,
                        "-o", "dist"], env={**os.environ, "SOURCE_DATE_EPOCH": epoch}, cwd=folder, check=True)
        wheel, = (folder / "dist").glob("*.whl")
        with ZipFile(wheel) as archive:
            names = archive.namelist()
            notice, = (p for p in names if p.endswith(".dist-info/licenses/LICENSE"))
            if archive.read(notice) != (folder / "LICENSE").read_bytes():
                raise ValueError("Package license differs from source")
            actual = {p for p in names if ".dist-info/" not in p}
            if len(set(names)) != len(names) or actual != modules:
                raise ValueError(f"Unexpected wheel contents: {actual ^ modules}")
            for path in sorted(modules):
                if archive.read(path) != (folder / path).read_bytes():
                    raise ValueError(f"Module differs from source: {path}")
        output.mkdir(parents=True, exist_ok=True)
        with (output / wheel.name).open("xb") as dest:
            dest.write(wheel.read_bytes())
        print(tag, len(modules), wheel.name)


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--project", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    build(args.project.resolve(strict=True), args.out.resolve())
