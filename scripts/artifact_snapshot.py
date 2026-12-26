"""Stage an immutable candidate for the maintenance command. 为维护命令生成不可改写的候选版本。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Iterable, Iterator

from scripts import snapshot_reader as reader


@contextmanager
def build_lock(root: Path) -> Iterator[None]:
    """Serialize projection writers on both supported platforms. 在两种系统上串行写入投影。"""
    path = reader.within(root.resolve(), f"{reader.SNAPSHOT_DIRNAME}/build.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            # The built-in ten-second wait is shorter than a real projection build.
            # 完整投影会超过系统内置的十秒等待时间，因此只在锁冲突时重试。
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except PermissionError:
                    time.sleep(0.1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class ArtifactSnapshotPublisher:
    """Produce candidates only. 只制作候选版本。"""

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        self.generations = reader.within(self.root, f"{reader.SNAPSHOT_DIRNAME}/{reader.GENERATION_DIRNAME}")

    def stage(self, targets: Iterable[str | Path], *, label: str, program_version: str = "1.0",
              tool_version: str = "1.0", rules_version: str = "1.0",
              source_root: Path | None = None, expected_id: str | None = None) -> dict:
        origin = source_root.resolve(strict=True) if source_root else self.root
        sources = {}
        seen = {reader.CANDIDATE_NAME}
        for item in targets:
            name = reader.canonical_relative(item)
            if name.casefold() in seen or name.startswith(reader.SNAPSHOT_DIRNAME + "/"):
                raise ValueError(f"duplicate or reserved artifact name: {name}")
            seen.add(name.casefold())
            sources[name] = reader.within(origin, name)
        return self._stage(sources, label, program_version, tool_version, rules_version, expected_id)

    def stage_active(self, *, label: str = "imported-legacy", program_version: str = "1.0",
                     tool_version: str = "1.0", rules_version: str | None = None) -> dict:
        """Import only bytes pinned by a valid old pointer. 迁移时只读取旧指针已固定的文件。"""
        current = reader.load_active_artifact_manifest(self.root)
        if not current or "candidateDigest" in current:
            raise ValueError("expected a legacy active generation")
        sources = {name: reader.active_artifact_path_from_manifest(self.root, current, name)
                   for name in current["files"]}
        return self._stage(sources, label, program_version, tool_version,
                           rules_version or current.get("rulesVersion"), current["snapshotId"])

    def _stage(self, sources, label, program_version, tool_version, rules_version, original_id=None):
        if not sources or any(not isinstance(value, str) or not value.strip()
                              for value in (label, program_version, tool_version, rules_version)):
            raise ValueError("candidate needs files, label and all version identifiers")
        files = {name: {"size": path.stat().st_size, "sha256": reader.sha256_file(path)}
                 for name, path in sorted(sources.items())}
        snapshot_id = reader.snapshot_content_id(files)
        if original_id is not None and original_id != snapshot_id:
            raise ValueError("candidate inputs differ from the registered hashes")
        payload = {
            "schema": reader.SCHEMA, "snapshotId": snapshot_id, "files": files, "label": label,
            "formatVersion": reader.FORMAT_VERSION, "minReaderVersion": reader.FORMAT_VERSION,
            "programVersion": program_version, "toolVersion": tool_version, "rulesVersion": rules_version,
        }
        # Identical builds converge on the same directory, including after concurrent staging.
        # 同一批内容对应同一个目录，并发制作也不会产生两份候选。
        suffix = f"{snapshot_id[:16]}-{reader.content_digest(payload)[:15]}"
        payload["generationPath"] = f"{reader.SNAPSHOT_DIRNAME}/{reader.GENERATION_DIRNAME}/{suffix}"
        generation = reader.within(self.root, payload["generationPath"])
        payload["candidateDigest"] = reader.candidate_digest(payload)
        if generation.exists():
            return reader.validate_manifest(self.root, payload)
        self.generations.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".staging-", dir=self.generations) as temporary:
            stage = Path(temporary)
            written = {}
            for name, metadata in files.items():
                destination = reader.native_path(stage / name)
                destination.parent.mkdir(parents=True, exist_ok=True)
                digest = metadata["sha256"]
                if digest in written:
                    os.link(written[digest], destination)
                else:
                    shutil.copyfile(sources[name], destination)
                    if destination.stat().st_size != metadata["size"] or reader.sha256_file(destination) != digest:
                        raise OSError(f"artifact changed while staging: {name}")
                    written[digest] = destination
            reader.within(stage, reader.CANDIDATE_NAME).write_bytes(reader.canonical_bytes(payload) + b"\n")
            try:
                stage.rename(generation)
            except OSError:
                if not generation.is_dir():
                    raise
                return reader.validate_manifest(self.root, payload)
        return payload


def main() -> None:
    """Migrate the pinned legacy input on explicit request. 仅在显式指定时迁移旧版活动资料。"""
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_subparsers(required=True).add_parser("import-active")
    command.add_argument("--root", type=Path, required=True)
    command.add_argument("--program-version", required=True)
    command.add_argument("--tool-version", required=True)
    command.add_argument("--rules-version")
    args = parser.parse_args()
    payload = ArtifactSnapshotPublisher(args.root).stage_active(
        program_version=args.program_version, tool_version=args.tool_version, rules_version=args.rules_version,
    )
    print(f"{payload['generationPath']}/{reader.CANDIDATE_NAME}")


if __name__ == "__main__":
    main()
