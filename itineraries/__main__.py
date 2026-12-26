"""Migrate historical picks to verified locations.
按已核验的地点迁移精选路线。
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from .catalog import compile_picks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "audit", "terrain", "scenes", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    payload = args.scenes.read_bytes()
    featured, migrations, counts = compile_picks(args.data, args.audit, args.terrain, json.loads(payload))
    args.out.mkdir(parents=True)

    def encode(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"

    files = {
        "featured.json": encode(featured),
        "migrations.jsonl": "".join(map(encode, migrations)),
    }
    report = {"snapshotId": featured["snapshotId"], "scenesSha256": sha256(payload).hexdigest(),
              "counts": counts, "files": {}}
    for name, text in files.items():
        content = text.encode()
        (args.out / name).write_bytes(content)
        report["files"][name] = sha256(content).hexdigest()
    (args.out / "summary.json").write_text(encode(report), encoding="utf8", newline="\n")
    print(encode(report), end="")


if __name__ == "__main__":
    main()
