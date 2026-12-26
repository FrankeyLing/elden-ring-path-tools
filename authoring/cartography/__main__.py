"""Produce a new candidate in an explicit authoring workspace.
在指定的离线制作副本内封存候选版本。
"""

import argparse
from contextlib import chdir
import json
import os
from pathlib import Path

from scripts.artifact_snapshot import build_lock
from scripts.editions import PROGRAM_VERSION, TOOL_VERSION
from scripts.snapshot_reader import within


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--game-snapshot", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    snapshot = args.game_snapshot.resolve(strict=True)
    if root.is_relative_to(snapshot) or snapshot.is_relative_to(root):
        parser.error("Keep the authoring workspace separate from the read-only game extraction")
    for name in ("data/v1/entities/route-batches-v5", "data/v1/central-integration/input-provenance.json",
                 "data/v1/packages/manifest.json", "data/maintenance/impact-rules.json",
                 ".local-work/route-evidence-article-text", ".local-work/route-evidence-article-blocks"):
        if not within(root, name).exists():
            parser.error(f"Missing authoring input: {name}")
    os.environ["ER_GAME_SNAPSHOT"] = str(snapshot)
    # Every producer runs in this workspace, isolated from uninstalled source trees.
    # 所有制作步骤共用这个工作目录，只加载已安装的模块。
    with chdir(root), build_lock(root):
        from cartography.projection import build

        result = build(PROGRAM_VERSION, TOOL_VERSION)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
