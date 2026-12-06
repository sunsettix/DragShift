"""Audio probing, format conversions, and reference-matching via FFmpeg / FFprobe."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .util import CONFIG, UserError, sibling

AUDIO_TARGETS = ["WAV", "FLAC", "AAC", "EAC3", "MP3", "OPUS", "OGG", "AC3", "ALAC", "AIFF"]

LOSSLESS_TARGETS = frozenset({"WAV", "FLAC", "ALAC", "AIFF"})

AUDIO_FORMAT_HINTS = {
    "WAV": "Lossless · uncompressed PCM",
    "FLAC": "Lossless · compressed",
    "AAC": "Lossy · Apple / web M4A",
    "EAC3": "Lossy · Dolby Digital Plus",
    "MP3": "Lossy · universal",
    "OPUS": "Lossy · modern, small",
    "OGG": "Lossy · Ogg Vorbis",
    "AC3": "Lossy · Dolby Digital",
    "ALAC": "Lossless · Apple",
    "AIFF": "Lossless · uncompressed Apple",
}

# FFmpeg encoder name -> codec name ffprobe reports for its output
_ENCODER_CODEC = {"libmp3lame": "mp3", "libopus": "opus", "libvorbis": "vorbis", "libfdk_aac": "aac"}
_LOSSLESS_CODECS = ("flac", "alac")

AUDIO_EXT_ALIASES = {
    "ec3": "EAC3",
    "eac3": "EAC3",
    "m4a": "AAC",
    "aac": "AAC",
    "oga": "OGG",
    "ogg": "OGG",
    "aif": "AIFF",
    "aiff": "AIFF",
}

ProgressCB = Callable[[float, str], None]


def _popen_kwargs() -> dict:
    kw: dict = {}
    if sys.platform == "win32":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return kw


def _exe_name(name: str) -> str:
    return f"{name}.exe" if sys.platform == "win32" and not name.lower().endswith(".exe") else name


def find_binary(name: str) -> str | None:
    """Locate ffmpeg or ffprobe from Settings, bundled bin/, PATH, or standard folders."""
    exe = _exe_name(name)
    custom = str(CONFIG.get("ffmpeg_path") or "").strip().strip('"')
    if custom:
        cp = Path(custom)
        if cp.is_dir():
            cand = cp / exe
            if cand.is_file():
                return str(cand)
        elif cp.is_file():
            if name == "ffmpeg" or cp.stem.lower() == name.lower():
                return str(cp)
            sib = cp.with_name(exe)
            if sib.is_file():
                return str(sib)

    roots = []
    if getattr(sys, "_MEIPASS", None):
        roots.append(Path(sys._MEIPASS) / "bin")
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).parent / "bin")
        roots.append(Path(sys.executable).parent)
    roots.append(Path(__file__).with_name("bin"))
    for r in roots:
        cand = r / exe
        if cand.is_file():
            return str(cand)

    found = shutil.which(name)
    if found:
        return found

    if sys.platform == "win32":
        win_cands = [
            Path(r"C:\ffmpeg\bin") / exe,
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / exe,
            Path(r"C:\ProgramData\chocolatey\bin") / exe,
        ]
        for cand in win_cands:
            if cand.is_file():
                return str(cand)
    return None


def require_ffmpeg() -> str:
    p = find_binary("ffmpeg")
    if not p:
        raise UserError(
            "FFmpeg was not found. Install FFmpeg or set its path in Settings → FFmpeg."
        )
    return p


def require_ffprobe() -> str:
    p = find_binary("ffprobe")
    if not p:
        raise UserError(
            "FFprobe was not found alongside FFmpeg. Please install a full FFmpeg build or set its path in Settings."
        )
    return p


def ffmpeg_status() -> tuple[bool, str]:
    """Return (available, short_status_label) for Settings UI."""
    ff = find_binary("ffmpeg")
    fp = find_binary("ffprobe")
    if not ff:
        return False, "FFmpeg not found (configure path or add to PATH)"
    if not fp:
        return False, f"FFprobe missing next to {Path(ff).name}"
    try:
        res = subprocess.run(
            [ff, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            encoding="utf-8",
            errors="replace",
            **_popen_kwargs(),
        )
        first = (res.stdout or "").splitlines()[0] if res.stdout else "FFmpeg ready"
        if first.lower().startswith("ffmpeg version "):
            ver = first[15:].split(" Copyright")[0].strip()
            return True, f"Detected: {ver}"
        return True, first[:64]
    except Exception as e:
        return False, f"FFmpeg check failed: {e}"


@lru_cache(maxsize=4)
def _encoders_for(ffmpeg_exe: str) -> frozenset[str]:
    try:
        res = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=8,
            encoding="utf-8",
            errors="replace",
            **_popen_kwargs(),
        )
        out = set()
        for line in (res.stdout or "").splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0].startswith("A"):
                out.add(parts[1])
        return frozenset(out)
    except Exception:
        return frozenset()


@lru_cache(maxsize=4)
def _has_soxr(ffmpeg_exe: str) -> bool:
    try:
        res = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-buildconf"],
            capture_output=True, text=True, timeout=8,
            encoding="utf-8", errors="replace", **_popen_kwargs(),
        )
        return "libsoxr" in (res.stdout or "") + (res.stderr or "")
    except Exception:
        return False


def _quality_opts(ffmpeg_exe: str) -> list[str]:
    """High-quality resampling (SoX, if built in) and TPDF dither for any bit-depth reduction.

    These only take effect when the sample rate or sample format actually changes.
    """
    opts = ["-dither_method", "triangular_hp"]
    if _has_soxr(ffmpeg_exe):
        opts = ["-resampler", "soxr", "-precision", "28"] + opts
    return opts


def _is_lossless(codec: str) -> bool:
    return codec.startswith("pcm_") or codec in _LOSSLESS_CODECS


def _can_copy(src: "AudioStreamSpec", codec: str, sr: int | None, ch: int | None,
              max_bit_rate: int | None = None) -> bool:
    """True when the source stream can be copied bit-for-bit instead of re-encoded."""
    if src.codec_name != codec:
        return False
    if sr and src.sample_rate and src.sample_rate != sr:
        return False
    if ch and src.channels and src.channels != ch:
        return False
    if max_bit_rate and src.bit_rate and not _is_lossless(codec) and src.bit_rate > max_bit_rate * 1.1:
        return False
    return True


def _infer_bit_depth(sample_fmt: str, bits_raw: int | None) -> int | None:
    if bits_raw and bits_raw > 0:
        return bits_raw
    sf = (sample_fmt or "").lower()
    if sf.startswith("u8"):
        return 8
    if sf.startswith("s16"):
        return 16
    if sf.startswith("s24"):
        return 24
    if sf.startswith(("s32", "flt")):
        return 32
    if sf.startswith("dbl"):
        return 64
    return None


def _channels_label(ch: int, layout: str) -> str:
    if layout:
        clean = layout.replace("(side)", "").strip()
        return f"{ch} ({clean})"
    names = {1: "1 (mono)", 2: "2 (stereo)", 6: "6 (5.1)", 8: "8 (7.1)"}
    return names.get(ch, f"{ch} ch")


@dataclass
class AudioStreamSpec:
    index: int
    audio_index: int
    codec_name: str
    codec_long_name: str
    profile: str
    sample_rate: int
    channels: int
    channel_layout: str
    bit_rate: int | None
    bit_depth: int | None
    sample_fmt: str
    duration: float | None
    language: str = ""
    title: str = ""

    @property
    def display_codec(self) -> str:
        c = self.codec_name.upper()
        if c.startswith("PCM_"):
            depth = f"{self.bit_depth}-bit " if self.bit_depth else ""
            if "F32" in c or "F64" in c:
                return f"PCM {depth}float"
            return f"PCM {depth}".strip()
        if self.profile and self.profile.lower() not in ("unknown", c.lower()):
            return f"{c} ({self.profile})"
        return c

    @property
    def display_rate(self) -> str:
        if not self.sample_rate:
            return "Unknown"
        if self.sample_rate % 1000 == 0:
            return f"{self.sample_rate // 1000} kHz"
        return f"{self.sample_rate / 1000:.1f} kHz"

    @property
    def display_channels(self) -> str:
        return _channels_label(self.channels, self.channel_layout)

    @property
    def display_quality(self) -> str:
        if self.codec_name.startswith("pcm_") or self.codec_name in ("flac", "alac"):
            bits = f"{self.bit_depth}-bit" if self.bit_depth else self.sample_fmt or "lossless"
            if self.bit_rate:
                return f"{bits} · {self.bit_rate // 1000} kbps"
            return f"{bits} (lossless)"
        if self.bit_rate:
            return f"{round(self.bit_rate / 1000)} kbps"
        return "VBR / Auto"

    @property
    def track_label(self) -> str:
        parts = [f"Track {self.audio_index + 1}"]
        if self.language:
            parts.append(self.language)
        if self.title:
            parts.append(self.title)
        parts.append(self.display_codec)
        parts.append(self.display_channels)
        parts.append(self.display_quality)
        return " · ".join(parts)

    @property
    def compact_summary(self) -> str:
        bits = [self.display_codec, self.display_rate, self.display_channels]
        if self.bit_rate and not self.codec_name.startswith("pcm_"):
            bits.append(f"{round(self.bit_rate / 1000)} kbps")
        elif self.bit_depth and not self.codec_name.startswith("pcm_"):
            bits.append(f"{self.bit_depth}-bit")
        return " · ".join(bits)


@dataclass
class ProbeResult:
    path: Path
    is_video: bool
    format_name: str
    duration: float | None
    streams: list[AudioStreamSpec] = field(default_factory=list)


@dataclass
class ReferencePlan:
    stream: AudioStreamSpec
    out_ext: str
    target_label: str
    codec_args: list[str]
    sample_rate: int
    channels: int
    bit_rate: int | None
    note: str = ""
    fallback_used: bool = False


def probe_audio(path: str | Path) -> ProbeResult:
    """Inspect audio streams of any audio or video file using ffprobe."""
    p = Path(path)
    if not p.is_file():
        raise UserError(f"File not found: {p.name}")
    fp = require_ffprobe()
    try:
        res = subprocess.run(
            [fp, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(p)],
            capture_output=True,
            text=True,
            timeout=12,
            encoding="utf-8",
            errors="replace",
            **_popen_kwargs(),
        )
    except subprocess.TimeoutExpired:
        raise UserError(f"Timed out inspecting {p.name}.")
    if res.returncode != 0:
        raise UserError(f"Could not read media info from {p.name}.")
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        raise UserError(f"Invalid media metadata returned for {p.name}.")

    raw_streams = data.get("streams") or []
    fmt = data.get("format") or {}
    fmt_name = str(fmt.get("format_name") or "")
    try:
        fmt_dur = float(fmt["duration"]) if fmt.get("duration") is not None else None
    except (TypeError, ValueError):
        fmt_dur = None
    try:
        fmt_br = int(fmt["bit_rate"]) if fmt.get("bit_rate") is not None else None
    except (TypeError, ValueError):
        fmt_br = None

    is_video = any(
        s.get("codec_type") == "video"
        and (s.get("disposition") or {}).get("attached_pic", 0) != 1
        and str(s.get("codec_name", "")).lower() not in ("mjpeg", "png", "webp", "bmp")
        for s in raw_streams
    )

    audio_raw = [s for s in raw_streams if s.get("codec_type") == "audio"]
    specs: list[AudioStreamSpec] = []
    for a_idx, s in enumerate(audio_raw):
        tags = s.get("tags") or {}
        try:
            sr = int(s.get("sample_rate") or 0)
        except (TypeError, ValueError):
            sr = 0
        try:
            ch = int(s.get("channels") or 0)
        except (TypeError, ValueError):
            ch = 0
        try:
            br = int(s["bit_rate"]) if s.get("bit_rate") is not None else None
        except (TypeError, ValueError):
            br = None
        if br is None and not is_video and len(audio_raw) == 1:
            br = fmt_br
        raw_bits = None
        for bk in ("bits_per_raw_sample", "bits_per_sample"):
            try:
                val = int(s.get(bk) or 0)
                if val > 0:
                    raw_bits = val
                    break
            except (TypeError, ValueError):
                pass
        try:
            dur = float(s["duration"]) if s.get("duration") is not None else fmt_dur
        except (TypeError, ValueError):
            dur = fmt_dur
        sf = str(s.get("sample_fmt") or "")
        specs.append(
            AudioStreamSpec(
                index=int(s.get("index", a_idx)),
                audio_index=a_idx,
                codec_name=str(s.get("codec_name") or "unknown").lower(),
                codec_long_name=str(s.get("codec_long_name") or ""),
                profile=str(s.get("profile") or ""),
                sample_rate=sr,
                channels=ch,
                channel_layout=str(s.get("channel_layout") or ""),
                bit_rate=br,
                bit_depth=_infer_bit_depth(sf, raw_bits),
                sample_fmt=sf,
                duration=dur,
                language=str(tags.get("language") or tags.get("LANGUAGE") or ""),
                title=str(tags.get("title") or tags.get("TITLE") or ""),
            )
        )
    return ProbeResult(path=p, is_video=is_video, format_name=fmt_name, duration=fmt_dur, streams=specs)


def _nearest_rate(rate: int, allowed: tuple[int, ...], default: int) -> int:
    if rate <= 0:
        return default
    if rate in allowed:
        return rate
    return min(allowed, key=lambda r: (abs(r - rate), -r))


def _clamp_bitrate(br: int | None, lo: int, hi: int, default: int) -> int:
    if not br or br <= 0:
        return default
    return max(lo, min(hi, br))


def plan_reference(probe: ProbeResult, stream_idx: int = 0) -> ReferencePlan:
    """Build an FFmpeg encoding plan that matches the selected reference audio stream."""
    if not probe.streams:
        raise UserError(f"{probe.path.name} does not contain an audio track.")
    idx = max(0, min(stream_idx, len(probe.streams) - 1))
    s = probe.streams[idx]
    ff = require_ffmpeg()
    encoders = _encoders_for(ff)
    ref_ext = probe.path.suffix.lower()
    sr = s.sample_rate or 48000
    ch = s.channels or 2
    notes: list[str] = []
    c = s.codec_name

    # PCM / WAV / AIFF
    if c.startswith("pcm_"):
        is_aiff = c.endswith("be") or ref_ext in (".aiff", ".aif")
        if is_aiff:
            enc = c if c in encoders else ("pcm_s24be" if (s.bit_depth or 16) >= 24 else "pcm_s16be")
            return ReferencePlan(s, ".aiff", "AIFF", ["-c:a", enc], sr, ch, None)
        enc = c if c in encoders else {8: "pcm_u8", 24: "pcm_s24le", 32: "pcm_s32le"}.get(s.bit_depth or 16, "pcm_s16le")
        return ReferencePlan(s, ".wav", "WAV", ["-c:a", enc], sr, ch, None)

    if c == "flac":
        args = ["-c:a", "flac", "-compression_level", "8"]
        if (s.bit_depth or 16) >= 24 or s.sample_fmt in ("s32", "s32p"):
            args += ["-sample_fmt", "s32"]
            if s.bit_depth == 24:
                args += ["-bits_per_raw_sample", "24"]
        else:
            args += ["-sample_fmt", "s16"]
        return ReferencePlan(s, ".flac", "FLAC", args, sr, ch, None)

    if c == "alac":
        args = ["-c:a", "alac"]
        if (s.bit_depth or 16) >= 24:
            args += ["-sample_fmt", "s32p", "-bits_per_raw_sample", "24"]
        else:
            args += ["-sample_fmt", "s16p"]
        args += ["-movflags", "+faststart"]
        return ReferencePlan(s, ".m4a", "ALAC", args, sr, ch, None)

    if c == "aac":
        out_ext = ".aac" if ref_ext == ".aac" else ".m4a"
        br = _clamp_bitrate(s.bit_rate, 32_000, 512_000, 256_000)
        enc = "libfdk_aac" if "libfdk_aac" in encoders else "aac"
        args = ["-c:a", enc, "-b:a", str(br)]
        if out_ext == ".m4a":
            args += ["-movflags", "+faststart"]
        if enc == "aac" and s.profile and "he" in s.profile.lower():
            notes.append("FFmpeg native AAC encodes as AAC-LC at the same rate & bitrate")
        return ReferencePlan(s, out_ext, "AAC", args, sr, ch, br, note="; ".join(notes))

    if c == "eac3":
        eff_sr = _nearest_rate(sr, (32000, 44100, 48000), 48000)
        eff_ch = min(ch, 6)
        default_br = 640_000 if eff_ch > 2 else 256_000
        br = _clamp_bitrate(s.bit_rate, 32_000, 6_144_000, default_br)
        if eff_sr != sr:
            notes.append(f"Sample rate adjusted {sr}→{eff_sr} Hz for E-AC-3")
        if eff_ch != ch:
            notes.append(f"Channels downmixed {ch}→{eff_ch} (max 5.1 for FFmpeg E-AC-3)")
        return ReferencePlan(s, ".eac3", "EAC3", ["-c:a", "eac3", "-b:a", str(br)], eff_sr, eff_ch, br, note="; ".join(notes))

    if c == "ac3":
        eff_sr = _nearest_rate(sr, (32000, 44100, 48000), 48000)
        eff_ch = min(ch, 6)
        default_br = 448_000 if eff_ch > 2 else 192_000
        br = _clamp_bitrate(s.bit_rate, 32_000, 640_000, default_br)
        if eff_sr != sr:
            notes.append(f"Sample rate adjusted {sr}→{eff_sr} Hz for AC-3")
        if eff_ch != ch:
            notes.append(f"Channels downmixed {ch}→{eff_ch} for AC-3")
        return ReferencePlan(s, ".ac3", "AC3", ["-c:a", "ac3", "-b:a", str(br)], eff_sr, eff_ch, br, note="; ".join(notes))

    if c == "mp3" and "libmp3lame" in encoders:
        eff_sr = _nearest_rate(sr, (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000), 44100)
        eff_ch = min(ch, 2)
        br = _clamp_bitrate(s.bit_rate, 32_000, 320_000, 320_000)
        if eff_ch != ch:
            notes.append(f"Channels downmixed {ch}→2 for MP3")
        return ReferencePlan(s, ".mp3", "MP3", ["-c:a", "libmp3lame", "-b:a", str(br), "-compression_level", "0"], eff_sr, eff_ch, br, note="; ".join(notes))

    if c == "opus" and "libopus" in encoders:
        eff_sr = _nearest_rate(sr, (8000, 12000, 16000, 24000, 48000), 48000)
        br = _clamp_bitrate(s.bit_rate, 16_000, 510_000, 192_000)
        if eff_sr != sr:
            notes.append(f"Opus resampled {sr}→{eff_sr} Hz")
        return ReferencePlan(s, ".opus", "OPUS", ["-c:a", "libopus", "-b:a", str(br)], eff_sr, ch, br, note="; ".join(notes))

    if c == "vorbis" and "libvorbis" in encoders:
        br = _clamp_bitrate(s.bit_rate, 48_000, 500_000, 192_000)
        return ReferencePlan(s, ".ogg", "OGG", ["-c:a", "libvorbis", "-b:a", str(br)], sr, ch, br)

    # Decode-only / uncommon reference codecs (e.g. DTS, TrueHD, WMA) -> lossless FLAC fallback
    notes.append(f"{c.upper()} has no native encoder; preserving parameters in lossless FLAC")
    args = ["-c:a", "flac", "-compression_level", "8"]
    if (s.bit_depth or 16) >= 24:
        args += ["-sample_fmt", "s32"]
        if s.bit_depth == 24:
            args += ["-bits_per_raw_sample", "24"]
    return ReferencePlan(s, ".flac", "FLAC", args, sr, ch, None, note="; ".join(notes), fallback_used=True)


def _run_ffmpeg(cmd: list[str], out: Path, duration: float | None,
                progress_cb: ProgressCB | None = None) -> Path:
    tmp = out.with_name(f".~{out.stem}.part{out.suffix}")
    full_cmd = cmd + ["-progress", "pipe:1", "-nostats", str(tmp)]
    last_emit = 0.0
    stderr_lines: list[str] = []

    try:
        proc = subprocess.Popen(
            full_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **_popen_kwargs(),
        )
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.strip()
            if line.startswith("out_time_us=") and duration and duration > 0 and progress_cb:
                try:
                    us = int(line.split("=", 1)[1])
                    frac = max(0.0, min(0.99, (us / 1_000_000.0) / duration))
                    now = time.monotonic()
                    if now - last_emit >= 0.08:
                        last_emit = now
                        progress_cb(frac, f"{int(frac * 100)}%")
                except ValueError:
                    pass
            elif line == "progress=end" and progress_cb:
                progress_cb(1.0, "Finalizing…")
        if proc.stderr:
            stderr_lines = proc.stderr.read().splitlines()
        rc = proc.wait()
        if rc != 0:
            tail = " ".join(l.strip() for l in stderr_lines[-4:] if l.strip())
            raise UserError(f"FFmpeg failed: {tail or f'exit code {rc}'}")
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise UserError("FFmpeg produced an empty output file.")
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _pcm_codec(s: AudioStreamSpec, big_endian: bool) -> str:
    """PCM encoder that keeps the source's exact sample format (incl. float)."""
    end = "be" if big_endian else "le"
    c = s.codec_name
    if c.startswith("pcm_") and c.endswith(end) and c not in ("pcm_s8", "pcm_u8"):
        return c
    if c.startswith("pcm_f"):
        return f"pcm_f64{end}" if "64" in c else f"pcm_f32{end}"
    depth = s.bit_depth or 16
    if s.codec_name in _LOSSLESS_CODECS or s.codec_name.startswith("pcm_"):
        return {24: f"pcm_s24{end}", 32: f"pcm_s32{end}"}.get(depth, f"pcm_s16{end}")
    # decoded lossy audio: 24-bit keeps everything the decoder produced
    return f"pcm_s24{end}"


