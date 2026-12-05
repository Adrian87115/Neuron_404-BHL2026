"""Downlink: packet serialisation and transports.

Wire format of one frame (all integers big-endian):

    b"DRN1" | u32 header_len | header (UTF-8 JSON) | u32 payload_len | payload

``payload`` is empty for telemetry and the encoded image (JPEG, or PNG when
Pillow is not installed) for image packets. ``header["encoding"]`` says which.
"""
from __future__ import annotations

import io
import json
import os
import socket
import struct
import zlib
from collections import deque
from typing import Protocol

import numpy as np

from .types import ImagePacket, TelemetryPacket

MAGIC = b"DRN1"

try:  # optional
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover
    _PILImage = None


def encode_png(img: np.ndarray) -> bytes:
    img = np.ascontiguousarray(img.astype(np.uint8))
    h, w = img.shape[:2]
    ctype = 0 if img.ndim == 2 else {3: 2, 4: 6}[img.shape[2]]
    raw = b"".join(b"\x00" + img[r].tobytes() for r in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ctype, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def encode_image(img: np.ndarray, jpeg_quality: int = 85) -> tuple[bytes, str]:
    if _PILImage is not None:
        buf = io.BytesIO()
        _PILImage.fromarray(img.astype(np.uint8)).save(buf, format="JPEG", quality=jpeg_quality)
        return buf.getvalue(), "jpeg"
    return encode_png(img), "png"


def encode_packet(pkt: TelemetryPacket | ImagePacket) -> bytes:
    if isinstance(pkt, ImagePacket):
        payload, enc = encode_image(pkt.image)
        header = pkt.metadata()
        header["encoding"] = enc
    else:
        payload, header = b"", pkt.to_dict()
    h = json.dumps(header, default=_json_default).encode()
    return MAGIC + struct.pack(">I", len(h)) + h + struct.pack(">I", len(payload)) + payload


def decode_packet(frame: bytes) -> tuple[dict, bytes]:
    """Ground-station side: returns (header dict, image bytes)."""
    if frame[:4] != MAGIC:
        raise ValueError("bad magic")
    (hl,) = struct.unpack(">I", frame[4:8])
    header = json.loads(frame[8:8 + hl])
    (pl,) = struct.unpack(">I", frame[8 + hl:12 + hl])
    return header, frame[12 + hl:12 + hl + pl]


def _json_default(o):
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if hasattr(o, "value"):
        return o.value
    raise TypeError(type(o))


# ----------------------------------------------------------------- transports
class Transport(Protocol):
    def send(self, pkt: TelemetryPacket | ImagePacket) -> None: ...


class MemoryTransport:
    def __init__(self):
        self.frames: list[bytes] = []

    def send(self, pkt) -> None:
        self.frames.append(encode_packet(pkt))


class FileTransport:
    """Writes telemetry to ``telemetry.jsonl`` and each image + metadata to disk."""

    def __init__(self, directory: str):
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self._tel = open(os.path.join(directory, "telemetry.jsonl"), "a")

    def send(self, pkt) -> None:
        if isinstance(pkt, ImagePacket):
            data, enc = encode_image(pkt.image)
            stem = os.path.join(self.dir, f"img_{pkt.seq:05d}")
            with open(f"{stem}.{'jpg' if enc == 'jpeg' else 'png'}", "wb") as f:
                f.write(data)
            with open(f"{stem}.json", "w") as f:
                json.dump(pkt.metadata(), f, indent=1, default=_json_default)
        else:
            self._tel.write(json.dumps(pkt.to_dict(), default=_json_default) + "\n")

    def close(self) -> None:
        self._tel.close()


class TcpTransport:
    """Length-prefixed frames over TCP with a bounded queue.

    Never blocks the control loop: if the link is down, frames are queued and
    the oldest are dropped. Telemetry and images share the queue; images are
    dropped first when it is full.
    """

    def __init__(self, host: str, port: int, max_queue: int = 200):
        self.addr = (host, port)
        self.q: deque[tuple[bool, bytes]] = deque()
        self.max_queue = max_queue
        self.sock: socket.socket | None = None

    def send(self, pkt) -> None:
        self.q.append((isinstance(pkt, ImagePacket), encode_packet(pkt)))
        while len(self.q) > self.max_queue:
            for i, (is_img, _) in enumerate(self.q):
                if is_img:
                    del self.q[i]
                    break
            else:
                self.q.popleft()
        self.flush()

    def flush(self) -> None:
        try:
            if self.sock is None:
                self.sock = socket.create_connection(self.addr, timeout=0.05)
            while self.q:
                _, data = self.q[0]
                self.sock.sendall(data)
                self.q.popleft()
        except OSError:
            if self.sock is not None:
                self.sock.close()
            self.sock = None
