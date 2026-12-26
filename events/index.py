"""Read one edition of the event files and index calls by their actual scope.
读取同一版本的事件文件，按调用的实际作用域建立索引。
"""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from struct import Struct
from typing import Iterator, NamedTuple
import json

type Opcode = tuple[int, int]
type Value = int | float | None

# Type codes belong to this definition file. Reject unexamined editions.
# 类型编号来自这份指令定义。其他版本必须先核对布局。
DEFINITION_DIGEST = "20d6f4c6fcbe57bb8fd3862927bacd344bf327d302ccd4f844c352222d298af0"
TYPES = {code: Struct("<" + fmt) for code, fmt in enumerate("BHIbhif")}
LOCAL, SHARED = (2000, 0), (2000, 6)


class Location(NamedTuple):
    file: str
    event: int
    index: int


class Patch(NamedTuple):
    target: int
    source: int
    size: int


class Field(NamedTuple):
    name: str
    offset: int
    reader: Struct


@dataclass(frozen=True, slots=True)
class Layout:
    name: str
    fields: tuple[Field, ...]
    size: int

    @classmethod
    def parse(cls, definition: dict) -> "Layout":
        fields = []
        offset = 0
        for arg in definition["args"]:
            reader = TYPES.get(arg["type"])
            if reader is None:
                raise ValueError(f"Unknown type {arg['type']} in {definition['name']}")
            offset += -offset % reader.size
            fields.append(Field(arg["name"], offset, reader))
            offset += reader.size
        return cls(definition["name"], tuple(fields), offset + -offset % 4)

    def decode(self, raw: bytes, *, variadic: bool = False) -> tuple[Value, ...]:
        if len(raw) != self.size and not (variadic and len(raw) >= self.size and len(raw) % 4 == 0):
            raise ValueError(f"{self.name} expects {self.size} bytes, got {len(raw)}")
        return tuple(field.reader.unpack_from(raw, field.offset)[0] for field in self.fields)


@dataclass(frozen=True, slots=True)
class Instruction:
    location: Location
    opcode: Opcode
    layout: Layout
    raw: bytes
    values: tuple[Value, ...]
    patches: tuple[Patch, ...]

    @classmethod
    def parse(cls, location: Location, opcode: Opcode, layout: Layout,
              raw: bytes, patches: tuple[Patch, ...]) -> "Instruction":
        call = opcode in (LOCAL, SHARED)
        if call and patches:
            raise ValueError(f"Dynamic invocation at {location} needs a verified call chain")
        occupied = set()
        for target, source, size in patches:
            span = range(target, target + size)
            if min(source, target) < 0 or size < 1 or target + size > len(raw) or occupied.intersection(span):
                raise ValueError(f"Invalid parameter destination at {location}")
            occupied.update(span)
        return cls(location, opcode, layout, raw, layout.decode(raw, variadic=call), patches)

    def _resolve(self, caller: "Instruction | None") -> "Resolution":
        if not self.patches:
            return Resolution(self, None, self.values)
        if caller is None:
            # Preserve literal fields when only the flag is missing.
            # 如果只缺标志参数，就保留其他字段中的常量。
            values = tuple(
                None if any(p.target < f.offset + f.reader.size and p.target + p.size > f.offset
                            for p in self.patches) else value
                for f, value in zip(self.layout.fields, self.values, strict=True)
            )
            return Resolution(self, None, values)
        args = caller.raw[8:]
        raw = bytearray(self.raw)
        for target, source, size in self.patches:
            if source + size > len(args):
                raise ValueError(f"Short parameter buffer at {caller.location} for {self.location}")
            raw[target:target + size] = args[source:source + size]
        return Resolution(self, caller, self.layout.decode(raw))


class Resolution(NamedTuple):
    instruction: Instruction
    caller: Instruction | None
    values: tuple[Value, ...]

    @property
    def site(self) -> Location:
        return (self.caller or self.instruction).location


