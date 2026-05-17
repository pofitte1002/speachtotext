const DB_NAME = "speech-to-text-web";
const DB_VERSION = 1;
const STORE_NAME = "recordings";
const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

const els = {
  recordingList: document.querySelector("#recordingList"),
  statusText: document.querySelector("#statusText"),
  supportText: document.querySelector("#supportText"),
  startButton: document.querySelector("#startButton"),
  pauseButton: document.querySelector("#pauseButton"),
  resumeButton: document.querySelector("#resumeButton"),
  finishButton: document.querySelector("#finishButton"),
  copyButton: document.querySelector("#copyButton"),
  clearButton: document.querySelector("#clearButton"),
  newRecordingButton: document.querySelector("#newRecordingButton"),
  transcriptBox: document.querySelector("#transcriptBox"),
  exportMenu: document.querySelector("#exportMenu"),
};

const state = {
  db: null,
  mediaStream: null,
  mediaRecorder: null,
  audioChunks: [],
  recognition: null,
  isRecording: false,
  isPaused: false,
  finalTranscript: "",
  interimTranscript: "",
  selectedRecordingId: null,
  exportRecordingId: null,
  longPressTimer: null,
};

init();

async function init() {
  state.db = await openDb();
  configureSpeechRecognition();
  bindEvents();
  await renderRecordings();
  updateButtons();

  if (!SpeechRecognition) {
    setStatus("실시간 변환 미지원");
    els.supportText.textContent = "Chrome 또는 Edge 필요";
    els.startButton.disabled = true;
  }
}

function bindEvents() {
  els.startButton.addEventListener("click", startRecording);
  els.pauseButton.addEventListener("click", pauseRecording);
  els.resumeButton.addEventListener("click", resumeRecording);
  els.finishButton.addEventListener("click", finishRecording);
  els.copyButton.addEventListener("click", copyTranscript);
  els.clearButton.addEventListener("click", () => {
    state.finalTranscript = "";
    state.interimTranscript = "";
    els.transcriptBox.value = "";
    updateButtons();
  });
  els.newRecordingButton.addEventListener("click", () => {
    state.selectedRecordingId = null;
    state.finalTranscript = "";
    state.interimTranscript = "";
    els.transcriptBox.value = "";
    setStatus("대기 중");
    renderRecordings();
    updateButtons();
  });

  els.transcriptBox.addEventListener("input", () => {
    state.finalTranscript = els.transcriptBox.value.trim();
    updateButtons();
  });

  document.addEventListener("click", (event) => {
    if (!els.exportMenu.contains(event.target)) {
      hideExportMenu();
    }
  });

  els.exportMenu.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-export]");
    if (!button || state.exportRecordingId === null) {
      return;
    }
    const recording = await getRecording(state.exportRecordingId);
    if (recording) {
      exportRecording(recording, button.dataset.export);
    }
    hideExportMenu();
  });
}

function configureSpeechRecognition() {
  if (!SpeechRecognition) {
    return;
  }

  state.recognition = new SpeechRecognition();
  state.recognition.lang = "ko-KR";
  state.recognition.continuous = true;
  state.recognition.interimResults = true;

  state.recognition.onresult = (event) => {
    let interim = "";
    for (let index = event.resultIndex; index < event.results.length; index += 1) {
      const result = event.results[index];
      if (result.isFinal) {
        state.finalTranscript = appendText(state.finalTranscript, result[0].transcript.trim());
      } else {
        interim = appendText(interim, result[0].transcript.trim());
      }
    }
    state.interimTranscript = interim;
    renderTranscript();
  };

  state.recognition.onerror = (event) => {
    setStatus("인식 오류");
    els.supportText.textContent = `음성 인식 오류: ${event.error}`;
  };

  state.recognition.onend = () => {
    if (state.isRecording && !state.isPaused) {
      state.recognition.start();
    }
  };
}

