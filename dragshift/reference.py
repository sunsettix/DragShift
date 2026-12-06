"""Always-on-top Reference Matcher window: drop a video or audio file to inspect its
audio format & parameters, then convert the target audio file(s) to match."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QDir, QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QPushButton, QVBoxLayout)

from . import audio
from .tools import ToolWindow, section
from .util import AUDIO_EXTS, VIDEO_EXTS, UserError, keep, release, resolve_shortcuts

REF_EXTS = AUDIO_EXTS | VIDEO_EXTS


class _ProbeSig(QObject):
    done = Signal(int, object)    # serial, ProbeResult
    failed = Signal(int, str)     # serial, error message


class _ProbeWorker(QRunnable):
    def __init__(self, serial: int, path: Path):
        super().__init__()
        self.serial = serial
        self.path = path
        self.sig = _ProbeSig()

    def run(self):
        try:
            res = audio.probe_audio(self.path)
            if not res.streams:
                raise UserError(f"{self.path.name} does not contain an audio track.")
            try:
                self.sig.done.emit(self.serial, res)
            except RuntimeError:
                pass
        except UserError as e:
            try:
                self.sig.failed.emit(self.serial, str(e))
            except RuntimeError:
                pass
        except Exception as e:  # noqa: BLE001
            try:
                self.sig.failed.emit(self.serial, str(e) or e.__class__.__name__)
            except RuntimeError:
                pass


class _ReferenceDropZone(QFrame):
    file_dropped = Signal(str)
    browse_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("refDrop")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(112)
        self._hover = False
        self._apply_style()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignCenter)

        self.icon_lbl = QLabel("◎")
        self.icon_lbl.setAlignment(Qt.AlignCenter)
        self.icon_lbl.setStyleSheet("font-size: 22pt; color: #5ac8ff; background: transparent;")
        lay.addWidget(self.icon_lbl)

        self.main_lbl = QLabel("Drop a reference video or audio file here")
        self.main_lbl.setAlignment(Qt.AlignCenter)
        self.main_lbl.setStyleSheet("font-size: 10.5pt; font-weight: 600; background: transparent;")
        lay.addWidget(self.main_lbl)

        self.sub_lbl = QLabel("MP4, MKV, MOV, WAV, FLAC, AAC, EAC3, MP3…  ·  or click to browse")
        self.sub_lbl.setObjectName("dim")
        self.sub_lbl.setAlignment(Qt.AlignCenter)
        self.sub_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self.sub_lbl)

    def _apply_style(self):
        if self._hover:
            self.setStyleSheet(
                "QFrame#refDrop { background: rgba(90, 200, 255, 0.16); "
                "border: 1.5px dashed rgba(90, 200, 255, 0.92); border-radius: 14px; }"
            )
        else:
            self.setStyleSheet(
                "QFrame#refDrop { background: rgba(255, 255, 255, 0.06); "
                "border: 1.5px dashed rgba(255, 255, 255, 0.30); border-radius: 14px; }"
                "QFrame#refDrop:hover { background: rgba(255, 255, 255, 0.10); "
                "border-color: rgba(255, 255, 255, 0.55); }"
            )

    @staticmethod
    def _first_media(md) -> str | None:
        if not md.hasUrls():
            return None
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and u.toLocalFile()]
        if not paths:
            return None
        for p in resolve_shortcuts(paths):
            if Path(p).suffix.lower() in REF_EXTS and Path(p).is_file():
                return p
        return None

    def dragEnterEvent(self, e):
        if self._first_media(e.mimeData()):
            self._hover = True
            self._apply_style()
            e.setDropAction(Qt.CopyAction)
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if self._first_media(e.mimeData()):
            e.setDropAction(Qt.CopyAction)
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragLeaveEvent(self, e):
        self._hover = False
        self._apply_style()

    def dropEvent(self, e):
        self._hover = False
        self._apply_style()
        p = self._first_media(e.mimeData())
        if p:
            e.setDropAction(Qt.CopyAction)
            e.acceptProposedAction()
            self.file_dropped.emit(p)
        else:
            e.ignore()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.browse_clicked.emit()


class ReferenceWindow(ToolWindow):
    tool_name = "Reference"

    def __init__(self, paths, notify: Callable[..., None]):
        super().__init__("Reference Match", paths, notify, size=(540, 530),
                         always_on_top=True, pinnable=True)
        self._probe_serial = 0
        self._src_serial = 0
        self.ref_probe: audio.ProbeResult | None = None
        self.ref_plan: audio.ReferencePlan | None = None

        self.src_specs_lbl = QLabel("Inspecting source audio…")
        self.src_specs_lbl.setObjectName("dim")
        self.body.addWidget(self.src_specs_lbl)

        self.drop_zone = _ReferenceDropZone()
        self.drop_zone.file_dropped.connect(self.load_reference)
        self.drop_zone.browse_clicked.connect(self._browse_reference)
        self.body.addWidget(self.drop_zone)

        # Detected reference parameters card
        self.card = QFrame()
        self.card.setObjectName("card")
        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(14, 12, 14, 12)
        card_lay.setSpacing(8)

        head_row = QHBoxLayout()
        head_row.addWidget(section("Reference Parameters"))
        head_row.addStretch(1)
        self.type_badge = QLabel("")
        self.type_badge.setFixedHeight(22)
        self.type_badge.setAlignment(Qt.AlignCenter)
        self.type_badge.setStyleSheet(
            "background: rgba(90, 200, 255, 0.20); border: 1px solid rgba(90, 200, 255, 0.45); "
            "border-radius: 11px; padding: 0px 10px; font-size: 8.5pt; font-weight: 600;"
        )
        self.type_badge.setVisible(False)
        head_row.addWidget(self.type_badge)
        card_lay.addLayout(head_row)

        self.ref_name_lbl = QLabel("No reference file loaded yet")
        self.ref_name_lbl.setStyleSheet("font-weight: 600;")
        self.ref_name_lbl.setWordWrap(True)
        card_lay.addWidget(self.ref_name_lbl)

        self.track_row = QHBoxLayout()
        self.track_lbl = QLabel("Audio track")
        self.track_lbl.setObjectName("dim")
        self.track_combo = QComboBox()
        self.track_combo.currentIndexChanged.connect(self._on_track_changed)
        self.track_row.addWidget(self.track_lbl)
        self.track_row.addWidget(self.track_combo, 1)
        self.track_lbl.setVisible(False)
        self.track_combo.setVisible(False)
        card_lay.addLayout(self.track_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        self._fields: dict[str, QLabel] = {}
        rows = [
            ("output", "Output format"),
            ("codec", "Codec"),
            ("rate", "Sample rate"),
            ("channels", "Channels"),
            ("quality", "Bitrate / Depth"),
        ]
        for r, (key, title) in enumerate(rows):
            k_lbl = QLabel(title)
            k_lbl.setObjectName("dim")
            v_lbl = QLabel("—")
            v_lbl.setStyleSheet("font-weight: 600;")
            grid.addWidget(k_lbl, r, 0)
            grid.addWidget(v_lbl, r, 1)
            self._fields[key] = v_lbl
        grid.setColumnStretch(1, 1)
        card_lay.addLayout(grid)

        self.note_lbl = QLabel("")
        self.note_lbl.setObjectName("warn")
        self.note_lbl.setWordWrap(True)
        self.note_lbl.setVisible(False)
        card_lay.addWidget(self.note_lbl)

        self.body.addWidget(self.card, 1)

        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_reference)
        foot = self.footer("Convert", self._on_convert, extra_buttons=[browse_btn])
        self.primary_btn.setEnabled(False)
        self.body.addLayout(foot)

        self._probe_source_async()

    def _probe_source_async(self):
        self._src_serial += 1
        w = _ProbeWorker(self._src_serial, self.path)
        w.sig.done.connect(lambda ser, res, job=w: (release(job), self._on_source_probed(ser, res)))
        w.sig.failed.connect(lambda ser, msg, job=w: (release(job), self._on_source_failed(ser, msg)))
        QThreadPool.globalInstance().start(keep(w))

    def _on_source_probed(self, serial: int, res: audio.ProbeResult):
        if serial != self._src_serial or not res.streams:
            return
        prefix = "First file: " if len(self.paths) > 1 else "Source: "
        self.src_specs_lbl.setText(f"{prefix}{res.streams[0].compact_summary}")

    def _on_source_failed(self, serial: int, msg: str):
        if serial != self._src_serial:
            return
        self.src_specs_lbl.setText(f"Source info unavailable ({msg})")

    def _browse_reference(self):
        exts = " ".join(f"*{e}" for e in sorted(REF_EXTS))
        p, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Reference Video or Audio",
            str(self.path.parent if self.path.parent.exists() else QDir.homePath()),
            f"Media files ({exts});;All files (*.*)",
        )
        if p:
            self.load_reference(p)

    def load_reference(self, path: str | Path):
        p = Path(path)
        self._probe_serial += 1
        self.ref_probe = None
        self.ref_plan = None
        self.primary_btn.setEnabled(False)
        self.type_badge.setVisible(False)
        self.track_lbl.setVisible(False)
        self.track_combo.setVisible(False)
        self.note_lbl.setVisible(False)
        self.ref_name_lbl.setText(f"Inspecting {p.name}…")
        for lbl in self._fields.values():
            lbl.setText("…")

        w = _ProbeWorker(self._probe_serial, p)
        w.sig.done.connect(lambda ser, res, job=w: (release(job), self._on_ref_probed(ser, res)))
        w.sig.failed.connect(lambda ser, msg, job=w: (release(job), self._on_ref_failed(ser, msg)))
        QThreadPool.globalInstance().start(keep(w))

    def _on_ref_probed(self, serial: int, res: audio.ProbeResult):
        if serial != self._probe_serial:
            return
        self.ref_probe = res
        self.ref_name_lbl.setText(res.path.name)
        self.type_badge.setText("VIDEO" if res.is_video else "AUDIO")
        self.type_badge.setVisible(True)

        self.track_combo.blockSignals(True)
        self.track_combo.clear()
        for s in res.streams:
            self.track_combo.addItem(s.track_label, s.audio_index)
        self.track_combo.blockSignals(False)
        multi = len(res.streams) > 1
        self.track_lbl.setVisible(multi)
        self.track_combo.setVisible(multi)

        self._apply_stream(0)

    def _on_ref_failed(self, serial: int, msg: str):
        if serial != self._probe_serial:
            return
        self.ref_probe = None
        self.ref_plan = None
        self.primary_btn.setEnabled(False)
        self.ref_name_lbl.setText("Could not load reference")
        for lbl in self._fields.values():
            lbl.setText("—")
        self.note_lbl.setText(msg)
        self.note_lbl.setVisible(True)

    def _on_track_changed(self, idx: int):
        if self.ref_probe is not None and idx >= 0:
            self._apply_stream(idx)

    def _apply_stream(self, idx: int):
        if self.ref_probe is None:
            return
        try:
            plan = audio.plan_reference(self.ref_probe, idx)
        except UserError as e:
            self.ref_plan = None
            self.primary_btn.setEnabled(False)
            self.note_lbl.setText(str(e))
            self.note_lbl.setVisible(True)
            return
        self.ref_plan = plan
        s = plan.stream
        self._fields["output"].setText(f"{plan.target_label} ({plan.out_ext})")
        self._fields["codec"].setText(s.display_codec)
        sr_hz = f"{plan.sample_rate:,} Hz".replace(",", " ")
        self._fields["rate"].setText(sr_hz)
        self._fields["channels"].setText(
            f"{plan.channels} ch" if plan.channels != s.channels else s.display_channels
        )
        if plan.bit_rate:
            self._fields["quality"].setText(f"{round(plan.bit_rate / 1000)} kbps")
        else:
            self._fields["quality"].setText(s.display_quality)

        if plan.note:
            self.note_lbl.setText(plan.note)
            self.note_lbl.setVisible(True)
        else:
            self.note_lbl.setVisible(False)
        self.drop_zone.main_lbl.setText(f"Reference: {self.ref_probe.path.name}")
        self.drop_zone.sub_lbl.setText("Drop another video or audio file to replace")
        self.primary_btn.setEnabled(True)

    def _on_convert(self):
        if self.ref_probe is None or self.ref_plan is None:
            return
        probe = self.ref_probe
        stream_idx = max(0, self.track_combo.currentIndex()) if self.track_combo.isVisible() else 0
        plan = self.ref_plan
        srcs = list(self.paths)
        ref_name = probe.path.name
        working = f"Matching {plan.target_label} ({ref_name})…"
        self.run(
            lambda progress_cb=None: audio.convert_by_reference(
                srcs, probe, stream_idx=stream_idx, progress_cb=progress_cb
            ),
            working,
            extra=f"ref: {ref_name}",
        )
