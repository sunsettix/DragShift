# DragShift Audio Edition

Convert audio, video-matched audio, images, PDFs, Word documents, and text files with a liquid-glass radial menu. Start dragging any file, press **Shift**, and drop it on a slice.

Built on top of [llamaboi55/DragShift](https://github.com/llamaboi55/DragShift) with a full **FFmpeg audio pipeline**, **Always-On-Top Reference Matching**, live progress notifications, and drag-and-drop stability fixes.

![DragShift Audio Edition — Radial Menu, Reference Match Window, and Progress Toasts](docs/preview.png)

## What's New for Audio

- **12 o'clock `Reference` Slice**: Drag any audio file, press **Shift**, and drop it on **Reference** at the top of the wheel.
- **Always-On-Top `Reference Match` Window**: Opens pinned above other windows in DragShift's liquid-glass style. Drop any **video or audio** file into it to inspect its audio stream(s) — **codec**, **sample rate (Hz)**, **channels**, and **bitrate / bit depth** (with multi-track selection for `.mkv` / `.mp4`) — then click **Convert** to transcode your audio file(s) to match.
- **10 Audio Output Formats**: Direct conversions to **WAV**, **FLAC**, **AAC (`.m4a`)**, **E-AC-3 (`.eac3`)**, **MP3**, **OPUS**, **OGG**, **AC3**, **ALAC (`.m4a`)**, and **AIFF**.
- **Live Progress Notifications**: Audio jobs stream real-time FFmpeg progress bars and percentage badges directly in the liquid-glass toast cards, with **Open**, **Show in folder**, and **Undo**.
- **FFmpeg Path & Status in Settings**: Auto-detects `ffmpeg` / `ffprobe` from bundled `bin/`, `PATH`, or common Windows locations, or lets you pick a custom executable in **Settings…**.

<p align="center">
  <img src="docs/audio-wheel.png" alt="Audio radial menu with Reference at 12 o'clock" width="44%">
  &nbsp;&nbsp;
  <img src="docs/reference-window.png" alt="Always-on-top Reference Match window" width="48%">
</p>

<p align="center">
  <img src="docs/toasts-audio.png" alt="Live FFmpeg progress bar and completed conversion toast" width="44%">
  &nbsp;&nbsp;
  <img src="docs/settings-ffmpeg.png" alt="Settings window with FFmpeg detection" width="48%">
</p>

## Supported Files & Tools

| File Type | Convert To | Built-in Tools |
|---|---|---|
| **Audio** (`WAV`, `FLAC`, `AAC`, `M4A`, `EAC3`, `EC3`, `MP3`, `OPUS`, `OGG`, `AC3`, `ALAC`, `AIFF`, `WMA`, `MKA`, `DTS`…) | `WAV`, `FLAC`, `AAC`, `EAC3`, `MP3`, `OPUS`, `OGG`, `AC3`, `ALAC`, `AIFF` | **Reference Match** (12 o'clock slice — match any dropped video or audio file's codec, sample rate, channels, and bitrate/bit depth) |
| **Images** (`JPG`, `PNG`, `WEBP`, `HEIC`, `AVIF`, `TIFF`, `BMP`, `GIF`, `ICO`) | Any of those, or `PDF` (multiple images combine into one PDF) | **Compress** (quality or target KB) · **Resize** · **Crop** · **Edit** · **Annotate** · **Redact** · **Add BG** · **Metadata** (EXIF & GPS strip) |
| **PDF** | `JPG` / `PNG` (one per page), `DOCX`, `TXT` | **Compress** · **Split** · **Rotate** · **Merge** · **Protect** (AES-256) · **Extract images** · **Metadata** |
| **Word (`.docx`)** | `PDF`, `TXT` | — |
| **Text (`.txt`, `.md`, `.csv`…)** | `PDF`, `DOCX` | — |

## Download (Windows)

From the [latest release](../../releases/latest):

- **`DragShift-Setup.exe`** *(recommended)* — per-user Windows installer (no admin rights required). Adds Start menu shortcut, optional auto-start, Explorer right-click **DragShift…**, and **Send to → DragShift**.
- **`DragShift.exe`** — standalone portable executable.

> **Audio Requirement (FFmpeg):** Audio probing and conversion require `ffmpeg` and `ffprobe` installed in your system `PATH` (for example via `winget install Gyan.FFmpeg`) or selected in **Settings → FFmpeg path**.

## How to Use

1. Start dragging any file in File Explorer (or on the Desktop).
2. Press **Shift** (or your configured trigger key in Settings). The liquid-glass wheel pops up under your cursor.
3. Drop onto a format slice (such as **FLAC**, **AAC**, or **EAC3**), or drop an audio file onto **Reference** at the top of the wheel.
4. In the **Reference Match** window, drop any reference video or audio file, verify the detected parameters, and click **Convert**.
5. Output files are saved next to the original (or into a `DragShift` subfolder if configured in Settings) — originals are never modified.

## Run & Build from Source

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt pytest
python -m dragshift
```

Run the automated test suite and self-test:

```powershell
python -m pytest -q
python -m dragshift --selftest
```

Build the portable `.exe` and Windows installer (`Inno Setup 6` or `7` required for `Setup.exe`):

```powershell
pip install pyinstaller
pyinstaller DragShift.spec --noconfirm
$env:ONEFILE = "1"; pyinstaller DragShift.spec --noconfirm
& "C:\Program Files\Inno Setup 7\ISCC.exe" installer\DragShift.iss
```

## License

[MIT](LICENSE) — based on [DragShift](https://github.com/llamaboi55/DragShift).
