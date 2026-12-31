"""Stage verified public editions for Cloudflare Pages, keeping their original URLs.
为各版已验收的公开资料准备托管目录，保留原来的访问地址。
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory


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


def _complete(raw, folder, inventory):
    if _references(raw, folder, inventory) != inventory.keys():
        raise ValueError(f"Unexpected public objects: {folder}")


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
            _complete(raw, folder, inventory(folder))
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


def _write_site(destination, copies, direct, archived, headers):
    versions = destination / "v"
    for key, files in copies:
        _copy(files, versions / key)
    for key, raw in (direct | archived).items():
        folder = versions / key
        folder.mkdir(exist_ok=True)
        (folder / "manifest.json").write_bytes(raw)
    rules = [_rule(key) for key in archived]
    if headers is not None:
        rules.sort()
        if _layout(destination, rules, read_back=True) != (direct, archived):
            raise ValueError("Hosted edition set changed")
        (destination / "_headers").write_bytes(headers)
    (destination / "_redirects").write_text("".join(rule + "\n" for rule in rules), encoding="ascii", newline="\n")


def stage(editions, destination: Path, *, previous: Path | None = None, archive=(),
          share_new: bool = False, max_files: int | None = None):
    if max_files is not None and (type(max_files) is not int or max_files < 1):
        raise ValueError("--max-files must be a positive integer")
    if type(share_new) is not bool:
        raise ValueError("--share-new must be a boolean")
    verified = []
    for folder, receipt in editions:
        key, raw, files = archived_files(folder, receipt)
        if share_new:
            # Validate each edition alone so the pool cannot mask missing route packs.
            # 先单独核对每个新版，避免共享目录里已有的路线分包掩盖缺件。
            _complete(raw, folder, {p.name: p.stat().st_size for p in files})
        verified.append((key, raw, files))
    keys = {key for key, _, _ in verified}
    if not verified or len(keys) != len(verified):
        raise ValueError("Expected distinct public editions")
    prior, archived = {}, {}
    headers = None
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
    if previous is None or share_new:
        archive.update(keys)

    copies = []
    if previous is not None:
        if archived:
            copies.append(("history", _objects(previous / "v/history")))
        verified.extend((key, raw, _objects(previous / "v" / key)) for key, raw in prior.items())
    direct = {}
    for key, raw, files in verified:
        if key in archive:
            archived[key] = raw
            copies.append(("history", files))
        else:
            direct[key] = raw
            copies.append((key, files))

    # Count destination paths before copying. Identical objects share a path only in history.
    # 复制前按目标路径计数。只有放入共享目录的同名文件才共用一份。
    if max_files is not None:
        objects = {(key, path.name) for key, files in copies for path in files}
        content = len(objects) + len(direct) + len(archived)
        if content > max_files:
            # Pages uploads the redirect and header rules separately from the content files.
            # 托管程序单独上传改写规则和响应头，只有内容文件占用发布配额。
            total = content + 1 + int(headers is not None)
            eligible = sorted(prior.keys() - archive)
            if eligible:
                hint = ("Repeat --archive KEY for each approved older direct edition, then retry. "
                        "Eligible keys: " + ", ".join(eligible))
            elif keys - archive:
                hint = "Use --share-new to share incoming editions with history, then retry."
            else:
                hint = "No older direct editions remain to share. Use a host with more capacity."
            raise ValueError(f"Hosting requires {content} content files ({total} files in total), "
                             f"exceeding --max-files {max_files} by {content - max_files}. {hint}")

    # Publish the complete directory in one rename on the same volume.
    # 在同一卷的临时目录核验全部文件，成功后一次改名交付。
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as scratch:
        pending = Path(scratch) / "site"
        _write_site(pending, copies, direct, archived, headers)
        pending.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", type=Path, nargs=2, action="append", required=True,
                        metavar=("PACK", "RECEIPT"))
    parser.add_argument("--previous", type=Path, metavar="SITE", help="Carry forward this approved hosting tree")
    parser.add_argument("--archive", action="append", default=[], metavar="KEY",
                        help="Move one previous direct edition to shared storage (repeatable)")
    parser.add_argument("--share-new", action="store_true",
                        help="Share all incoming editions with the history pool")
    parser.add_argument("--max-files", type=int, metavar="N",
                        help="Limit content files, including manifests but excluding _headers and _redirects")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        stage(args.edition, args.out, previous=args.previous, archive=args.archive,
              share_new=args.share_new, max_files=args.max_files)
    except ValueError as error:
        parser.error(str(error))
