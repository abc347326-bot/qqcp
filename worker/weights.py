"""Trained-parameter weight files (JSON / NPZ) hosting and loading.

Weights are hosted next to the circuit body in R2 as
<content_hash>.weights.json|.npz, with format/size/array metadata in
the DB.  NPZ is a zip of .npy arrays; we validate the container and
read array headers (name/shape/dtype) without executing anything --
pickle payloads inside .npy object arrays are rejected, since loading
those is arbitrary code execution.  Loading values supports the
common numeric dtypes so `qcp weights download` can turn a hosted
file back into parameter values.
"""
from __future__ import annotations

import ast
import io
import json
import struct
import zipfile

MAX_WEIGHTS_BYTES = 10_000_000
_NUMERIC_DTYPES = {
    "<f8": ("d", 8), "<f4": ("f", 4), "<i8": ("q", 8), "<i4": ("i", 4),
    "|u1": ("B", 1), "<u4": ("I", 4), "<u8": ("Q", 8),
}


def _npy_header(data: bytes) -> tuple[dict, int]:
    if data[:6] != b"\x93NUMPY":
        raise ValueError("not a .npy array")
    major = data[6]
    if major == 1:
        header_len = struct.unpack("<H", data[8:10])[0]
        offset = 10
    else:
        header_len = struct.unpack("<I", data[8:12])[0]
        offset = 12
    header = ast.literal_eval(
        data[offset:offset + header_len].decode("latin1").strip())
    return header, offset + header_len


def inspect_weights(data: bytes, filename: str) -> dict:
    """Validate a weights file; return metadata (never executes it)."""
    if len(data) > MAX_WEIGHTS_BYTES:
        raise ValueError(f"weights file exceeds {MAX_WEIGHTS_BYTES} bytes")
    lower = filename.lower()
    if lower.endswith(".json"):
        parsed = json.loads(data)
        if not isinstance(parsed, dict):
            raise ValueError("weights JSON must be an object")
        return {"format": "json", "size": len(data),
                "keys": sorted(parsed.keys())}
    if lower.endswith(".npz"):
        arrays = []
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for name in zf.namelist():
                if not name.endswith(".npy"):
                    raise ValueError(f"unexpected entry in npz: {name}")
                header, _ = _npy_header(zf.read(name))
                descr = header["descr"]
                if descr == "|O":
                    raise ValueError(
                        f"object array {name} rejected (pickle payload)")
                arrays.append({"name": name[:-4], "shape": header["shape"],
                               "dtype": descr})
        if not arrays:
            raise ValueError("npz contains no arrays")
        return {"format": "npz", "size": len(data), "arrays": arrays}
    raise ValueError("weights file must be .json or .npz")


def load_weights(data: bytes, filename: str) -> dict:
    """Load weight values as plain Python numbers/lists."""
    meta = inspect_weights(data, filename)
    if meta["format"] == "json":
        return json.loads(data)
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            raw = zf.read(name)
            header, offset = _npy_header(raw)
            descr = header["descr"]
            if descr not in _NUMERIC_DTYPES:
                raise ValueError(f"unsupported dtype {descr} in {name}")
            fmt, size = _NUMERIC_DTYPES[descr]
            count = 1
            for dim in header["shape"]:
                count *= dim
            values = list(struct.unpack(
                f"<{count}{fmt}", raw[offset:offset + count * size]))
            out[name[:-4]] = values[0] if header["shape"] == () else values
    return out