async function startRecording() {
  try {
    hideExportMenu();
    state.mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    state.audioChunks = [];
    state.finalTranscript = "";
    state.interimTranscript = "";
    state.selectedRecordingId = null;
    els.transcriptBox.value = "";

    state.mediaRecorder = new MediaRecorder(state.mediaStream);
    state.mediaRecorder.addEventListener("dataavailable", (event) => {
      if (event.data.size > 0) {
        state.audioChunks.push(event.data);
      }
    });
    state.mediaRecorder.start(1000);

    state.isRecording = true;
    state.isPaused = false;
    state.recognition.start();
    setStatus("녹음 중");
    els.supportText.textContent = "실시간 변환 중";
    updateButtons();
    await renderRecordings();
  } catch (error) {
    setStatus("마이크 오류");
    els.supportText.textContent = error.message;
    stopMediaTracks();
    updateButtons();
  }
}

function pauseRecording() {
  if (!state.isRecording || state.isPaused) {
    return;
  }
  state.isPaused = true;
  state.mediaRecorder.pause();
  state.recognition.stop();
  setStatus("일시정지");
  updateButtons();
}

function resumeRecording() {
  if (!state.isRecording || !state.isPaused) {
    return;
  }
  state.isPaused = false;
  state.mediaRecorder.resume();
  state.recognition.start();
  setStatus("녹음 중");
  updateButtons();
}

async function finishRecording() {
  if (!state.isRecording) {
    return;
  }

  setStatus("앱에 저장 중");
  state.isRecording = false;
  state.isPaused = false;
  state.recognition.stop();

  const stopped = new Promise((resolve) => {
    state.mediaRecorder.addEventListener("stop", resolve, { once: true });
  });
  state.mediaRecorder.stop();
  await stopped;
  stopMediaTracks();

  state.finalTranscript = els.transcriptBox.value.trim();
  const audioBlob = new Blob(state.audioChunks, { type: state.mediaRecorder.mimeType || "audio/webm" });
  const recording = {
    title: makeTitle(),
    createdAt: new Date().toISOString(),
    transcript: state.finalTranscript,
    audioBlob,
    audioType: audioBlob.type || "audio/webm",
  };
  state.selectedRecordingId = await addRecording(recording);
  setStatus("앱에 저장됨");
  els.supportText.textContent = "홈 목록 저장 완료";
  updateButtons();
  await renderRecordings();
}

function stopMediaTracks() {
  if (state.mediaStream) {
    state.mediaStream.getTracks().forEach((track) => track.stop());
  }
  state.mediaStream = null;
  state.mediaRecorder = null;
}

function renderTranscript() {
  const nextValue = [state.finalTranscript, state.interimTranscript].filter(Boolean).join("\n");
  els.transcriptBox.value = nextValue;
  els.transcriptBox.scrollTop = els.transcriptBox.scrollHeight;
  updateButtons();
}

async function renderRecordings() {
  const recordings = await listRecordings();
  els.recordingList.innerHTML = "";

  if (recordings.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty-list";
    empty.textContent = "저장된 녹음이 없습니다.";
    els.recordingList.append(empty);
    return;
  }

  for (const recording of recordings) {
    const card = document.createElement("button");
    card.className = "recording-card";
    if (recording.id === state.selectedRecordingId) {
      card.classList.add("active");
    }
    card.type = "button";
    card.dataset.id = recording.id;
    card.innerHTML = `
      <span class="recording-title">${escapeHtml(recording.title)}</span>
      <span class="recording-date">${formatDate(recording.createdAt)}</span>
      <span class="recording-preview">${escapeHtml(previewText(recording.transcript))}</span>
    `;

    card.addEventListener("click", () => openRecording(recording));
    card.addEventListener("contextmenu", (event) => {
      event.preventDefault();
      showExportMenu(recording.id, event.clientX, event.clientY);
    });
    card.addEventListener("pointerdown", () => {
      state.longPressTimer = window.setTimeout(() => {
        showExportMenu(recording.id, card.getBoundingClientRect().left + 16, card.getBoundingClientRect().top + 16);
      }, 700);
    });
    card.addEventListener("pointerup", clearLongPress);
    card.addEventListener("pointerleave", clearLongPress);

    els.recordingList.append(card);
  }
}

