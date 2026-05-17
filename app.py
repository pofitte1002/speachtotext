from __future__ import annotations

import io
import json
import queue
import sqlite3
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
from PySide6.QtCore import QEvent, QObject, QThread, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)


APP_DATA_DIR = Path("app_data")
DB_PATH = APP_DATA_DIR / "recordings.db"
SAMPLE_RATE = 16000
CHANNELS = 1
CHUNK_SECONDS = 5


@dataclass
class Recording:
    id: int
    title: str
    created_at: str
    transcript: str
    audio: bytes


class RecordingStore:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        APP_DATA_DIR.mkdir(exist_ok=True)
        self._db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recordings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    transcript TEXT NOT NULL,
                    audio BLOB NOT NULL
                )
                """
            )

    def add(self, title: str, transcript: str, audio: bytes) -> int:
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO recordings (title, created_at, transcript, audio)
                VALUES (?, ?, ?, ?)
                """,
                (title, created_at, transcript, audio),
            )
            return int(cursor.lastrowid)

    def list_all(self) -> list[Recording]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, created_at, transcript, audio
                FROM recordings
                ORDER BY id DESC
                """
            ).fetchall()
        return [Recording(*row) for row in rows]

    def get(self, recording_id: int) -> Recording | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT id, title, created_at, transcript, audio
                FROM recordings
                WHERE id = ?
                """,
                (recording_id,),
            ).fetchone()
        return Recording(*row) if row else None


class Recorder(QObject):
    state_changed = Signal(str)
    chunk_ready = Signal(object)
    recording_finished = Signal(object)
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._stream: sd.InputStream | None = None
        self._audio_queue: queue.Queue[np.ndarray] = queue.Queue()
        self._frames: list[np.ndarray] = []
        self._pending_chunk: list[np.ndarray] = []
        self._is_recording = False
        self._is_paused = False
        self._chunk_frames = SAMPLE_RATE * CHUNK_SECONDS

    @Slot()
    def start(self) -> None:
        if self._is_recording:
            return

        self._drain_audio_queue()
        self._frames.clear()
        self._pending_chunk.clear()
        self._is_recording = True
        self._is_paused = False

        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="float32",
                callback=self._on_audio,
            )
            self._stream.start()
        except Exception as exc:
            self._is_recording = False
            self.error.emit(f"마이크를 시작하지 못했습니다: {exc}")
            return

        self.state_changed.emit("녹음 중")

    @Slot()
    def pause(self) -> None:
        if not self._is_recording or self._is_paused:
            return
        self._is_paused = True
        self.state_changed.emit("일시정지")

    @Slot()
    def resume(self) -> None:
        if not self._is_recording or not self._is_paused:
            return
        self._is_paused = False
        self.state_changed.emit("녹음 중")

    @Slot()
    def flush_chunk(self) -> None:
        if not self._is_recording:
            return
        self._drain_audio_queue()
        self._emit_ready_chunks()

    @Slot()
    def finish(self) -> None:
        if not self._is_recording:
            return

        self._is_recording = False
        self._is_paused = False
        self.state_changed.emit("녹음 완료 처리 중")

        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

        self._drain_audio_queue()
        if self._pending_chunk:
            self._emit_chunk(np.concatenate(self._pending_chunk, axis=0))
            self._pending_chunk.clear()

        if not self._frames:
            self.error.emit("저장할 녹음이 없습니다.")
            self.state_changed.emit("대기 중")
            return

        full_audio = np.concatenate(self._frames, axis=0)
        self.recording_finished.emit(full_audio)

    def _on_audio(self, indata: np.ndarray, frames: int, time, status) -> None:
        if status:
            self.error.emit(str(status))
        if self._is_recording and not self._is_paused:
            self._audio_queue.put(indata.copy())

    def _drain_audio_queue(self) -> None:
        while not self._audio_queue.empty():
            frame = self._audio_queue.get()
            self._frames.append(frame)
            self._pending_chunk.append(frame)

    def _emit_ready_chunks(self) -> None:
        pending_frames = sum(chunk.shape[0] for chunk in self._pending_chunk)
        if pending_frames < self._chunk_frames:
            return

        audio = np.concatenate(self._pending_chunk, axis=0)
        ready = audio[: self._chunk_frames]
        leftover = audio[self._chunk_frames :]
        self._emit_chunk(ready)
        self._pending_chunk = [leftover] if leftover.size else []

    def _emit_chunk(self, audio: np.ndarray) -> None:
        if audio.size:
            self.chunk_ready.emit(audio.reshape(-1).astype(np.float32))


