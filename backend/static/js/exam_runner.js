(() => {
  const preflight = document.querySelector("#preflight");
  if (!preflight) return;

  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const preview = document.querySelector("#camera-preview");
  const cameraFrame = document.querySelector("#camera-frame");
  const enableDevices = document.querySelector("#enable-devices");
  const begin = document.querySelector("#begin-exam");
  const preflightError = document.querySelector("#preflight-error");
  const shell = document.querySelector("#exam-shell");
  const warning = document.querySelector("#monitor-warning");
  const lock = document.querySelector("#focus-lock");
  const restoreDevicesButton = document.querySelector("#restore-devices");
  const restoreDeviceStatus = document.querySelector("#restore-device-status");
  const statusLabels = {
    camera: [document.querySelector("#camera-status"), document.querySelector("#camera-label")],
    microphone: [document.querySelector("#microphone-status"), document.querySelector("#microphone-label")],
  };
  let stream;
  let attemptId;
  let questions = [];
  let answers = new Map();
  let currentIndex = 0;
  let deadline = 0;
  let away = null;
  let timerHandle;
  let incidentPollHandle;
  let incidentPollBusy = false;
  let deviceIncidentActive = false;
  let cameraMonitor = null;
  let deviceCheckHandle;
  let finished = false;      // true cuando el intento ya se entregó
  let finishing = null;      // promesa de entrega en curso (evita entregas duplicadas)
  const tracks = {};
  let withoutCamera = false; // autorizado por el docente con código

  /*
   * Vista de cámara flotante y movible durante la evaluación.
   * Se arrastra con mouse o dedo (Pointer Events) y con las flechas del teclado.
   * La posición se guarda por pestaña para que no salte al recargar.
   */
  const CAMERA_POSITION_KEY = "exam-camera-position";
  const CAMERA_MARGIN = 8;

  function clampCamera(left, top) {
    const rect = cameraFrame.getBoundingClientRect();
    const maxLeft = Math.max(CAMERA_MARGIN, window.innerWidth - rect.width - CAMERA_MARGIN);
    const maxTop = Math.max(CAMERA_MARGIN, window.innerHeight - rect.height - CAMERA_MARGIN);
    return {
      left: Math.min(Math.max(CAMERA_MARGIN, left), maxLeft),
      top: Math.min(Math.max(CAMERA_MARGIN, top), maxTop),
    };
  }

  function placeCamera(left, top, save = true) {
    const position = clampCamera(left, top);
    cameraFrame.style.left = `${position.left}px`;
    cameraFrame.style.top = `${position.top}px`;
    cameraFrame.style.right = "auto";
    cameraFrame.style.bottom = "auto";
    if (save) {
      try { sessionStorage.setItem(CAMERA_POSITION_KEY, JSON.stringify(position)); } catch (_) { /* almacenamiento no disponible */ }
    }
  }

  function makeCameraDraggable() {
    if (cameraFrame.dataset.draggable === "true") return;
    cameraFrame.dataset.draggable = "true";
    cameraFrame.tabIndex = 0;
    cameraFrame.setAttribute("role", "group");
    cameraFrame.setAttribute("aria-label", "Vista de cámara. Arrástrala o usa las flechas del teclado para moverla.");
    cameraFrame.title = "Arrastra para mover la cámara";

    try {
      const saved = JSON.parse(sessionStorage.getItem(CAMERA_POSITION_KEY) || "null");
      if (saved && Number.isFinite(saved.left) && Number.isFinite(saved.top)) {
        placeCamera(saved.left, saved.top, false);
      }
    } catch (_) { /* sin posición guardada */ }

    let drag = null;
    cameraFrame.addEventListener("pointerdown", (event) => {
      if (event.button !== undefined && event.button !== 0) return;
      const rect = cameraFrame.getBoundingClientRect();
      drag = { id: event.pointerId, dx: event.clientX - rect.left, dy: event.clientY - rect.top };
      cameraFrame.setPointerCapture(event.pointerId);
      cameraFrame.classList.add("is-dragging");
      event.preventDefault();
    });
    cameraFrame.addEventListener("pointermove", (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      placeCamera(event.clientX - drag.dx, event.clientY - drag.dy, false);
    });
    const endDrag = (event) => {
      if (!drag || event.pointerId !== drag.id) return;
      drag = null;
      cameraFrame.classList.remove("is-dragging");
      const rect = cameraFrame.getBoundingClientRect();
      placeCamera(rect.left, rect.top);
    };
    cameraFrame.addEventListener("pointerup", endDrag);
    cameraFrame.addEventListener("pointercancel", endDrag);

    cameraFrame.addEventListener("keydown", (event) => {
      const step = event.shiftKey ? 60 : 20;
      const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
      const move = moves[event.key];
      if (!move) return;
      event.preventDefault();
      const rect = cameraFrame.getBoundingClientRect();
      placeCamera(rect.left + move[0], rect.top + move[1]);
    });

    // Si cambia el tamaño de la ventana (o se sale de pantalla completa) la cámara no debe quedar fuera.
    window.addEventListener("resize", () => {
      if (cameraFrame.style.left) {
        const rect = cameraFrame.getBoundingClientRect();
        placeCamera(rect.left, rect.top, false);
      }
    });
  }

  function renderIncidentCount(count) {
    const counter = document.querySelector("#incident-count");
    if (counter) counter.textContent = `${Math.min(Number(count) || 0, 3)} / 3`;
  }

  async function refreshIncidentCount() {
    if (!attemptId || incidentPollBusy) return;
    incidentPollBusy = true;
    try {
      const response = await fetch(`/api/evaluaciones/intento/${attemptId}/incidencias/conteo/`, {
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!response.ok) return;
      const data = await response.json();
      renderIncidentCount(data.incident_count);
      if (data.status !== "in_progress" && !shell.hidden && !finished) {
        await finishExam(true, "La evaluación ya fue entregada.");
      }
    } catch (_) {
      // El siguiente sondeo recupera el contador al volver la conexión.
    } finally {
      incidentPollBusy = false;
    }
  }

  function updateDevice(name, ready, label) {
    const [indicator, text] = statusLabels[name];
    indicator.classList.toggle("is-ready", ready);
    text.textContent = label;
  }

  function makeEventId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (character) => {
      const value = Math.random() * 16 | 0;
      return (character === "x" ? value : (value & 3 | 8)).toString(16);
    });
  }

  async function sendIncident(kind, durationMs = null) {
    if (!attemptId || finished || finishing) return;
    try {
      const response = await fetch(`/api/evaluaciones/intento/${attemptId}/incidencias/`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ kind, duration_ms: durationMs, client_event_id: makeEventId() }),
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("incident confirmation failed");
      const result = await response.json();
      renderIncidentCount(result.incident_count ?? result.focus_offense_count);
      if (result.counts_as_strike === false) {
        warning.hidden = false;
        const notes = {
          phone_detected: "Se detectó un teléfono frente a la cámara. Queda registrado en el informe del docente.",
          face_missing: "No se te ve en la cámara. Mantente frente a ella durante la evaluación.",
          multiple_screens: "Se detectaron varias pantallas conectadas. Queda registrado en el informe del docente.",
          copy_attempt: "Copiar, pegar y el menú contextual están bloqueados durante la evaluación. Queda registrado.",
          multiple_people: "Se ve a más de una persona en la cámara. Queda registrado en el informe del docente.",
          looking_away: "Mantén la mirada en tu evaluación. Queda registrado en el informe del docente.",
          notes_detected: "Se detectó un libro o cuaderno. Retíralo; queda registrado en el informe del docente.",
          camera_blocked: "La cámara parece tapada o sin luz. Descúbrela; queda registrado.",
          camera_frozen: "La imagen de la cámara está congelada. Queda registrado en el informe del docente.",
          voice_detected: "Se escuchan voces. Rinde en silencio; queda registrado en el informe del docente.",
          virtual_camera: "Se detectó una cámara virtual. Usa la cámara real; queda registrado.",
          monitor_unavailable: "No se pudo activar la detección por cámara. Avisa a tu docente.",
          capture_attempt: "Las capturas de pantalla no están permitidas. Queda registrado en el informe del docente.",
        };
        warning.textContent = notes[kind] || "Queda registrado en el informe del docente.";
        window.setTimeout(() => { if (lock.hidden) warning.hidden = true; }, 8000);
        return;
      }
      if (result.focus_offense_count !== null && result.focus_offense_count !== undefined) {
        warning.hidden = false;
        warning.textContent = `Advertencia: ${result.focus_offense_count} de 3 infracciones registradas.`;
      }
      if (result.security_ticket_code) {
        warning.hidden = false;
        warning.textContent = `Se registró la incidencia ${result.security_ticket_code}.`;
      }
      if (result.auto_submitted) {
        await finishExam(true, "RETIRADA");
      }
    } catch (error) {
      warning.hidden = false;
      warning.textContent = "No se pudo confirmar una señal con el servidor. Comprueba tu conexión.";
    }
  }

  function setLocked(locked, message) {
    const wasHidden = lock.hidden;
    lock.hidden = !locked;
    document.querySelector("#answer-options").disabled = locked;
    document.querySelector("#previous-question").disabled = locked;
    document.querySelector("#next-question").disabled = locked;
    if (locked) {
      warning.hidden = false;
      warning.textContent = message;
      if (wasHidden && !shell.hidden) restoreDevicesButton.focus();
    } else {
      warning.hidden = true;
      // Las opciones dibujadas durante la pausa quedaron desactivadas: se vuelven a dibujar.
      renderQuestion();
    }
  }

  function monitorTrack(name, track) {
    tracks[name] = track;
    const setState = () => {
      if (withoutCamera || tracks[name] !== track) return;
      const ready = track.readyState === "live" && track.enabled && !track.muted;
      updateDevice(name, ready, ready ? "Activo" : "Sin señal del dispositivo");
      const other = name === "camera" ? tracks.microphone : tracks.camera;
      const bothReady = ready && other && other.readyState === "live" && other.enabled && !other.muted;
      if (!attemptId) {
        begin.disabled = !bothReady;
        enableDevices.hidden = Boolean(bothReady);
        enableDevices.disabled = false;
      }
      setLocked(!bothReady, "La interacción está pausada. Restablece cámara y micrófono para continuar.");
    };
    track.addEventListener("mute", () => {
      if (tracks[name] !== track) return;
      setState();
    });
    track.addEventListener("unmute", setState);
    track.addEventListener("ended", () => {
      if (withoutCamera || tracks[name] !== track) return;
      updateDevice(name, false, "Dispositivo desconectado");
      setLocked(true, "La interacción está pausada. Restablece cámara y micrófono para continuar.");
    });
    setState();
  }

  async function restoreDevices() {
    restoreDevicesButton.disabled = true;
    restoreDeviceStatus.textContent = "Solicitando acceso a cámara y micrófono…";
    try {
      const replacementStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      const videoTrack = replacementStream.getVideoTracks()[0];
      const audioTrack = replacementStream.getAudioTracks()[0];
      if (!videoTrack || !audioTrack) throw new Error("El navegador no proporcionó ambos dispositivos.");
      const previousStream = stream;
      tracks.camera = videoTrack;
      tracks.microphone = audioTrack;
      stream = replacementStream;
      preview.srcObject = replacementStream;
      if (previousStream) previousStream.getTracks().forEach((track) => track.stop());
      monitorTrack("camera", videoTrack);
      monitorTrack("microphone", audioTrack);
      restoreDeviceStatus.textContent = "";
    } catch (error) {
      restoreDeviceStatus.textContent = error.message || "No se pudo restaurar el acceso a los dispositivos.";
    } finally {
      restoreDevicesButton.disabled = false;
    }
  }

  restoreDevicesButton.addEventListener("click", restoreDevices);

  deviceCheckHandle = window.setInterval(() => {
    if (withoutCamera || !attemptId || finished || finishing) return;
    const ready = [tracks.camera, tracks.microphone].every((track) =>
      track && track.readyState === "live" && track.enabled && !track.muted
    );
    if (ready) {
      deviceIncidentActive = false;
    } else if (!deviceIncidentActive) {
      deviceIncidentActive = true;
      sendIncident("device_disabled");
    }
  }, 500);

  function maybeResumeAway() {
    if (!away || document.visibilityState !== "visible" || !document.hasFocus()) return;
    if (!attemptId || finished) { away = null; return; }
    const elapsed = Math.max(0, Date.now() - away.startedAt);
    sendIncident(away.kind, elapsed);
    away = null;
  }

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") {
      if (!away) away = { kind: "tab_hidden", startedAt: Date.now() };
    } else {
      maybeResumeAway();
    }
  });
  window.addEventListener("blur", () => {
    if (!away) away = { kind: "window_blur", startedAt: Date.now() };
  });
  window.addEventListener("focus", maybeResumeAway);
  document.addEventListener("fullscreenchange", () => {
    if (attemptId && !finished && !shell.hidden && !document.fullscreenElement) sendIncident("fullscreen_exit");
  });

  /*
   * Señales que un navegador SÍ puede ver (no puede listar programas ni grabadores externos):
   * varias pantallas conectadas, intentos de copiar/pegar/menú contextual y teclas de captura.
   * Se registran como incidencias informativas; no retiran al estudiante por sí solas.
   */
  const lastSent = {};
  function throttled(kind, seconds) {
    const now = Date.now();
    if (lastSent[kind] && now - lastSent[kind] < seconds * 1000) return false;
    lastSent[kind] = now;
    return true;
  }
  const examActive = () => Boolean(attemptId && !finished && !shell.hidden);

  function checkScreens() {
    if (!examActive()) return;
    if (window.screen && window.screen.isExtended === true && throttled("multiple_screens", 120)) {
      sendIncident("multiple_screens");
    }
  }
  window.setInterval(checkScreens, 5000);
  if (window.screen && "onchange" in window.screen) window.screen.addEventListener("change", checkScreens);

  for (const name of ["copy", "cut", "paste", "contextmenu", "dragstart", "drop"]) {
    document.addEventListener(name, (event) => {
      if (!examActive()) return;
      event.preventDefault();
      if (throttled("copy_attempt", 10)) sendIncident("copy_attempt");
    });
  }
  document.addEventListener("keydown", (event) => {
    if (!examActive()) return;
    const key = (event.key || "").toLowerCase();
    const ctrl = event.ctrlKey || event.metaKey;
    if (key === "printscreen" || (event.metaKey && event.shiftKey && key === "s") || (ctrl && event.shiftKey && key === "s")) {
      if (throttled("capture_attempt", 10)) sendIncident("capture_attempt");
    } else if (ctrl && ["c", "v", "x", "p", "u"].includes(key) && event.target.tagName !== "TEXTAREA") {
      event.preventDefault();
      if (throttled("copy_attempt", 10)) sendIncident("copy_attempt");
    } else if (event.key === "F12" || (ctrl && event.shiftKey && ["i", "j", "c"].includes(key))) {
      event.preventDefault();
    }
  });
  document.addEventListener("keyup", (event) => {
    if (examActive() && event.key === "PrintScreen" && throttled("capture_attempt", 10)) sendIncident("capture_attempt");
  });

  const drafts = new Map();     // borradores locales por pregunta (múltiple, relación, abierta)
  const saveTimers = new Map();

  function draftOf(question) {
    if (!drafts.has(question.id)) {
      drafts.set(question.id, {
        options: new Set((question.selected_option_ids || []).map(Number)),
        pairs: { ...(question.pairs || {}) },
        text: question.text_answer || "",
      });
    }
    return drafts.get(question.id);
  }

  function draftIsAnswered(question) {
    const draft = draftOf(question);
    if (question.type === "multiple") return draft.options.size > 0;
    if (question.type === "matching") return Object.keys(draft.pairs).length > 0;
    if (question.type === "open") return draft.text.trim().length > 0;
    return answers.has(question.id);
  }

  function payloadOf(question) {
    const draft = draftOf(question);
    if (question.type === "multiple") return { option_ids: [...draft.options] };
    if (question.type === "matching") return { pairs: draft.pairs };
    return { text: draft.text };
  }

  function scheduleSave(question, delay) {
    window.clearTimeout(saveTimers.get(question.id));
    document.querySelector("#save-status").textContent = "Cambios sin guardar…";
    saveTimers.set(question.id, window.setTimeout(() => persist(question), delay));
  }

  async function persist(question) {
    window.clearTimeout(saveTimers.get(question.id));
    saveTimers.delete(question.id);
    const saveStatus = document.querySelector("#save-status");
    try {
      const response = await fetch(`/api/evaluaciones/intento/${attemptId}/respuesta/`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ question_id: question.id, ...payloadOf(question) }),
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("save failed");
      saveStatus.textContent = "Respuesta guardada.";
      refreshNav();
      return true;
    } catch (_) {
      saveStatus.textContent = "No se guardó. Comprueba tu conexión; se reintentará al editar.";
      return false;
    }
  }

  // Guarda lo pendiente de la pregunta actual antes de avanzar o entregar.
  async function flushPending() {
    const pending = questions.filter((question) => saveTimers.has(question.id));
    await Promise.all(pending.map((question) => persist(question)));
  }

  function refreshNav() {
    document.querySelectorAll("#question-nav button").forEach((button, index) => {
      button.classList.toggle("is-current", index === currentIndex);
      button.classList.toggle("is-answered", draftIsAnswered(questions[index]));
      button.disabled = index < currentIndex || lock.hidden === false;
    });
  }

  function renderQuestion() {
    const question = questions[currentIndex];
    if (!question) return;
    document.querySelector("#question-progress").textContent = `Pregunta ${currentIndex + 1} de ${questions.length}`;
    document.querySelector("#question-number").textContent = String(currentIndex + 1).padStart(2, "0");
    document.querySelector("#question-text").textContent = question.text;
    const locked = lock.hidden === false;
    const legend = {
      single: "Selecciona una respuesta",
      multiple: "Selecciona todas las respuestas correctas",
      matching: "Relaciona cada elemento con su pareja",
      open: "Escribe tu respuesta",
    }[question.type] || "Responde";
    const options = document.querySelector("#answer-options");
    options.replaceChildren();
    const legendEl = document.createElement("legend");
    legendEl.className = "sr-only";
    legendEl.textContent = legend;
    options.append(legendEl);
    const hint = document.createElement("p");
    hint.className = "muted";
    hint.textContent = legend + ".";
    options.append(hint);
    const draft = draftOf(question);

    if (question.type === "single") {
      for (const option of question.options) {
        const label = document.createElement("label");
        label.className = "answer-option";
        const radio = document.createElement("input");
        radio.type = "radio";
        radio.name = `question-${question.id}`;
        radio.value = option.id;
        radio.checked = answers.get(question.id) === option.id;
        radio.disabled = answers.has(question.id) || locked;
        const text = document.createElement("span");
        text.textContent = option.text;
        radio.addEventListener("change", () => saveAnswer(question.id, option.id));
        label.append(radio, text);
        options.append(label);
      }
    } else if (question.type === "multiple") {
      for (const option of question.options) {
        const label = document.createElement("label");
        label.className = "answer-option";
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = draft.options.has(option.id);
        box.disabled = locked;
        const text = document.createElement("span");
        text.textContent = option.text;
        box.addEventListener("change", () => {
          if (box.checked) draft.options.add(option.id); else draft.options.delete(option.id);
          scheduleSave(question, 700);
          refreshNav();
        });
        label.append(box, text);
        options.append(label);
      }
    } else if (question.type === "matching") {
      const selects = [];
      const syncChoices = () => {
        const used = new Set(Object.values(draft.pairs).map(Number));
        for (const select of selects) {
          for (const choice of select.options) {
            if (!choice.value) continue;
            choice.disabled = used.has(Number(choice.value)) && select.value !== choice.value;
          }
        }
      };
      for (const left of question.options) {
        const row = document.createElement("div");
        row.className = "match-row";
        const name = document.createElement("span");
        name.textContent = left.text;
        const select = document.createElement("select");
        select.disabled = locked;
        select.setAttribute("aria-label", `Pareja de: ${left.text}`);
        const empty = document.createElement("option");
        empty.value = "";
        empty.textContent = "— Elige la pareja —";
        select.append(empty);
        for (const right of question.match_options) {
          const choice = document.createElement("option");
          choice.value = String(right.id);
          choice.textContent = right.text;
          select.append(choice);
        }
        select.value = draft.pairs[left.id] ? String(draft.pairs[left.id]) : "";
        select.addEventListener("change", () => {
          if (select.value) draft.pairs[left.id] = Number(select.value); else delete draft.pairs[left.id];
          syncChoices();
          scheduleSave(question, 500);
          refreshNav();
        });
        selects.push(select);
        row.append(name, select);
        options.append(row);
      }
      syncChoices();
    } else {
      const area = document.createElement("textarea");
      area.className = "answer-text";
      area.maxLength = 10000;
      area.placeholder = "Escribe aquí tu respuesta…";
      area.value = draft.text;
      area.disabled = locked;
      area.autocomplete = "off";
      area.spellcheck = true;
      area.addEventListener("input", () => {
        draft.text = area.value;
        scheduleSave(question, 2000);
        refreshNav();
      });
      options.append(area);
    }

    document.querySelector("#previous-question").disabled = true;
    document.querySelector("#next-question").disabled = currentIndex === questions.length - 1 || locked;
    refreshNav();
  }

  async function goTo(index) {
    await flushPending();
    currentIndex = index;
    renderQuestion();
  }

  async function saveAnswer(questionId, optionId) {
    const saveStatus = document.querySelector("#save-status");
    saveStatus.textContent = "Guardando respuesta…";
    document.querySelectorAll(`#answer-options input[name="question-${questionId}"]`).forEach((input) => { input.disabled = true; });
    try {
      const response = await fetch(`/api/evaluaciones/intento/${attemptId}/respuesta/`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ question_id: questionId, option_id: optionId }),
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("save failed");
      answers.set(questionId, optionId);
      saveStatus.textContent = "Respuesta guardada.";
      renderQuestion();
    } catch (error) {
      saveStatus.textContent = "No se guardó. Comprueba tu conexión y vuelve a seleccionar la respuesta.";
      renderQuestion();
    }
  }

  function updateTimer() {
    const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    const minutes = Math.floor(remaining / 60);
    const seconds = remaining % 60;
    document.querySelector("#exam-timer").textContent = `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    if (!remaining) {
      clearInterval(timerHandle);
      clearInterval(incidentPollHandle);
      finishExam(true);
    }
  }

  function stopMonitoring() {
    clearInterval(timerHandle);
    clearInterval(incidentPollHandle);
    clearInterval(deviceCheckHandle);
    if (cameraMonitor && typeof cameraMonitor.then === "function") {
      cameraMonitor.then((monitor) => monitor && monitor.stop());
    } else if (cameraMonitor && cameraMonitor.stop) {
      cameraMonitor.stop();
    }
    cameraMonitor = null;
    // Apagar cámara y micrófono: antes seguían encendidos después de entregar.
    if (stream) stream.getTracks().forEach((track) => track.stop());
    preview.srcObject = null;
    if (document.fullscreenElement && document.exitFullscreen) {
      document.exitFullscreen().catch(() => {});
    }
  }

  function finishExam(automatic = false, automaticTitle = "Tiempo agotado") {
    if (finished) return Promise.resolve();
    if (finishing) return finishing; // ya hay una entrega en curso
    finishing = submitExam(automatic, automaticTitle).finally(() => { finishing = null; });
    return finishing;
  }

  async function submitExam(automatic, automaticTitle) {
    const submit = document.querySelector("#submit-exam");
    if (submit) submit.disabled = true;
    try {
      await flushPending();
      const response = await fetch(`/api/evaluaciones/intento/${attemptId}/entregar/`, {
        method: "POST",
        headers: { "X-CSRFToken": csrf },
        credentials: "same-origin",
      });
      if (!response.ok) throw new Error("submit failed");
      finished = true;
      stopMonitoring();
      shell.innerHTML = "";
      const done = document.createElement("div");
      done.className = "submission-complete";
      const retired = automatic && automaticTitle === "RETIRADA";
      const title = document.createElement("h2");
      title.textContent = retired ? "Evaluación retirada por tres infracciones" : automatic ? automaticTitle : "Evaluación entregada";
      const copy = document.createElement("p");
      copy.textContent = retired
        ? "Cometiste las 3 infracciones permitidas, por lo que tu evaluación fue retirada y entregada automáticamente al docente. Si deseas apelar, acércate a Inspección."
        : "Tu intento quedó registrado correctamente.";
      if (retired) { done.setAttribute("role", "alert"); done.classList.add("submission-retired"); }
      const back = document.createElement("a");
      back.className = "button button-primary";
      back.href = "/";
      back.textContent = "Volver al panel";
      done.append(title, copy, back);
      shell.append(done);
    } catch (error) {
      if (submit) submit.disabled = false;
      warning.hidden = false;
      warning.textContent = "No se pudo confirmar la entrega. Inténtalo de nuevo; tus respuestas siguen guardadas.";
    }
  }

  async function loadExam(id, stateUrl) {
    const response = await fetch(stateUrl, { credentials: "same-origin" });
    if (!response.ok) throw new Error("No se pudo cargar el intento.");
    const state = await response.json();
    if (state.status !== "in_progress") {
      throw new Error("Este intento ya fue entregado.");
    }
    attemptId = id;
    questions = state.questions;
    answers = new Map(questions.filter((question) => question.type === "single" && question.selected_option_id).map((question) => [question.id, question.selected_option_id]));
    deadline = Date.now() + state.remaining_seconds * 1000;
    const nav = document.querySelector("#question-nav");
    questions.forEach((question, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = String(index + 1).padStart(2, "0");
      button.setAttribute("aria-label", `Ir a pregunta ${index + 1}`);
      button.addEventListener("click", () => {
        if (index < currentIndex || lock.hidden === false) return;
        goTo(index);
      });
      nav.append(button);
    });
    document.querySelector("#next-question").addEventListener("click", () => { goTo(Math.min(questions.length - 1, currentIndex + 1)); });
    const submitButton = document.querySelector("#submit-exam");
    const submitLabel = submitButton.textContent;
    let confirmHandle;
    submitButton.addEventListener("click", () => {
      if (!confirmHandle) {
        submitButton.textContent = "Pulsa otra vez para entregar";
        confirmHandle = window.setTimeout(() => {
          submitButton.textContent = submitLabel;
          confirmHandle = null;
        }, 5000);
        return;
      }
      window.clearTimeout(confirmHandle);
      confirmHandle = null;
      submitButton.textContent = submitLabel;
      finishExam(false);
    });
    renderQuestion();
    updateTimer();
    timerHandle = window.setInterval(updateTimer, 1000);
    await refreshIncidentCount();
    incidentPollHandle = window.setInterval(refreshIncidentCount, 5000);
    if (withoutCamera) {
      preflight.hidden = true;
      shell.hidden = false;
      return;
    }
    shell.append(cameraFrame);
    cameraFrame.classList.add("exam-camera-preview");
    preflight.hidden = true;
    shell.hidden = false;
    makeCameraDraggable();
  }

  function cameraIsLive() {
    const camera = tracks.camera;
    return Boolean(camera && camera.readyState === "live" && camera.enabled && !camera.muted);
  }

  function startCameraMonitor() {
    if (!window.ExamCameraMonitor || cameraMonitor) return;
    cameraMonitor = window.ExamCameraMonitor.start({
      video: preview,
      status: document.querySelector("#camera-ai-status"),
      // No analizar si la evaluación está pausada, la pestaña oculta o la cámara sin señal.
      skip: () => !lock.hidden || document.visibilityState !== "visible" || !cameraIsLive(),
      report: (kind) => sendIncident(kind),
      getStream: () => stream,
      ai: preflight.dataset.cameraAi === "true",
    });
  }

  enableDevices.addEventListener("click", async () => {
    enableDevices.disabled = true;
    preflightError.textContent = "";
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      preview.srcObject = stream;
      const videoTrack = stream.getVideoTracks()[0];
      const audioTrack = stream.getAudioTracks()[0];
      if (!videoTrack || !audioTrack) throw new Error("El navegador no proporcionó ambos dispositivos.");
      updateDevice("camera", true, videoTrack.label || "Permiso concedido");
      updateDevice("microphone", true, audioTrack.label || "Permiso concedido");
      monitorTrack("camera", videoTrack);
      monitorTrack("microphone", audioTrack);
      enableDevices.hidden = true;
      begin.disabled = false;
    } catch (error) {
      if (stream) stream.getTracks().forEach((track) => track.stop());
      stream = null;
      begin.disabled = true;
      enableDevices.disabled = false;
      preflightError.textContent = error.message || "Sin permisos activos no puedes iniciar el examen.";
    }
  });

  async function startAttempt(body) {
    if (document.documentElement.requestFullscreen) {
      try { await document.documentElement.requestFullscreen(); } catch (_) { /* El navegador puede denegar pantalla completa. */ }
    }
    const startResponse = await fetch(preflight.dataset.startUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
      credentials: "same-origin",
    });
    const startData = await startResponse.json();
    if (!startResponse.ok) {
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      const detail = startData.detail || (Array.isArray(startData) ? startData[0] : null);
      throw new Error(detail || "No se pudo iniciar la evaluación.");
    }
    await loadExam(startData.attempt_id, `${preflight.dataset.apiRoot}${startData.attempt_id}/`);
  }

  begin.addEventListener("click", async () => {
    if (!tracks.camera || !tracks.microphone ||
        tracks.camera.readyState !== "live" || tracks.microphone.readyState !== "live" ||
      !tracks.camera.enabled || !tracks.microphone.enabled ||
        tracks.camera.muted || tracks.microphone.muted) {
      begin.disabled = true;
      preflightError.textContent = "Activa cámara y micrófono antes de iniciar el examen.";
      return;
    }
    begin.disabled = true;
    preflightError.textContent = "";
    try {
      withoutCamera = false;
      await startAttempt({});
      startCameraMonitor();
    } catch (error) {
      preflightError.textContent = error.message || "No se pudieron habilitar cámara y micrófono. Revisa los permisos del navegador.";
      begin.disabled = !(tracks.camera?.readyState === "live" && tracks.microphone?.readyState === "live");
    }
  });

  const beginWithoutCamera = document.querySelector("#begin-without-camera");
  if (beginWithoutCamera) {
    beginWithoutCamera.addEventListener("click", async () => {
      const code = document.querySelector("#no-camera-code").value.trim();
      if (!code) {
        preflightError.textContent = "Escribe el código que te dio tu docente.";
        return;
      }
      beginWithoutCamera.disabled = true;
      preflightError.textContent = "";
      withoutCamera = true;
      if (stream) stream.getTracks().forEach((track) => track.stop());
      stream = null;
      preview.srcObject = null;
      setLocked(false);
      try {
        await startAttempt({ without_camera: true, code });
      } catch (error) {
        withoutCamera = false;
        begin.disabled = true;
        enableDevices.hidden = false;
        enableDevices.disabled = false;
        beginWithoutCamera.disabled = false;
        preflightError.textContent = error.message || "No se pudo iniciar la evaluación.";
      }
    });
  }
})();
