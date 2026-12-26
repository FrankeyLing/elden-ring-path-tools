"""Seal a declared set of files without changing the active generation.
按配方封存指定文件，保持当前启用的版本不变。
"""

import argparse
from hashlib import sha256
from pathlib import Path

from data_maintenance.release_records import GRAPH, POLICY, PROFILES, read, require, write
from scripts.artifact_snapshot import ArtifactSnapshotPublisher, build_lock
from scripts.editions import PROGRAM_VERSION, TOOL_VERSION
from scripts.snapshot_reader import CANDIDATE_NAME, DIGEST, snapshot_content_id, within


def stage(root: Path, recipe: Path) -> dict:
    base = recipe.resolve(strict=True).parent
    spec = read(recipe)
    require(spec["schema"] == "route-candidate-recipe@1", "Unknown recipe")
    require(spec["programVersion"] == PROGRAM_VERSION and spec["toolVersion"] == TOOL_VERSION,
            "Incompatible producer")
    files = spec["files"]
    require(isinstance(files, dict) and {GRAPH, PROFILES} <= files.keys(), "Missing graph or profiles")
    require(all(isinstance(value, str) and DIGEST.fullmatch(value) for value in files.values()),
            "File digests must be full lowercase hashes")
    expected = snapshot_content_id({name: {"sha256": value} for name, value in files.items()})
    policy_path = within(base, POLICY)
    policy = read(policy_path)
    require(sha256(policy_path.read_bytes()).hexdigest() == spec["policySha256"], "Policy digest mismatch")
    require(policy["ruleVersion"] == spec["rulesVersion"], "Policy version mismatch")
    root = root.resolve(strict=True)
    require(not root.is_relative_to(base) and not base.is_relative_to(root), "Choose a separate installation")
    with build_lock(root):
        installed = within(root, POLICY)
        if installed.exists():
            require(read(installed) == policy, "An installation must keep its registered rule set")
        candidate = ArtifactSnapshotPublisher(root).stage(
            files, source_root=base, expected_id=expected, label=spec["label"],
            program_version=spec["programVersion"], tool_version=spec["toolVersion"],
            rules_version=spec["rulesVersion"],
        )
        # Initialize policy only after every source byte has matched the declaration.
        # 只有所有输入都通过逐件核对后，才在空安装目录写入规则。
        if not installed.exists():
            write(installed, policy)
        return candidate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--recipe", type=Path, required=True)
    args = parser.parse_args()
    candidate = stage(args.root, args.recipe)
    print(f"{candidate['generationPath']}/{CANDIDATE_NAME}")


if __name__ == "__main__":
    main()
