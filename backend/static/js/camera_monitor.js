/*
 * Vigilancia por cámara y micrófono.
 *
 * Todo se analiza en el navegador del estudiante: no se guardan ni se envían imágenes
 * ni audio, solo se registra una incidencia. Las comprobaciones básicas (cámara tapada,
 * imagen congelada, cámara virtual y voces) se aplican siempre; la detección de teléfono,
 * apuntes, personas y mirada requiere activarla en la evaluación.
 */
(() => {
  const TFJS_URL = "https://cdn.jsdelivr.net/npm/@tensorflow/tfjs@4.22.0/dist/tf.min.js";
  const COCO_URL = "https://cdn.jsdelivr.net/npm/@tensorflow-models/coco-ssd@2.2.3/dist/coco-ssd.min.js";
  const FACE_URL = "https://cdn.jsdelivr.net/npm/@tensorflow-models/blazeface@0.1.0/dist/blazeface.min.js";
  const CHECK_INTERVAL_MS = 1000;
  const COOLDOWN_MS = 30000;          // evita repetir la misma incidencia
  const SECONDS = {                   // segundos seguidos antes de registrar
    phone_detected: 3,
    face_missing: 8,
    multiple_people: 4,
    looking_away: 6,
    notes_detected: 5,
    camera_blocked: 5,
    camera_frozen: 20,
    voice_detected: 5,
  };
  const TURN_LIMIT = 0.55;            // desviación de la nariz respecto al centro de los ojos
  const VIRTUAL_CAMERA = /obs|virtual|manycam|xsplit|snap camera|splitcam|e2esoft|vcam/i;

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = src;
      script.onload = resolve;
      script.onerror = () => reject(new Error(`No se pudo cargar ${src}`));
      document.head.append(script);
    });
  }

  // Cabeza girada: con la cara de frente la nariz queda casi en medio de los dos ojos.
  function isLookingAway(face) {
    const [rightEye, leftEye, nose] = face.landmarks || [];
    if (!rightEye || !leftEye || !nose) return false;
    const distance = Math.hypot(leftEye[0] - rightEye[0], leftEye[1] - rightEye[1]);
    if (!distance) return false;
    return Math.abs(nose[0] - (rightEye[0] + leftEye[0]) / 2) / distance > TURN_LIMIT;
  }

  function start({ video, status, skip, report, getStream, ai }) {
    const setStatus = (text) => { if (status) status.textContent = text; };
    const hits = {};
    const lastAt = {};
    let cocoModel = null;
    let faceModel = null;
    let stopped = false;
    let busy = false;
    let previousFrame = null;
    let audio = null;
    let virtualReported = false;

    const canvas = document.createElement("canvas");
    canvas.width = 64;
    canvas.height = 48;
    const context = canvas.getContext("2d", { willReadFrequently: true });

    function track(kind, present) {
      hits[kind] = present ? (hits[kind] || 0) + 1 : 0;
      const now = Date.now();
      if (hits[kind] >= SECONDS[kind] && now - (lastAt[kind] || 0) > COOLDOWN_MS) {
        lastAt[kind] = now;
        hits[kind] = 0;
        report(kind);
      }
    }

    function checkImage() {
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const data = context.getImageData(0, 0, canvas.width, canvas.height).data;
      const frame = new Uint8Array(canvas.width * canvas.height);
      let sum = 0;
      for (let i = 0; i < frame.length; i += 1) {
        frame[i] = (data[i * 4] + data[i * 4 + 1] + data[i * 4 + 2]) / 3;
        sum += frame[i];
      }
      const mean = sum / frame.length;
      let variance = 0;
      let identical = Boolean(previousFrame);
      for (let i = 0; i < frame.length; i += 1) {
        variance += (frame[i] - mean) ** 2;
        if (identical && frame[i] !== previousFrame[i]) identical = false;
      }
      previousFrame = frame;
      // Muy oscura o de un solo color: lente tapado.
      const blocked = mean < 18 || Math.sqrt(variance / frame.length) < 6;
      track("camera_blocked", blocked);
      // Una cámara real siempre tiene algo de ruido: cuadros idénticos son una imagen fija.
      track("camera_frozen", !blocked && identical);
    }

    function checkAudio() {
      const stream = getStream && getStream();
      const microphone = stream && stream.getAudioTracks()[0];
      if (!microphone) return;
      const Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) return;
      if (!audio || audio.track !== microphone) {
        if (audio) audio.context.close();
        const audioContext = new Context();
        const analyser = audioContext.createAnalyser();
        analyser.fftSize = 2048;
        audioContext.createMediaStreamSource(new MediaStream([microphone])).connect(analyser);
        audio = { track: microphone, context: audioContext, analyser, samples: new Float32Array(2048), noise: 0.01 };
      }
      if (audio.context.state === "suspended") audio.context.resume();
      audio.analyser.getFloatTimeDomainData(audio.samples);
      const level = Math.sqrt(audio.samples.reduce((total, v) => total + v * v, 0) / audio.samples.length);
      // El umbral se adapta al ruido del aula.
      const speaking = level > Math.max(0.05, audio.noise * 3);
      if (!speaking) audio.noise = audio.noise * 0.9 + level * 0.1;
      track("voice_detected", speaking);
    }

    function checkCameraName() {
      const stream = getStream && getStream();
      const camera = stream && stream.getVideoTracks()[0];
      if (!virtualReported && camera && VIRTUAL_CAMERA.test(camera.label)) {
        virtualReported = true;
        report("virtual_camera");
      }
    }

    async function checkObjects() {
      const objects = await cocoModel.detect(video, 20, 0.3);
      const faces = faceModel ? await faceModel.estimateFaces(video, false) : [];
      const count = (name, score) => objects.filter((o) => o.class === name && o.score >= score).length;
      const people = Math.max(count("person", 0.55), faces.length);
      track("phone_detected", count("cell phone", 0.5) > 0);
      track("notes_detected", count("book", 0.55) > 0);
      track("multiple_people", people >= 2);
      track("face_missing", faceModel ? faces.length === 0 : count("person", 0.4) === 0);
      track("looking_away", faces.length === 1 && isLookingAway(faces[0]));
    }

    const timer = window.setInterval(async () => {
      if (busy || video.readyState < 2 || (skip && skip())) {
        Object.keys(hits).forEach((kind) => { hits[kind] = 0; });
        previousFrame = null;
        return;
      }
      busy = true;
      try {
        checkCameraName();
        checkImage();
        checkAudio();
        if (cocoModel) await checkObjects();
      } catch (_) {
        // Un fallo puntual de análisis no debe interrumpir la evaluación.
      } finally {
        busy = false;
      }
    }, CHECK_INTERVAL_MS);

    async function loadModels() {
      setStatus("Detección por cámara: cargando…");
      try {
        await loadScript(TFJS_URL);
        await loadScript(COCO_URL);
        cocoModel = await window.cocoSsd.load({ base: "lite_mobilenet_v2" });
      } catch (_) {
        setStatus("Detección por cámara: no disponible en este navegador");
        if (!stopped) report("monitor_unavailable");
        return;
      }
      try {
        await loadScript(FACE_URL);
        faceModel = await window.blazeface.load();
        setStatus("Detección por cámara: activa");
      } catch (_) {
        setStatus("Detección por cámara: activa (sin seguimiento del rostro)");
      }
    }
    if (ai) loadModels();

    return {
      stop() {
        stopped = true;
        window.clearInterval(timer);
        if (audio) audio.context.close();
        audio = null;
      },
    };
  }

  window.ExamCameraMonitor = { start };
})();
