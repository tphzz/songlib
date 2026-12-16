"""Stdlib-only RIFF/WAVE and AIFF header probing & placeholder WAV synthesis (L1)."""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import struct
import tempfile
from typing import BinaryIO

from .io import is_unsafe_local_path
from .models import SongValidationError

_MAX_CHUNKS = 4096
_MAX_RIFF_U32 = 0xFFFF_FFFF
_VALID_PCM_TAGS = frozenset({1, 3, 0xFFFE})


@dataclass(frozen=True, slots=True)
class AudioFileProbe:
    """Technical format metadata read from a local WAV or AIFF header."""

    sample_rate: int
    channels: int
    bit_depth: int
    frames: int
    format_name: str = "WAV"

    @property
    def duration_seconds(self) -> float:
        return self.frames / float(self.sample_rate) if self.sample_rate > 0 else 0.0


def _decode_ieee_extended80(raw10: bytes) -> float:
    exp_sign, hi, lo = struct.unpack(">HII", raw10)
    sign = -1.0 if (exp_sign & 0x8000) else 1.0
    exp = exp_sign & 0x7FFF
    if exp == 0 and hi == 0 and lo == 0:
        return 0.0
    if exp == 0x7FFF:
        return float("nan")
    return sign * math.ldexp(((hi << 32) | lo) / float(1 << 63), exp - 16383)


