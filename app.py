from __future__ import annotations

import queue
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import sounddevice as sd
from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)


SAMPLE_RATE = 16000
CHANNELS = 1
RECORDINGS_DIR = Path("recordings")


class Recorder(QObject):
    state_changed = Signal(str)
    recording_finished = Signal(object)
    error = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._stream: sd.InputStream | None = None
        self._audio_queue: queue.Queue[np.ndarray] = queue.Queue()
        self._frames: list[np.ndarray] = []
        self._is_recording = False
        self._is_paused = False

    @Slot()
    def start(self) -> None:
        if self._is_recording:
            return

        self._frames.clear()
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

        while not self._audio_queue.empty():
            self._frames.append(self._audio_queue.get())

        if not self._frames:
            self.error.emit("저장할 녹음이 없습니다.")
            self.state_changed.emit("대기 중")
            return

        RECORDINGS_DIR.mkdir(exist_ok=True)
        output_path = RECORDINGS_DIR / f"recording-{datetime.now():%Y%m%d-%H%M%S}.wav"
        audio = np.concatenate(self._frames, axis=0)
        audio_i16 = np.clip(audio, -1.0, 1.0)
        audio_i16 = (audio_i16 * 32767).astype(np.int16)

        with wave.open(str(output_path), "wb") as wav_file:
            wav_file.setnchannels(CHANNELS)
            wav_file.setsampwidth(2)
            wav_file.setframerate(SAMPLE_RATE)
            wav_file.writeframes(audio_i16.tobytes())

        self.recording_finished.emit(output_path)

    def _on_audio(self, indata: np.ndarray, frames: int, time, status) -> None:
        if status:
            self.error.emit(str(status))
        if self._is_recording and not self._is_paused:
            self._audio_queue.put(indata.copy())


class Transcriber(QObject):
    started = Signal()
    completed = Signal(str)
    failed = Signal(str)

    @Slot(Path)
    def transcribe(self, audio_path: Path) -> None:
        self.started.emit()
        try:
            from faster_whisper import WhisperModel

            model = WhisperModel("small", device="cpu", compute_type="int8")
            segments, _ = model.transcribe(
                str(audio_path),
                language="ko",
                vad_filter=True,
            )
            text = "\n".join(segment.text.strip() for segment in segments if segment.text.strip())
        except Exception as exc:
            self.failed.emit(f"텍스트 변환에 실패했습니다: {exc}")
            return

        self.completed.emit(text or "인식된 음성이 없습니다.")


class MainWindow(QMainWindow):
    request_start = Signal()
    request_pause = Signal()
    request_resume = Signal()
    request_finish = Signal()
    request_transcribe = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Speech to Text")
        self.resize(760, 520)

        self.status_label = QLabel("대기 중")
        self.status_label.setAlignment(Qt.AlignLeft)

        self.text_output = QPlainTextEdit()
        self.text_output.setPlaceholderText("녹음 완료 후 변환된 텍스트가 여기에 표시됩니다.")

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

        controls = QHBoxLayout()
        controls.addWidget(self.start_button)
        controls.addWidget(self.pause_button)
        controls.addWidget(self.resume_button)
        controls.addWidget(self.finish_button)
        controls.addStretch()
        controls.addWidget(self.copy_button)
        controls.addWidget(self.clear_button)

        layout = QVBoxLayout()
        layout.addWidget(self.status_label)
        layout.addLayout(controls)
        layout.addWidget(self.text_output)

        container = QWidget()
        container.setLayout(layout)
        self.setCentralWidget(container)

        self.start_button.clicked.connect(self._start_recording)
        self.pause_button.clicked.connect(self.request_pause)
        self.resume_button.clicked.connect(self.request_resume)
        self.finish_button.clicked.connect(self.request_finish)
        self.copy_button.clicked.connect(self._copy_text)
        self.clear_button.clicked.connect(self.text_output.clear)
        self.text_output.textChanged.connect(
            lambda: self.copy_button.setEnabled(bool(self.text_output.toPlainText().strip()))
        )

        self._setup_workers()

    def closeEvent(self, event) -> None:
        self.request_finish.emit()
        self.recorder_thread.quit()
        self.transcriber_thread.quit()
        self.recorder_thread.wait(1500)
        self.transcriber_thread.wait(1500)
        super().closeEvent(event)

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
        self.request_transcribe.connect(self.transcriber.transcribe)

        self.recorder.state_changed.connect(self._set_status)
        self.recorder.recording_finished.connect(self._on_recording_finished)
        self.recorder.error.connect(self._show_error)
        self.transcriber.started.connect(lambda: self._set_status("텍스트 변환 중"))
        self.transcriber.completed.connect(self._on_transcription_completed)
        self.transcriber.failed.connect(self._show_error)

        self.recorder_thread.start()
        self.transcriber_thread.start()

    def _start_recording(self) -> None:
        self.text_output.clear()
        self.start_button.setEnabled(False)
        self.pause_button.setEnabled(True)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(True)
        self.request_start.emit()

    @Slot(str)
    def _set_status(self, status: str) -> None:
        self.status_label.setText(status)
        if status == "일시정지":
            self.pause_button.setEnabled(False)
            self.resume_button.setEnabled(True)
        elif status == "녹음 중":
            self.pause_button.setEnabled(True)
            self.resume_button.setEnabled(False)

    @Slot(Path)
    def _on_recording_finished(self, audio_path: Path) -> None:
        self.start_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        self.request_transcribe.emit(audio_path)

    @Slot(str)
    def _on_transcription_completed(self, text: str) -> None:
        self.text_output.setPlainText(text)
        self._set_status("완료")
        self.start_button.setEnabled(True)

    @Slot(str)
    def _show_error(self, message: str) -> None:
        self._set_status("오류")
        self.start_button.setEnabled(True)
        self.pause_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.finish_button.setEnabled(False)
        QMessageBox.warning(self, "오류", message)

    def _copy_text(self) -> None:
        QGuiApplication.clipboard().setText(self.text_output.toPlainText())


def main() -> None:
    app = QApplication([])
    window = MainWindow()
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