def _int_depth_args(s: AudioStreamSpec, codec: str) -> list[str]:
    """Sample-format args for FLAC/ALAC that keep the source's real bit depth."""
    planar = "p" if codec == "alac" else ""
    lossless_src = _is_lossless(s.codec_name) and not s.codec_name.startswith("pcm_f")
    depth = (s.bit_depth or 16) if lossless_src else 24
    if depth <= 16:
        return ["-sample_fmt", f"s16{planar}"]
    args = ["-sample_fmt", f"s32{planar}"]
    if depth <= 24:
        args += ["-bits_per_raw_sample", "24"]
    return args


def convert_audio(src: str | Path, target: str, progress_cb: ProgressCB | None = None) -> list[Path]:
    """Convert an audio file to one of AUDIO_TARGETS.

    Lossless targets keep the source's sample rate, channels and bit depth bit-for-bit.
    When the source already has the target codec and parameters, the stream is copied
    without re-encoding. Lossy targets use the highest-quality settings of each encoder.
    """
    src_p = Path(src)
    target = target.upper()
    ff = require_ffmpeg()
    encoders = _encoders_for(ff)
    probe = probe_audio(src_p)
    if not probe.streams:
        raise UserError(f"{src_p.name} contains no audio stream.")
    s = probe.streams[0]
    sr = s.sample_rate or 48000
    ch = s.channels or 2
    aac_enc = "libfdk_aac" if "libfdk_aac" in encoders else "aac"
    aac_args = ["-c:a", "libfdk_aac", "-vbr", "5"] if aac_enc == "libfdk_aac" else ["-c:a", "aac", "-b:a", "320k"]
    opus_br = f"{min(510, max(256, 128 * ch))}k"

    specs: dict[str, tuple[str, list[str], int | None, int | None]] = {
        "WAV": (".wav", ["-c:a", _pcm_codec(s, False)], None, None),
        "FLAC": (".flac", ["-c:a", "flac", "-compression_level", "8"] + _int_depth_args(s, "flac"), None, None),
        "AAC": (".m4a", aac_args + ["-movflags", "+faststart"], None, None),
        "EAC3": (".eac3", ["-c:a", "eac3", "-b:a", "1024k" if ch > 2 else "640k"], _nearest_rate(sr, (32000, 44100, 48000), 48000), min(ch, 6)),
        "MP3": (".mp3", ["-c:a", "libmp3lame", "-b:a", "320k", "-compression_level", "0"], _nearest_rate(sr, (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000), 44100), min(ch, 2)),
        "OPUS": (".opus", ["-c:a", "libopus", "-b:a", opus_br, "-vbr", "on", "-compression_level", "10"], _nearest_rate(sr, (8000, 12000, 16000, 24000, 48000), 48000), None),
        "OGG": (".ogg", ["-c:a", "libvorbis", "-q:a", "10"], None, None),
        "AC3": (".ac3", ["-c:a", "ac3", "-b:a", "640k"], _nearest_rate(sr, (32000, 44100, 48000), 48000), min(ch, 6)),
        "ALAC": (".m4a", ["-c:a", "alac"] + _int_depth_args(s, "alac") + ["-movflags", "+faststart"], None, None),
        "AIFF": (".aiff", ["-c:a", _pcm_codec(s, True)], None, None),
    }
    if target not in specs:
        raise UserError(f"Unsupported audio target: {target}")

    ext, args, eff_sr, eff_ch = specs[target]
    codec = args[1] if len(args) > 1 else ""
    if codec and encoders and codec not in encoders:
        raise UserError(f"Your FFmpeg build lacks the '{codec}' encoder required for {target}.")

    out = sibling(src_p, ext=ext)
    cmd = [ff, "-hide_banner", "-y", "-i", str(src_p), "-vn", "-sn", "-dn", "-map", "0:a:0", "-map_metadata", "0"]
    if _can_copy(s, _ENCODER_CODEC.get(codec, codec), eff_sr, eff_ch):
        cmd += ["-c:a", "copy"]
        if ext == ".m4a":
            cmd += ["-movflags", "+faststart"]
    else:
        cmd += args + _quality_opts(ff)
        if eff_sr:
            cmd += ["-ar", str(eff_sr)]
        if eff_ch:
            cmd += ["-ac", str(eff_ch)]
    return [_run_ffmpeg(cmd, out, probe.duration or s.duration, progress_cb)]