function openRecording(recording) {
  if (els.exportMenu.hidden === false) {
    return;
  }
  state.selectedRecordingId = recording.id;
  state.finalTranscript = recording.transcript || "";
  state.interimTranscript = "";
  els.transcriptBox.value = state.finalTranscript;
  setStatus(recording.title);
  els.supportText.textContent = "저장 기록 열림";
  updateButtons();
  renderRecordings();
}

function showExportMenu(recordingId, x, y) {
  state.exportRecordingId = recordingId;
  els.exportMenu.hidden = false;
  els.exportMenu.style.left = `${Math.min(x, window.innerWidth - 240)}px`;
  els.exportMenu.style.top = `${Math.min(y, window.innerHeight - 150)}px`;
}

function hideExportMenu() {
  els.exportMenu.hidden = true;
  state.exportRecordingId = null;
}

function clearLongPress() {
  if (state.longPressTimer) {
    window.clearTimeout(state.longPressTimer);
    state.longPressTimer = null;
  }
}

function exportRecording(recording, format) {
  if (format === "txt") {
    downloadBlob(new Blob([recording.transcript || ""], { type: "text/plain;charset=utf-8" }), `${safeFileName(recording.title)}.txt`);
    return;
  }

  if (format === "webm") {
    downloadBlob(recording.audioBlob, `${safeFileName(recording.title)}.webm`);
    return;
  }

  const payload = {
    title: recording.title,
    createdAt: recording.createdAt,
    transcript: recording.transcript,
    audioType: recording.audioType,
  };
  downloadBlob(
    new Blob([JSON.stringify(payload, null, 2)], { type: "application/json;charset=utf-8" }),
    `${safeFileName(recording.title)}.json`,
  );
}

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

async function copyTranscript() {
  await navigator.clipboard.writeText(els.transcriptBox.value);
  els.supportText.textContent = "텍스트를 클립보드에 복사했습니다.";
}

function updateButtons() {
  els.startButton.disabled = !SpeechRecognition || state.isRecording;
  els.pauseButton.disabled = !state.isRecording || state.isPaused;
  els.resumeButton.disabled = !state.isRecording || !state.isPaused;
  els.finishButton.disabled = !state.isRecording;
  els.copyButton.disabled = !els.transcriptBox.value.trim();
}

function setStatus(text) {
  els.statusText.textContent = text;
}

function appendText(base, addition) {
  if (!addition) {
    return base;
  }
  return base ? `${base}\n${addition}` : addition;
}

function previewText(text) {
  if (!text) {
    return "텍스트 없음";
  }
  return text.length > 62 ? `${text.slice(0, 62)}...` : text;
}

function makeTitle() {
  const formatter = new Intl.DateTimeFormat("ko-KR", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
  return `녹음 ${formatter.format(new Date())}`;
}

function formatDate(value) {
  return new Intl.DateTimeFormat("ko-KR", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function safeFileName(name) {
  return name.replace(/[<>:"/\\|?*]+/g, "_").replace(/\s+/g, " ").trim() || "recording";
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function openDb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => resolve(request.result);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        const store = db.createObjectStore(STORE_NAME, { keyPath: "id", autoIncrement: true });
        store.createIndex("createdAt", "createdAt");
      }
    };
  });
}

function addRecording(recording) {
  return withStore("readwrite", (store) => {
    const request = store.add(recording);
    return requestToPromise(request);
  });
}

function getRecording(id) {
  return withStore("readonly", (store) => requestToPromise(store.get(id)));
}

async function listRecordings() {
  const recordings = await withStore("readonly", (store) => requestToPromise(store.getAll()));
  return recordings.sort((a, b) => new Date(b.createdAt) - new Date(a.createdAt));
}

function withStore(mode, callback) {
  return new Promise((resolve, reject) => {
    const transaction = state.db.transaction(STORE_NAME, mode);
    const store = transaction.objectStore(STORE_NAME);
    Promise.resolve(callback(store)).then(resolve, reject);
    transaction.onerror = () => reject(transaction.error);
  });
}

function requestToPromise(request) {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}
