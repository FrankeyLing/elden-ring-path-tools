"""Decode one complete set of source chunks in recorded order.
按记录的顺序合并并解码整套来源分片。
"""

import base64
import json
import zlib


def decode_online_chunks(paths):
    chunks = sorted((json.loads(path.read_bytes()) for path in paths), key=lambda item: item["part"])
    if not chunks or any(
        chunk["parts"] != len(chunks) or chunk["part"] != index
        for index, chunk in enumerate(chunks, start=1)
    ):
        raise ValueError("Online source chunks are missing or duplicated")
    encoded = "".join(chunk["chunk"] for chunk in chunks)
    return json.loads(zlib.decompress(base64.b64decode(encoded, validate=True)))
