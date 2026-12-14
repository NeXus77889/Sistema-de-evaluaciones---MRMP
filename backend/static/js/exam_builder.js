(() => {
  const form = document.querySelector("#exam-form");
  const list = document.querySelector("#question-list");
  const serialized = document.querySelector("#questions-json");
  const error = document.querySelector("#question-error");
  const importFile = document.querySelector("#docx-file");
  const importStatus = document.querySelector("#docx-import-status");
  const previewDialog = document.querySelector("#docx-preview-dialog");
  const previewList = document.querySelector("#docx-preview-list");
  const previewError = document.querySelector("#docx-preview-error");
  if (!form || !list || !serialized) return;

  const initial = JSON.parse(document.querySelector("#initial-questions").textContent);

  function makeButton(text, className, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = className;
    button.textContent = text;
    button.addEventListener("click", action);
    return button;
  }

  const TYPE_LABELS = {
    single: "Selección única",
    multiple: "Selección múltiple",
    matching: "Relación (emparejar)",
    open: "Criterio / reflexiva (la califica el docente)",
  };
  const TYPE_HELP = {
    single: "Marca con el círculo la única respuesta correcta.",
    multiple: "Marca con el recuadro todas las respuestas correctas (mínimo 3 opciones). Da puntaje parcial y descuenta las incorrectas.",
    matching: "Escribe cada pareja: elemento de la izquierda y su pareja de la derecha. El estudiante las verá mezcladas. Puntaje proporcional a las parejas correctas.",
    open: "El estudiante escribe su respuesta. Debes revisarla y calificarla manualmente desde los resultados.",
  };

  function addOption(optionList, radioGroup, type, option = {}) {
    const row = document.createElement("div");
    row.className = "option-row";
    row.dataset.type = type;
    if (type === "single" || type === "multiple") {
      const mark = document.createElement("input");
      mark.type = type === "single" ? "radio" : "checkbox";
      if (type === "single") mark.name = radioGroup;
      mark.className = "option-mark";
      mark.checked = Boolean(option.correct);
      mark.setAttribute("aria-label", "Marcar como respuesta correcta");
      row.append(mark);
    }
    const text = document.createElement("input");
    text.type = "text";
    text.className = "option-text";
    text.maxLength = 1000;
    text.placeholder = type === "matching" ? "Elemento (izquierda)" : "Texto de la opción";
    text.value = option.text || "";
    text.required = true;
    row.append(text);
    if (type === "matching") {
      const match = document.createElement("input");
      match.type = "text";
      match.className = "option-match";
      match.maxLength = 1000;
      match.placeholder = "Pareja (derecha)";
      match.value = option.match || "";
      match.required = true;
      row.append(match);
    }
    const minimum = type === "multiple" ? 3 : 2;
    const remove = makeButton("Quitar", "remove-option", () => {
      if (optionList.children.length > minimum) row.remove();
    });
    row.append(remove);
    optionList.append(row);
  }

  function addQuestion(data = {}) {
    const card = document.createElement("article");
    card.className = "question-card";
    const radioGroup = `correct-${Math.random().toString(36).slice(2)}`;
    const header = document.createElement("div");
    header.className = "question-card-head";
    const title = document.createElement("strong");
    title.textContent = "Pregunta";
    const typeSelect = document.createElement("select");
    typeSelect.className = "question-type";
    typeSelect.setAttribute("aria-label", "Tipo de respuesta");
    for (const [value, label] of Object.entries(TYPE_LABELS)) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      typeSelect.append(option);
    }
    typeSelect.value = TYPE_LABELS[data.type] ? data.type : "single";
    const remove = makeButton("Eliminar pregunta", "remove-question", () => card.remove());
    header.append(title, typeSelect, remove);

    const fields = document.createElement("div");
    fields.className = "question-input-row";
    const prompt = document.createElement("input");
    prompt.type = "text";
    prompt.maxLength = 5000;
    prompt.placeholder = "Escribe la pregunta";
    prompt.value = data.text || "";
    prompt.required = true;
    const points = document.createElement("input");
    points.type = "number";
    points.min = "0.01";
    points.step = "0.01";
    points.value = data.points || "1";
    points.setAttribute("aria-label", "Puntaje de la pregunta");
    points.required = true;

    const help = document.createElement("p");
    help.className = "muted question-type-help";
    const optionList = document.createElement("div");
    optionList.className = "option-list";
    const add = makeButton("Añadir opción", "", () => {
      if (optionList.children.length < 12) addOption(optionList, radioGroup, typeSelect.value);
    });

    function rebuild(previous = []) {
      const type = typeSelect.value;
      help.textContent = TYPE_HELP[type];
      optionList.replaceChildren();
      optionList.hidden = add.hidden = type === "open";
      if (type === "open") return;
      const base = previous.length ? previous : [{}, {}];
      const wanted = Math.max(base.length, type === "multiple" ? 3 : 2);
      for (let i = 0; i < wanted; i++) addOption(optionList, radioGroup, type, base[i] || {});
      if (type === "single") {
        const marks = [...optionList.querySelectorAll(".option-mark")];
        if (marks.filter((mark) => mark.checked).length > 1) marks.forEach((mark, i) => { mark.checked = i === marks.findIndex((m) => m.checked); });
      }
    }
    typeSelect.addEventListener("change", () => rebuild(readOptions(optionList)));
    rebuild(data.options);
    card.append(header, fields, help, optionList, add);
    fields.append(prompt, points);
    list.append(card);
    refreshQuestionNumbers();
  }

  function readOptions(optionList) {
    return [...optionList.querySelectorAll(".option-row")].map((row) => ({
      text: row.querySelector(".option-text").value.trim(),
      match: row.querySelector(".option-match")?.value.trim() || "",
      correct: Boolean(row.querySelector(".option-mark")?.checked),
    }));
  }

  function refreshQuestionNumbers() {
    list.querySelectorAll(".question-card-head strong").forEach((heading, index) => {
      heading.textContent = `Pregunta ${index + 1}`;
    });
  }

  function renderImportPreview(questions) {
    previewList.replaceChildren();
    for (const [questionIndex, question] of questions.entries()) {
      const card = document.createElement("article");
      card.className = "docx-preview-question";
      const prompt = document.createElement("h3");
      prompt.textContent = `${questionIndex + 1}. ${question.text}`;
      const options = document.createElement("fieldset");
      options.className = "docx-preview-options";
      const legend = document.createElement("legend");
      legend.textContent = "Respuesta correcta";
      options.append(legend);
      for (const [optionIndex, option] of question.options.entries()) {
        const label = document.createElement("label");
        const radio = document.createElement("input");
        radio.type = "radio";
        radio.name = `docx-correct-${questionIndex}`;
        radio.value = String(optionIndex);
        radio.checked = option.correct;
        radio.required = true;
        const text = document.createElement("span");
        text.textContent = option.text;
        label.append(radio, text);
        options.append(label);
      }
      card.append(prompt, options);
      previewList.append(card);
    }
  }

  importFile.addEventListener("change", async () => {
    const file = importFile.files[0];
    if (!file) return;
    importStatus.textContent = "Leyendo documento…";
    previewError.textContent = "";
    const payload = new FormData();
    payload.append("archivo", file);
    try {
      const response = await fetch(previewDialog.dataset.previewUrl, {
        method: "POST",
        headers: { "X-CSRFToken": document.querySelector('meta[name="csrf-token"]').content },
        body: payload,
        credentials: "same-origin",
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "No se pudo importar el documento.");
      renderImportPreview(data.questions);
      previewDialog.showModal();
      importStatus.textContent = `${data.questions.length} preguntas encontradas.`;
    } catch (importError) {
      importStatus.textContent = "";
      error.textContent = importError.message || "No se pudo importar el documento.";
    } finally {
      importFile.value = "";
    }
  });

  function closeImportPreview() {
    previewDialog.close();
  }

  document.querySelector("#close-docx-preview").addEventListener("click", closeImportPreview);
  document.querySelector("#cancel-docx-preview").addEventListener("click", closeImportPreview);
  document.querySelector("#use-imported-questions").addEventListener("click", () => {
    previewError.textContent = "";
    const cards = [...previewList.querySelectorAll(".docx-preview-question")];
    if (list.children.length + cards.length > 100) {
      previewError.textContent = "El examen admite hasta 100 preguntas en total.";
      return;
    }
    const imported = [];
    for (const [questionIndex, card] of cards.entries()) {
      const selected = card.querySelector("input[type=radio]:checked");
      if (!selected) {
        previewError.textContent = `Selecciona la respuesta correcta de la pregunta ${questionIndex + 1}.`;
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
      imported.push({
        text: card.querySelector("h3").textContent.replace(/^\d+\.\s*/, ""),
        points: "1",
        options: [...card.querySelectorAll("input[type=radio]")].map((radio) => ({
          text: radio.nextElementSibling.textContent,
          correct: radio === selected,
        })),
      });
    }
    for (const question of imported) addQuestion(question);
    refreshQuestionNumbers();
    closeImportPreview();
  });

  document.querySelector("#add-question").addEventListener("click", () => {
    if (list.children.length < 100) addQuestion();
    refreshQuestionNumbers();
  });
  list.addEventListener("click", (event) => {
    if (event.target.closest(".remove-question")) refreshQuestionNumbers();
  });
  for (const question of initial) addQuestion(question);
  if (!initial.length) addQuestion();

  form.addEventListener("submit", (event) => {
    error.textContent = "";
    const questions = [];
    for (const card of list.querySelectorAll(".question-card")) {
      const [prompt, points] = card.querySelectorAll(".question-input-row input");
      const type = card.querySelector(".question-type").value;
      const options = type === "open" ? [] : readOptions(card.querySelector(".option-list"));
      const correct = options.filter((option) => option.correct).length;
      let problem = "";
      if (!prompt.value.trim()) problem = "Escribe el enunciado de cada pregunta.";
      else if (type === "single" && (options.length < 2 || correct !== 1)) problem = "Selección única: al menos dos opciones y exactamente una correcta.";
      else if (type === "multiple" && (options.length < 3 || correct < 1)) problem = "Selección múltiple: al menos tres opciones y una o más correctas.";
      else if (type === "matching" && (options.length < 2 || options.some((o) => !o.text || !o.match))) problem = "Relación: al menos dos parejas completas.";
      if (problem) {
        event.preventDefault();
        error.textContent = problem;
        card.scrollIntoView({ behavior: "smooth", block: "center" });
        return;
      }
      questions.push({ text: prompt.value.trim(), points: points.value, type, options });
    }
    if (!questions.length) {
      event.preventDefault();
      error.textContent = "Agrega al menos una pregunta.";
      return;
    }
    serialized.value = JSON.stringify(questions);
  });
})();