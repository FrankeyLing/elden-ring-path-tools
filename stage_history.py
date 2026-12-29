"""Stage verified public editions for Cloudflare Pages, keeping their original URLs.
为各版已验收的公开资料准备托管目录，保留原来的访问地址。
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re


def _public(raw, folder):
    manifest = json.loads(raw)
    if manifest["audience"] != "public" or manifest["projection"] != "player":
        raise ValueError(f"Unverified public manifest: {folder}")
    return manifest


def _objects(folder):
    files = sorted((folder / "objects").iterdir())
    if not files or any(not re.fullmatch(r"[0-9a-f]{64}\.bin", p.name)
                        or p.is_symlink() or not p.is_file() for p in files):
        raise ValueError(f"Invalid object inventory: {folder}")
    return files


def archived_files(folder: Path, receipt: Path):
    audit = json.loads(receipt.read_bytes())
    raw = (folder / "manifest.json").read_bytes()
    stamp = sha256(raw).hexdigest()
    _public(raw, folder)
    if stamp != (audit.get("manifest") or audit["version"]["manifest"]):
        raise ValueError(f"Unverified public manifest: {folder}")
    files = _objects(folder)
    names = "\n".join(p.name for p in files).encode("ascii")
    if len(files) + 1 != audit["files"] or sha256(names).hexdigest() != audit["objectsHash"]:
        raise ValueError(f"Object inventory changed: {folder}")
    return stamp[:16], raw, files


def _rule(key):
    return f"/v/{key}/objects/* /v/history/objects/:splat 200"


def _references(raw, folder, files):
    # A manifest names the route indexes. Only the indexes name their compressed packs.
    # 公开清单列出路线索引，路线分包的文件名须从索引中逐一读取。
    manifest = _public(raw, folder)
    used, packs = set(), set()
    routes = 0

    def resolve(ref):
        name = ref["sha256"] + ".bin"
        if name not in files or files[name] != ref["size"]:
            raise ValueError(f"Missing or truncated public object: {folder}/{name}")
        used.add(name)
        return name

    for key, ref in manifest["resources"].items():
        name = resolve(ref)
        if key.startswith("routes/"):
            rows = json.loads((folder / "objects" / name).read_bytes())
            routes += len(rows)
            for row in rows.values():
                packs.add(resolve(row["pack"]))
    stats = manifest["statistics"]
    if not packs or (len(packs), routes) != (stats["packs"], stats["routes"]):
        raise ValueError(f"Incomplete route inventory: {folder}")
    return used


def _verified(path):
    data = path.read_bytes()
    if sha256(data).hexdigest() != path.stem:
        raise ValueError(f"Corrupt public object: {path}")
    return data


def _layout(root, rules, *, read_back=False):
    def inventory(folder):
        return {p.name: len(_verified(p)) if read_back else p.stat().st_size for p in _objects(folder)}

    versions = root / "v"
    direct, archived = {}, {}
    pool = versions / "history"
    pooled = inventory(pool) if pool.exists() else {}
    shared = set()
    for folder in versions.iterdir():
        if folder == pool:
            continue
        key = folder.name
        raw = (folder / "manifest.json").read_bytes()
        if key != sha256(raw).hexdigest()[:16]:
            raise ValueError(f"Unverified public manifest: {folder}")
        if (folder / "objects").exists():
            files = inventory(folder)
            if _references(raw, folder, files) != files.keys():
                raise ValueError(f"Unexpected public objects: {folder}")
            direct[key] = raw
        else:
            shared.update(_references(raw, pool, pooled))
            archived[key] = raw
    if shared != pooled.keys():
        raise ValueError(f"Unexpected shared objects: {pool}")
    # Every archived URL needs exactly one internal rewrite, and a direct URL needs none.
    # 每版共享文件必须有且只有一条站内改写规则。直出目录不能被改写。
    if not (direct or archived) or sorted(rules) != sorted(map(_rule, archived)):
        raise ValueError(f"Routing does not match the hosted editions: {root}")
    return direct, archived


def _copy(files, folder):
    objects = folder / "objects"
    objects.mkdir(parents=True, exist_ok=True)
    for path in files:
        # Check every copy, including duplicates, before sharing the first one's bytes.
        # 同名文件也要逐份验明内容，才能共用第一份的字节。
        data = _verified(path)
        target = objects / path.name
        if not target.exists():
            target.write_bytes(data)


def stage(editions, destination: Path, *, previous: Path | None = None, archive=()):
    verified = [archived_files(folder, receipt) for folder, receipt in editions]
    keys = {key for key, _, _ in verified}
    if not verified or len(keys) != len(verified):
        raise ValueError("Expected distinct public editions")
    prior, archived = {}, {}
    if previous is not None:
        headers = (previous / "_headers").read_bytes()
        if not headers.strip():
            raise ValueError("Empty hosting headers")
        prior, archived = _layout(previous, (previous / "_redirects").read_text("ascii").splitlines())
        if keys & (prior.keys() | archived.keys()):
            raise ValueError("Edition already hosted")
    archive = set(archive)
    if not archive <= prior.keys():
        raise ValueError("Only direct editions can move to history")

    destination.mkdir()
    versions = destination / "v"
    pool = versions / "history"
    # An incremental release serves new editions directly. Legacy archive-only calls share all files.
    # 增量发布时新版从自己的目录读取文件。沿用原来的归档命令时，各版共用文件。
    if previous is not None:
        if archived:
            _copy(_objects(previous / "v/history"), pool)
        verified.extend((key, raw, _objects(previous / "v" / key)) for key, raw in prior.items())
    else:
        archive = keys
    direct = {}
    for key, raw, files in verified:
        if key in archive:
            archived[key] = raw
            _copy(files, pool)
        else:
            direct[key] = raw
            _copy(files, versions / key)
    for key, raw in (direct | archived).items():
        folder = versions / key
        folder.mkdir(exist_ok=True)
        (folder / "manifest.json").write_bytes(raw)
    rules = [_rule(key) for key in archived]
    if previous is not None:
        rules.sort()
        if _layout(destination, rules, read_back=True) != (direct, archived):
            raise ValueError("Hosted edition set changed")
        (destination / "_headers").write_bytes(headers)
    # A completed rules file is the last step. A failed run cannot supply working version links.
    # 所有文件核验完才写入访问规则，未完成的目录无法解析旧版地址。
    (destination / "_redirects").write_text("".join(rule + "\n" for rule in rules), encoding="ascii", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", type=Path, nargs=2, action="append", required=True,
                        metavar=("PACK", "RECEIPT"))
    parser.add_argument("--previous", type=Path, metavar="SITE", help="Carry forward this approved hosting tree")
    parser.add_argument("--archive", action="append", default=[], metavar="KEY",
                        help="Move one previous direct edition to shared storage (repeatable)")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    stage(args.edition, args.out, previous=args.previous, archive=args.archive)