def convert_by_reference(
    srcs: list[str | Path],
    ref_probe: ProbeResult,
    stream_idx: int = 0,
    progress_cb: ProgressCB | None = None,
) -> list[Path]:
    """Convert one or more audio files to match the reference stream's format & settings."""
    ff = require_ffmpeg()
    plan = plan_reference(ref_probe, stream_idx)
    total = max(1, len(srcs))
    outs: list[Path] = []
    for idx, src in enumerate(srcs):
        src_p = Path(src)
        src_probe = probe_audio(src_p)
        if not src_probe.streams:
            raise UserError(f"{src_p.name} contains no audio stream.")
        dur = src_probe.duration or src_probe.streams[0].duration
        suffix_label = "Ref" if src_p.suffix.lower() == plan.out_ext else ""
        out = sibling(src_p, suffix_label, ext=plan.out_ext)

        def sub_cb(frac: float, txt: str, i=idx):
            if progress_cb:
                overall = (i + frac) / total
                progress_cb(overall, f"{int(overall * 100)}%" if total == 1 else f"{i + 1}/{total} · {int(overall * 100)}%")

        cmd = [
            ff, "-hide_banner", "-y", "-i", str(src_p),
            "-vn", "-sn", "-dn", "-map", "0:a:0", "-map_metadata", "0",
        ]
        enc = plan.codec_args[1] if len(plan.codec_args) > 1 else ""
        if _can_copy(src_probe.streams[0], _ENCODER_CODEC.get(enc, enc), plan.sample_rate, plan.channels, plan.bit_rate):
            cmd += ["-c:a", "copy"]
        else:
            cmd += [*plan.codec_args, *_quality_opts(ff),
                    "-ar", str(plan.sample_rate), "-ac", str(plan.channels)]
        outs.append(_run_ffmpeg(cmd, out, dur, sub_cb))
    return outs
