"""Generate boss reward evidence in a fresh authoring file.
将首领奖励的证据写入新文件。
"""

import argparse
from collections import Counter
import json
from pathlib import Path

from . import EventIndex, TUTORIAL, object_roots, remembrances, rewards, source_inputs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("files", "definitions", "params", "maps", "registry", "talks", "labels", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Please select a new output directory")
    registry = json.loads(args.registry.read_bytes())
    if registry["schema"] != "errn-entity-registry@1":
        parser.error("Unrecognized entity registry")
    index = EventIndex.read(args.files, args.definitions)
    inputs = source_inputs(index, args.params, args.talks, args.labels)
    roots = object_roots(args.params, args.maps)
    awards = list(rewards(index, args.params, object_roots=roots))
    result = remembrances(index, awards, registry["entities"])
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    snapshot = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    args.output.mkdir()
    with (args.output / "event-inputs.json").open("x", encoding="utf-8", newline="\n") as out:
        out.write(snapshot + "\n")
    with (args.output / "boss-remembrance-pairs.json").open("x", encoding="utf-8", newline="\n") as out:
        out.write(text + "\n")
    print(json.dumps({
        "files": len(index.sources), "events": len(index.events), "dialogues": len(inputs["talk"]),
        "instructions": sum(map(len, index.events.values())),
        "calls": sum(map(len, index.calls.values())),
        "awards": Counter(award.status for award in awards),
        "tutorials": Counter("missing_caller" if x.values[0] is None else "known"
                             for x in index.resolve(TUTORIAL)),
        "remembrances": len({row["remembrance"] for row in result["records"]}),
        "pairs": len(result["records"]),
    }, sort_keys=True))


if __name__ == "__main__":
    main()