class Transcriber(QObject):
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._model = None

    @Slot(object)
    def transcribe(self, audio: np.ndarray) -> None:
        try:
            if self._model is None:
                from faster_whisper import WhisperModel

                self._model = WhisperModel("small", device="cpu", compute_type="int8")

            segments, _ = self._model.transcribe(
                audio,
                language="ko",
                vad_filter=True,
                beam_size=1,
            )
            text = " ".join(segment.text.strip() for segment in segments if segment.text.strip())
        except Exception as exc:
            self.failed.emit(f"텍스트 변환에 실패했습니다: {exc}")
            return

        self.completed.emit(text)


class MainWindow(QMainWindow):
    request_start = Signal()
    request_pause = Signal()
    request_resume = Signal()
    request_finish = Signal()
    request_flush_chunk = Signal()
    request_transcribe = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Speech to Text")
        self.resize(920, 620)

        self.store = RecordingStore()
        self.pending_finish_audio: np.ndarray | None = None
        self.pending_transcriptions = 0
        self.long_press_item: QListWidgetItem | None = None
        self.ignore_next_item_click = False

        self.flush_timer = QTimer(self)
        self.flush_timer.setInterval(1000)
        self.flush_timer.timeout.connect(self.request_flush_chunk)

        self.long_press_timer = QTimer(self)
        self.long_press_timer.setInterval(700)
        self.long_press_timer.setSingleShot(True)
        self.long_press_timer.timeout.connect(self._show_long_press_export_menu)

        self.stack = QStackedWidget()
        self.home_page = self._build_home_page()
        self.record_page = self._build_record_page()
        self.stack.addWidget(self.home_page)
        self.stack.addWidget(self.record_page)
        self.setCentralWidget(self.stack)

        self._setup_workers()
        self._load_recordings()

    def closeEvent(self, event) -> None:
        self.flush_timer.stop()
        self.request_finish.emit()
        self.recorder_thread.quit()
        self.transcriber_thread.quit()
        self.recorder_thread.wait(1500)
        self.transcriber_thread.wait(1500)
        super().closeEvent(event)

    def _build_home_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        header = QHBoxLayout()
        title = QLabel("홈")
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        new_button = QPushButton("새 녹음")
        new_button.clicked.connect(self._show_record_page)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(new_button)

        self.recording_list = QListWidget()
        self.recording_list.itemClicked.connect(self._open_recording)
        self.recording_list.itemPressed.connect(self._start_long_press)
        self.recording_list.viewport().installEventFilter(self)
        self.recording_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.recording_list.customContextMenuRequested.connect(self._show_export_menu)

        hint = QLabel("저장된 녹음을 누르면 내용을 열고, 목록에서 길게 누르거나 우클릭하면 내보낼 형식을 고를 수 있습니다.")
        hint.setWordWrap(True)

        layout.addLayout(header)
        layout.addWidget(self.recording_list)
        layout.addWidget(hint)
        return page

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched == self.recording_list.viewport() and event.type() == QEvent.Type.MouseButtonRelease:
            self._cancel_long_press()
        return super().eventFilter(watched, event)

    def _build_record_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        top = QHBoxLayout()
        home_button = QPushButton("홈")
        home_button.clicked.connect(self._show_home_page)
        self.status_label = QLabel("대기 중")
        self.status_label.setAlignment(Qt.AlignLeft)
        top.addWidget(home_button)
        top.addWidget(self.status_label)
        top.addStretch()

        controls = QHBoxLayout()
        self.start_button = QPushButton("녹음 시작")
        self.pause_button = QPushButton("일시정지")
        self.resume_button = QPushButton("다시 시작")
        self.finish_button = QPushButton("녹음완료")
        self.copy_button = QPushButton("복사")
        self.clear_button = QPushButton("지우기")

        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        self.copy_button.setEnabled(False)

        controls.addWidget(self.start_button)
        controls.addWidget(self.pause_button)
        controls.addWidget(self.resume_button)
        controls.addWidget(self.finish_button)
        controls.addStretch()
        controls.addWidget(self.copy_button)
        controls.addWidget(self.clear_button)

        self.text_output = QPlainTextEdit()
        self.text_output.setPlaceholderText("녹음 중 변환된 텍스트가 바로 표시됩니다.")

        layout.addLayout(top)
        layout.addLayout(controls)
        layout.addWidget(self.text_output)

        self.start_button.clicked.connect(self._start_recording)
        self.pause_button.clicked.connect(self.request_pause)
        self.resume_button.clicked.connect(self.request_resume)
        self.finish_button.clicked.connect(self._finish_recording)
        self.copy_button.clicked.connect(self._copy_text)
        self.clear_button.clicked.connect(self.text_output.clear)
        self.text_output.textChanged.connect(
            lambda: self.copy_button.setEnabled(bool(self.text_output.toPlainText().strip()))
        )
        return page

    def _setup_workers(self) -> None:
        self.recorder = Recorder()
        self.recorder_thread = QThread(self)
        self.recorder.moveToThread(self.recorder_thread)

        self.transcriber = Transcriber()
        self.transcriber_thread = QThread(self)
        self.transcriber.moveToThread(self.transcriber_thread)

        self.request_start.connect(self.recorder.start)
        self.request_pause.connect(self.recorder.pause)
        self.request_resume.connect(self.recorder.resume)
        self.request_finish.connect(self.recorder.finish)
        self.request_flush_chunk.connect(self.recorder.flush_chunk)
        self.request_transcribe.connect(self.transcriber.transcribe)

        self.recorder.state_changed.connect(self._set_status)
        self.recorder.chunk_ready.connect(self._on_audio_chunk)
        self.recorder.recording_finished.connect(self._on_recording_finished)
        self.recorder.error.connect(self._show_error)
        self.transcriber.completed.connect(self._on_transcription_chunk)
        self.transcriber.failed.connect(self._show_error)

        self.recorder_thread.start()
        self.transcriber_thread.start()

    def _load_recordings(self) -> None:
        self.recording_list.clear()
        for recording in self.store.list_all():
            preview = recording.transcript[:48].replace("\n", " ")
            label = f"{recording.title}  |  {recording.created_at}"
            if preview:
                label = f"{label}\n{preview}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, recording.id)
            self.recording_list.addItem(item)

    def _show_home_page(self) -> None:
        self._load_recordings()
        self.stack.setCurrentWidget(self.home_page)

    def _show_record_page(self) -> None:
        self.stack.setCurrentWidget(self.record_page)

    def _start_recording(self) -> None:
        self.pending_finish_audio = None
        self.pending_transcriptions = 0
        self.text_output.clear()
        self.start_button.setEnabled(False)
        self.pause_button.setEnabled(True)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(True)
        self.flush_timer.start()
        self.request_start.emit()

    def _finish_recording(self) -> None:
        self.flush_timer.stop()
        self.start_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        self.request_finish.emit()

    @Slot(str)
    def _set_status(self, status: str) -> None:
        self.status_label.setText(status)
        if status == "일시정지":
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(True)
        elif status == "녹음 중":
            self.pause_button.setEnabled(True)
            self.resume_button.setEnabled(False)

    @Slot(object)
    def _on_audio_chunk(self, audio: np.ndarray) -> None:
        self.pending_transcriptions += 1
        self.status_label.setText("텍스트 변환 중")
        self.request_transcribe.emit(audio)

    @Slot(object)
    def _on_recording_finished(self, audio: np.ndarray) -> None:
        self.pending_finish_audio = audio
        self._save_finished_recording_if_ready()

    @Slot(str)
    def _on_transcription_chunk(self, text: str) -> None:
        self.pending_transcriptions = max(0, self.pending_transcriptions - 1)
        if text:
            current = self.text_output.toPlainText().strip()
            next_text = f"{current}\n{text}" if current else text
            self.text_output.setPlainText(next_text)
            self.text_output.moveCursor(QTextCursor.MoveOperation.End)

        if self.pending_finish_audio is not None:
            self._save_finished_recording_if_ready()
        else:
            self._set_status("녹음 중")

    def _save_finished_recording_if_ready(self) -> None:
        if self.pending_finish_audio is None or self.pending_transcriptions > 0:
            return

        transcript = self.text_output.toPlainText().strip()
        title = f"녹음 {datetime.now():%Y-%m-%d %H:%M}"
        audio_bytes = encode_wav(self.pending_finish_audio)
        self.store.add(title, transcript, audio_bytes)
        self.pending_finish_audio = None
        self._set_status("앱에 저장됨")
        self.start_button.setEnabled(True)
        self._load_recordings()

    def _open_recording(self, item: QListWidgetItem) -> None:
        if self.ignore_next_item_click:
            self.ignore_next_item_click = False
            return

        recording = self.store.get(int(item.data(Qt.UserRole)))
        if recording is None:
            return
        self.text_output.setPlainText(recording.transcript)
        self.status_label.setText(recording.title)
        self.start_button.setEnabled(True)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        self.stack.setCurrentWidget(self.record_page)

    def _start_long_press(self, item: QListWidgetItem) -> None:
        self.long_press_item = item
        self.long_press_timer.start()

    def _cancel_long_press(self) -> None:
        if self.long_press_timer.isActive():
            self.long_press_timer.stop()

    def _show_long_press_export_menu(self) -> None:
        if self.long_press_item is None:
            return

        self.ignore_next_item_click = True
        position = self.recording_list.visualItemRect(self.long_press_item).center()
        self._show_export_menu(position)

    def _show_export_menu(self, position) -> None:
        item = self.recording_list.itemAt(position)
        if item is None:
            return
        recording = self.store.get(int(item.data(Qt.UserRole)))
        if recording is None:
            return

        menu = QMenu(self)
        txt_action = menu.addAction("TXT로 저장")
        wav_action = menu.addAction("WAV로 저장")
        json_action = menu.addAction("JSON으로 저장")
        action = menu.exec(self.recording_list.mapToGlobal(position))

        if action == txt_action:
            self._export_text(recording)
        elif action == wav_action:
            self._export_wav(recording)
        elif action == json_action:
            self._export_json(recording)

    def _export_text(self, recording: Recording) -> None:
        filename = f"{sanitize_filename(recording.title)}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "TXT로 저장", filename, "Text Files (*.txt)")
        if path:
            Path(path).write_text(recording.transcript, encoding="utf-8")

    def _export_wav(self, recording: Recording) -> None:
        filename = f"{sanitize_filename(recording.title)}.wav"
        path, _ = QFileDialog.getSaveFileName(self, "WAV로 저장", filename, "WAV Files (*.wav)")
        if path:
            Path(path).write_bytes(recording.audio)

    def _export_json(self, recording: Recording) -> None:
        filename = f"{sanitize_filename(recording.title)}.json"
        path, _ = QFileDialog.getSaveFileName(self, "JSON으로 저장", filename, "JSON Files (*.json)")
        if path:
            payload = {
                "id": recording.id,
                "title": recording.title,
                "created_at": recording.created_at,
                "transcript": recording.transcript,
            }
            Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @Slot(str)
    def _show_error(self, message: str) -> None:
        self.flush_timer.stop()
        self._set_status("오류")
        self.start_button.setEnabled(True)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        QMessageBox.warning(self, "오류", message)

    def _copy_text(self) -> None:
        QGuiApplication.clipboard().setText(self.text_output.toPlainText())


def encode_wav(audio: np.ndarray) -> bytes:
    audio_i16 = np.clip(audio.reshape(-1), -1.0, 1.0)
    audio_i16 = (audio_i16 * 32767).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(CHANNELS)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(audio_i16.tobytes())
    return buffer.getvalue()


def sanitize_filename(name: str) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if char in invalid else char for char in name)
    return cleaned.strip().rstrip(".") or "recording"


def main() -> None:
    app = QApplication([])
    window = MainWindow()
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
