"""Tests for audio conversions, reference-matching, radial menu ordering, and ReferenceWindow."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from dragshift import audio, convert, report
from dragshift.app import DragShiftApp
from dragshift.reference import ReferenceWindow
from dragshift.util import CONFIG, category

HAVE_FFMPEG = bool(audio.find_binary("ffmpeg") and audio.find_binary("ffprobe"))


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


def _run_ff(args: list[str]):
    ff = audio.require_ffmpeg()
    subprocess.run([ff, "-hide_banner", "-y", *args], check=True, capture_output=True)


@pytest.fixture
def sample_wav(tmp_path: Path) -> Path:
    p = tmp_path / "Sample.wav"
    _run_ff([
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=0.4",
        "-ac", "2", "-c:a", "pcm_s16le", str(p),
    ])
    return p


@pytest.fixture
def ref_mp4_aac(tmp_path: Path) -> Path:
    p = tmp_path / "RefVideo.mp4"
    _run_ff([
        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.4",
        "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=0.4",
        "-ac", "2", "-c:v", "libx264", "-t", "0.4",
        "-c:a", "aac", "-b:a", "192k", str(p),
    ])
    return p


@pytest.fixture
def ref_mkv_eac3_multi(tmp_path: Path) -> Path:
    p = tmp_path / "MultiTrack.mkv"
    _run_ff([
        "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.4",
        "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=0.4",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=0.4",
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0",
        "-c:v", "libx264",
        "-c:a:0", "aac", "-ac:a:0", "2", "-b:a:0", "128k",
        "-c:a:1", "eac3", "-ac:a:1", "6", "-b:a:1", "448k",
        str(p),
    ])
    return p


@pytest.fixture
def ref_flac_24(tmp_path: Path) -> Path:
    p = tmp_path / "HiRes.flac"
    _run_ff([
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=96000:duration=0.3",
        "-ac", "2", "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
        str(p),
    ])
    return p


def test_audio_category_and_targets():
    assert category("song.wav") == "audio"
    assert category("movie_track.EAC3") == "audio"
    assert category("clip.mp4") is None
    targets = convert.targets_for("audio", ".wav")
    assert "FLAC" in targets and "AAC" in targets and "EAC3" in targets
    assert "WAV" not in targets
    assert "EAC3" not in convert.targets_for("audio", ".ec3")


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
@pytest.mark.parametrize("target,expected_ext,expected_codec", [
    ("FLAC", ".flac", "flac"),
    ("AAC", ".m4a", "aac"),
    ("EAC3", ".eac3", "eac3"),
    ("MP3", ".mp3", "mp3"),
    ("OPUS", ".opus", "opus"),
    ("OGG", ".ogg", "vorbis"),
    ("AC3", ".ac3", "ac3"),
    ("ALAC", ".m4a", "alac"),
    ("AIFF", ".aiff", "pcm_s16be"),
])
def test_audio_conversions(sample_wav: Path, target: str, expected_ext: str, expected_codec: str):
    ticks: list[float] = []
    outs = convert.convert(sample_wav, "audio", target, progress_cb=lambda f, _: ticks.append(f))
    assert len(outs) == 1
    out = outs[0]
    assert out.exists() and out.stat().st_size > 0
    assert out.suffix.lower() == expected_ext
    probed = audio.probe_audio(out)
    assert probed.streams and probed.streams[0].codec_name == expected_codec
    assert ticks, "expected FFmpeg progress callbacks"


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_wav_conversion_from_flac(ref_flac_24: Path):
    outs = convert.convert(ref_flac_24, "audio", "WAV")
    out = outs[0]
    assert out.suffix == ".wav"
    probed = audio.probe_audio(out)
    assert probed.streams[0].codec_name == "pcm_s24le"
    assert probed.streams[0].sample_rate == 96000


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_reference_from_video_aac(sample_wav: Path, ref_mp4_aac: Path):
    ref = audio.probe_audio(ref_mp4_aac)
    assert ref.is_video is True
    assert ref.streams[0].codec_name == "aac"
    assert ref.streams[0].sample_rate == 48000

    outs = audio.convert_by_reference([sample_wav], ref)
    assert len(outs) == 1
    out = outs[0]
    assert out.suffix == ".m4a"
    probed = audio.probe_audio(out)
    assert probed.is_video is False
    assert probed.streams[0].codec_name == "aac"
    assert probed.streams[0].sample_rate == 48000
    assert probed.streams[0].channels == 2


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_reference_from_multitrack_mkv_eac3(sample_wav: Path, ref_mkv_eac3_multi: Path):
    ref = audio.probe_audio(ref_mkv_eac3_multi)
    assert ref.is_video is True
    assert len(ref.streams) == 2
    assert ref.streams[1].codec_name == "eac3"
    assert ref.streams[1].channels == 6

    outs = audio.convert_by_reference([sample_wav], ref, stream_idx=1)
    out = outs[0]
    assert out.suffix == ".eac3"
    probed = audio.probe_audio(out)
    assert probed.streams[0].codec_name == "eac3"
    assert probed.streams[0].sample_rate == 48000
    assert probed.streams[0].channels == 6


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_reference_from_hires_flac(sample_wav: Path, ref_flac_24: Path):
    ref = audio.probe_audio(ref_flac_24)
    outs = audio.convert_by_reference([sample_wav], ref)
    out = outs[0]
    assert out.suffix == ".flac"
    probed = audio.probe_audio(out)
    assert probed.streams[0].codec_name == "flac"
    assert probed.streams[0].sample_rate == 96000
    assert probed.streams[0].bit_depth == 24


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_report_summaries_for_audio(sample_wav: Path, ref_mp4_aac: Path):
    aac_out = convert.convert(sample_wav, "audio", "AAC")[0]
    r1 = report.summarize("convert:AAC", [sample_wav], [aac_out])
    assert r1.title == "WAV → AAC"
    assert "44.1 kHz" in r1.detail

    ref = audio.probe_audio(ref_mp4_aac)
    ref_out = audio.convert_by_reference([sample_wav], ref)[0]
    r2 = report.summarize("tool:Reference", [sample_wav], [ref_out], extra=f"ref: {ref_mp4_aac.name}")
    assert "(Ref)" in r2.title
    assert ref_mp4_aac.name in r2.detail


def test_audio_wheel_puts_reference_at_top(qapp, tmp_path: Path):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"")
    rings = DragShiftApp.build_rings(None, [str(wav)])
    assert "Convert" in rings
    items = rings["Convert"]
    assert items[0].label == "Reference"
    assert items[0].key == "tool:Reference"
    labels = [it.label for it in items[1:]]
    assert labels[:3] == ["FLAC", "AAC", "EAC3"]


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_reference_window_always_on_top_and_probe(qapp, sample_wav: Path, ref_mp4_aac: Path):
    w = ReferenceWindow([str(sample_wav)], lambda *a, **k: None)
    try:
        assert bool(w.windowFlags() & Qt.WindowStaysOnTopHint)
        assert w.primary_btn is not None and not w.primary_btn.isEnabled()
        res = audio.probe_audio(ref_mp4_aac)
        w._on_ref_probed(w._probe_serial, res)
        assert w.primary_btn.isEnabled()
        assert "AAC" in w._fields["codec"].text()
        assert "48 000 Hz" in w._fields["rate"].text()
        assert w.type_badge.text() == "VIDEO"
    finally:
        w.close()


def test_ffmpeg_custom_path_lookup(tmp_path: Path):
    old = CONFIG.get("ffmpeg_path", "")
    try:
        CONFIG["ffmpeg_path"] = str(tmp_path / "missing_ffmpeg.exe")
        # Should still fall back to PATH if custom path doesn't exist
        assert audio.find_binary("ffmpeg") is not None or not HAVE_FFMPEG
    finally:
        CONFIG["ffmpeg_path"] = old


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_lossless_roundtrip_is_bit_exact(ref_flac_24: Path):
    wav = convert.convert(ref_flac_24, "audio", "WAV")[0]
    back = convert.convert(wav, "audio", "FLAC")[0]
    p = audio.probe_audio(back).streams[0]
    assert p.sample_rate == 96000 and p.bit_depth == 24

    def md5(f: Path) -> str:
        r = subprocess.run([audio.require_ffmpeg(), "-v", "quiet", "-i", str(f), "-map", "0:a",
                            "-f", "md5", "-"], capture_output=True, text=True)
        return r.stdout.strip()

    assert md5(ref_flac_24) == md5(wav) == md5(back)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg/FFprobe not installed")
def test_same_codec_is_stream_copied(ref_mp4_aac: Path):
    out = convert.convert(ref_mp4_aac, "audio", "AAC")[0]

    def pkt_md5(f: Path) -> str:
        r = subprocess.run([audio.require_ffmpeg(), "-v", "quiet", "-i", str(f), "-map", "0:a",
                            "-c", "copy", "-f", "md5", "-"], capture_output=True, text=True)
        return r.stdout.strip()

    assert pkt_md5(out) == pkt_md5(ref_mp4_aac)
