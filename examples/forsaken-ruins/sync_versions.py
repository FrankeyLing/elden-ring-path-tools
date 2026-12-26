"""Synchronize the public fixture with the installed producer.
用已安装的制作工具同步公开样例的版本号。
"""

import argparse
from importlib.metadata import version
import json
from pathlib import Path

from data_maintenance.release_records import read, require
from scripts.editions import PROGRAM_VERSION, TOOL_VERSION


def sync(update: bool):
    versions = {"programVersion": PROGRAM_VERSION, "toolVersion": TOOL_VERSION}
    for package, field in (("runtime", "programVersion"), ("tools", "toolVersion")):
        installed = version("elden-ring-path-" + package)
        require(installed == versions[field].replace("-alpha.", "a"), f"Unexpected {package} version")

    recipe = Path(__file__).resolve().with_name("recipe.json")
    spec = read(recipe)
    require(spec["schema"] == "route-candidate-recipe@1" and spec["label"] == "forsaken-ruins",
            "Expected the public ruins fixture")
    expected = {**spec, **versions}
    if spec != expected:
        require(update, f"Recipe out of date. Use --update for {versions}")
        # Preserve the independent file and policy digests when changing editions.
        # 更新版本号时保留独立登记的文件摘要和规则摘要。
        recipe.write_text(json.dumps(expected, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(versions))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true")
    sync(parser.parse_args().update)