class EventIndex:
    def __init__(self):
        self.sources: dict[str, str] = {}
        self.events: dict[tuple[str, int], tuple[Instruction, ...]] = {}
        self.parameters: dict[tuple[str, int], tuple[dict, ...]] = {}
        self.definitions: dict[Opcode, dict] = {}
        self.instructions: dict[Opcode, list[Instruction]] = defaultdict(list)
        self.calls: dict[tuple[str, int], list[Instruction]] = defaultdict(list)

    @classmethod
    def read(cls, files: Path, definitions: Path, *,
             local_templates: dict[Location, int] | None = None) -> "EventIndex":
        raw = definitions.read_bytes()
        if sha256(raw).hexdigest() != DEFINITION_DIGEST:
            raise ValueError("Unverified event instruction definitions")
        index = cls()
        index.definitions = {
            (group["index"], row["index"]): row
            for group in json.loads(raw)["main_classes"] for row in group["instrs"]
        }
        layouts = {opcode: Layout.parse(row) for opcode, row in index.definitions.items()}
        for path in sorted(files.glob("*.json")):
            if path.name == "batch-manifest.json":
                continue
            try:
                index._add(path.stem, json.loads(path.read_bytes()), layouts)
            except (ValueError, KeyError, TypeError) as error:
                raise ValueError(f"Invalid event source {path.name}: {error}") from error
        if not index.sources:
            raise ValueError("No parsed event sources")
        if local_templates:
            index._bind_local(local_templates)
        return index

    def _bind_local(self, overrides: dict[Location, int]) -> None:
        # Only an independently recorded call can refer to a file-local replacement.
        # 只有原始账本明确指出的调用才可以改用本地图的模板。
        for site, event in overrides.items():
            local, shared = (site.file, event), ("common_func", event)
            calls = self.calls.get(shared, [])
            matches = [call for call in calls if call.location == site]
            if shared in self.events or local not in self.events or len(matches) != 1:
                raise ValueError(f"Unproven local event {event} at {site}")
            call, = matches
            calls.remove(call)
            self.calls[local].append(call)
            if not calls:
                del self.calls[shared]

    def _add(self, name: str, data: dict, layouts: dict[Opcode, Layout]) -> None:
        if (data["schema"] != "elden-ring-local-emevd-file@1" or data["format"] != "Sekiro"
                or data["source_file"] != f"{name}.emevd.dcx" or name in self.sources):
            raise ValueError(f"Unknown or duplicate event file {name}")
        self.sources[name] = data["source_sha256"]
        for event in data["events"]:
            event_id = event["id"]
            if (name, event_id) in self.events:
                raise ValueError(f"Duplicate event {event_id}")
            sequence = []
            patches = defaultdict(list)
            for row in event["parameters"]:
                patches[row["instruction_index"]].append(Patch(
                    row["target_start_byte"], row["source_start_byte"], row["byte_count"]))
            for i, row in enumerate(event["instructions"]):
                loc = Location(name, event_id, i)
                if row["index"] != i:
                    raise ValueError(f"Nonsequential instruction at {loc}")
                opcode = (row["bank"], row["id"])
                try:
                    item = Instruction.parse(loc, opcode, layouts[opcode], bytes.fromhex(row["args_hex"]),
                                             tuple(patches.pop(i, ())))
                except (KeyError, ValueError) as error:
                    raise ValueError(f"{loc}: {error}") from error
                self.instructions[opcode].append(item)
                sequence.append(item)
                if opcode in (LOCAL, SHARED):
                    scope = "common_func" if opcode == SHARED else name
                    self.calls[scope, item.values[1]].append(item)
            if patches:
                raise ValueError(f"Parameter refers to missing instruction in event {event_id}")
            self.events[name, event_id] = tuple(sequence)
            self.parameters[name, event_id] = tuple(event["parameters"])

    def resolve(self, *opcodes: Opcode) -> Iterator[Resolution]:
        for opcode in opcodes:
            for item in self.instructions.get(opcode, ()):
                loc = item.location
                callers = self.calls.get((loc.file, loc.event)) if item.patches else None
                for caller in callers or (None,):
                    yield item._resolve(caller)