def probe_wav_header(path: str | Path) -> AudioFileProbe | None:
    """Probe a RIFF/RF64 WAVE header without loading PCM data."""
    wav_path = Path(path)
    if is_unsafe_local_path(wav_path):
        raise SongValidationError(f"Refusing to probe unsafe or network path: {wav_path}")
    if not wav_path.is_file():
        return None
    try:
        with wav_path.open("rb") as fh:
            hdr = fh.read(12)
            if len(hdr) < 12 or hdr[:4] not in (b"RIFF", b"RF64") or hdr[8:12] != b"WAVE":
                return None
            sr = ch = bd = ba = 0
            data_size: int | None = None
            rf64_data_size: int | None = None
            for _ in range(_MAX_CHUNKS):
                chdr = fh.read(8)
                if len(chdr) < 8:
                    break
                cid = chdr[:4]
                csz = struct.unpack("<I", chdr[4:8])[0]
                if cid == b"ds64" and csz >= 28:
                    ds64 = fh.read(28)
                    if len(ds64) < 28:
                        return None
                    rf64_data_size = int(struct.unpack_from("<Q", ds64, 8)[0])
                    fh.seek(csz - 28 + (csz & 1), os.SEEK_CUR)
                elif cid == b"fmt " and csz >= 16:
                    fmt = fh.read(16)
                    if len(fmt) < 16:
                        return None
                    af, ch, sr, _br, ba, bd = struct.unpack("<HHIIHH", fmt)
                    if af not in _VALID_PCM_TAGS or ch <= 0 or sr <= 0 or ba <= 0:
                        return None
                    fh.seek(csz - 16 + (csz & 1), os.SEEK_CUR)
                elif cid == b"data":
                    data_size = rf64_data_size if (csz == _MAX_RIFF_U32 and rf64_data_size is not None) else csz
                    break
                else:
                    fh.seek(csz + (csz & 1), os.SEEK_CUR)
            if sr > 0 and ch > 0 and ba > 0 and data_size is not None:
                return AudioFileProbe(sr, ch, bd, data_size // ba, "WAV")
    except (OSError, struct.error, ValueError):
        return None
    return None


def probe_aiff_header(path: str | Path) -> AudioFileProbe | None:
    """Probe a FORM/AIFF header without loading PCM data."""
    aiff_path = Path(path)
    if is_unsafe_local_path(aiff_path):
        raise SongValidationError(f"Refusing to probe unsafe or network path: {aiff_path}")
    if not aiff_path.is_file():
        return None
    try:
        with aiff_path.open("rb") as fh:
            hdr = fh.read(12)
            if len(hdr) < 12 or hdr[:4] != b"FORM" or hdr[8:12] not in (b"AIFF", b"AIFC"):
                return None
            for _ in range(_MAX_CHUNKS):
                chdr = fh.read(8)
                if len(chdr) < 8:
                    break
                cid = chdr[:4]
                csz = struct.unpack(">I", chdr[4:8])[0]
                if cid == b"COMM" and csz >= 18:
                    comm = fh.read(18)
                    if len(comm) < 18:
                        return None
                    ch, frames, bd = struct.unpack(">hIh", comm[:8])
                    sr_float = _decode_ieee_extended80(comm[8:18])
                    if not math.isfinite(sr_float) or sr_float <= 0.0:
                        return None
                    sr = int(round(sr_float))
                    if ch > 0 and sr > 0 and bd > 0:
                        return AudioFileProbe(sr, ch, bd, frames, "AIFF")
                    return None
                fh.seek(csz + (csz & 1), os.SEEK_CUR)
    except (OSError, struct.error, ValueError):
        return None
    return None


def probe_audio_header(path: str | Path) -> AudioFileProbe | None:
    """Probe a local WAV or AIFF header, returning ``None`` for unsupported or missing files."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext in (".aif", ".aiff", ".aifc"):
        return probe_aiff_header(p)
    res = probe_wav_header(p)
    return res if res is not None else probe_aiff_header(p)


def _write_pcm_frames(
    fh: BinaryIO,
    *,
    sample_rate: int,
    channels: int,
    bit_depth: int,
    frames: int,
    mode: str,
    frequency_hz: float,
    gain_db: float,
) -> None:
    frame_bytes = channels * (bit_depth // 8)
    if mode == "silence" or frames <= 0:
        block = b"\x00" * (min(frames, max(1, 65536 // max(1, frame_bytes))) * frame_bytes)
        block_frames = len(block) // frame_bytes if frame_bytes else 1
        full, rem = divmod(frames, block_frames)
        for _ in range(full):
            fh.write(block)
        if rem:
            fh.write(block[: rem * frame_bytes])
        return
    amp = 1.0 if gain_db >= 0.0 else (0.0 if gain_db <= -300.0 else 10.0 ** (gain_db / 20.0))
    step = 2.0 * math.pi * frequency_hz / float(sample_rate)
    out = bytearray(frames * frame_bytes)
    pos = 0
    if bit_depth == 16:
        packer = struct.Struct(f"<{channels}h").pack_into
        for i in range(frames):
            iv = max(-32768, min(32767, int(round(amp * math.sin(step * i) * 32767.0))))
            packer(out, pos, *((iv,) * channels))
            pos += frame_bytes
    elif bit_depth == 24:
        for i in range(frames):
            iv = max(-8388608, min(8388607, int(round(amp * math.sin(step * i) * 8388607.0))))
            s = iv.to_bytes(3, "little", signed=True)
            out[pos : pos + frame_bytes] = s * channels
            pos += frame_bytes
    else:
        packer = struct.Struct(f"<{channels}f").pack_into
        for i in range(frames):
            fv = amp * math.sin(step * i)
            packer(out, pos, *((fv,) * channels))
            pos += frame_bytes
    fh.write(out)


def write_placeholder_wav(
    dest_path: str | Path,
    *,
    sample_rate: int = 48000,
    channels: int = 2,
    bit_depth: int = 24,
    frames: int = 48000,
    mode: str = "silence",
    frequency_hz: float = 1000.0,
    gain_db: float = -18.0,
) -> Path:
    """Atomically synthesize a valid PCM/float RIFF/WAVE placeholder file in pure Python."""
    dst = Path(dest_path)
    if is_unsafe_local_path(dst):
        raise SongValidationError(f"Refusing unsafe or network output path: {dst}")
    if bit_depth not in (16, 24, 32) or channels <= 0 or sample_rate <= 0 or frames < 0:
        raise SongValidationError("Invalid WAV parameters")
    if mode not in ("silence", "sine"):
        raise SongValidationError(f"Unsupported placeholder mode: {mode!r}")
    if not math.isfinite(frequency_hz) or frequency_hz <= 0.0 or not math.isfinite(gain_db):
        raise SongValidationError("frequency_hz must be finite and > 0 and gain_db must be finite")
    block_align = channels * (bit_depth // 8)
    data_size = frames * block_align
    riff_size = 4 + (8 + 16) + (8 + data_size + (data_size & 1))
    if riff_size > _MAX_RIFF_U32:
        raise SongValidationError("Placeholder WAV exceeds 4 GiB RIFF ceiling")
    af_tag = 3 if bit_depth == 32 else 1
    fmt_payload = struct.pack("<HHIIHH", af_tag, channels, sample_rate, sample_rate * block_align, block_align, bit_depth)

    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".songwav_", suffix=".tmp", dir=str(dst.parent))
    try:
        with os.fdopen(fd, "wb") as out_fh:
            out_fh.write(b"RIFF" + struct.pack("<I", riff_size) + b"WAVE")
            out_fh.write(b"fmt " + struct.pack("<I", 16) + fmt_payload)
            out_fh.write(b"data" + struct.pack("<I", data_size))
            _write_pcm_frames(
                out_fh,
                sample_rate=sample_rate,
                channels=channels,
                bit_depth=bit_depth,
                frames=frames,
                mode=mode,
                frequency_hz=frequency_hz,
                gain_db=gain_db,
            )
            if data_size & 1:
                out_fh.write(b"\x00")
            out_fh.flush()
            os.fsync(out_fh.fileno())
        os.replace(tmp_name, dst)
    except BaseException:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass
        raise
    return dst
