"""Which files the media tools may open, and how they must be told to open them.

The container is read from the file's first bytes and then named to ffmpeg, so
ffmpeg never chooses a format from the content, and only the ``file`` protocol
is allowed, so an input cannot make it open anything but local files.
"""

from __future__ import annotations

from app.core.security import UnsafeInput

ACCEPTED = "MP4, MOV, MKV or WebM"


def input_format(path: str) -> str:
    """The ffmpeg demuxer for ``path``. Raises ``UnsafeInput`` for anything else."""
    with open(path, "rb") as handle:
        head = handle.read(12)
    if head[4:8] in (b"ftyp", b"moov", b"mdat", b"wide"):
        return "mov"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    raise UnsafeInput(f"The file is not an {ACCEPTED} video")


def input_options(path: str) -> list[str]:
    """Options that go directly before ``path`` on an ffmpeg or ffprobe command."""
    return ["-protocol_whitelist", "file", "-f", input_format(path)]
