"""Stage verified public editions for Cloudflare Pages, keeping their original URLs.
为各版已验收的公开资料准备托管目录，保留原来的访问地址。
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re


def archived_files(folder: Path, receipt: Path):
    audit = json.loads(receipt.read_bytes())
    raw = (folder / "manifest.json").read_bytes()
    stamp = sha256(raw).hexdigest()
    manifest = json.loads(raw)
    if (stamp != audit["manifest"] or manifest["audience"] != "public"
            or manifest["projection"] != "player"):
        raise ValueError(f"Unverified public manifest: {folder}")
    files = sorted((folder / "objects").iterdir())
    names = [p.name for p in files]
    if (len(files) + 1 != audit["files"] or not files
            or any(not re.fullmatch(r"[0-9a-f]{64}\.bin", name) for name in names)
            or sha256("\n".join(names).encode("ascii")).hexdigest() != audit["objectsHash"]):
        raise ValueError(f"Object inventory changed: {folder}")
    return stamp[:16], raw, files


def stage(editions, destination: Path):
    # Serve old links through an internal rewrite. The player refuses external redirects.
    # 旧地址通过站内改写直接返回内容，因为玩家程序会拒绝跳转。
    verified = [archived_files(folder, receipt) for folder, receipt in editions]
    if not verified or len({key for key, _, _ in verified}) != len(verified):
        raise ValueError("Expected distinct public editions")
    destination.mkdir()
    pool = destination / "v/history/objects"
    pool.mkdir(parents=True)
    rules = []
    for key, raw, files in verified:
        folder = destination / "v" / key
        folder.mkdir()
        (folder / "manifest.json").write_bytes(raw)
        for path in files:
            # Check every copy, including duplicates, before sharing the first one's bytes.
            # 同名文件也要逐份验明内容，才能共用第一份的字节。
            data = path.read_bytes()
            if sha256(data).hexdigest() != path.stem:
                raise ValueError(f"Corrupt public object: {path}")
            target = pool / path.name
            if not target.exists():
                target.write_bytes(data)
        rules.append(f"/v/{key}/objects/* /v/history/objects/:splat 200")
    # A completed rules file is the last step. A failed run cannot supply working version links.
    # 所有文件核验完才写入访问规则，未完成的目录无法解析旧版地址。
    (destination / "_redirects").write_text("\n".join(rules) + "\n", encoding="ascii", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", type=Path, nargs=2, action="append", required=True,
                        metavar=("PACK", "RECEIPT"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    stage(args.edition, args.out)
