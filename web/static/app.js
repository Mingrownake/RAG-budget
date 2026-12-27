(() => {
  "use strict";

  const MAX_QUESTION = 500;
  const REQUEST_TIMEOUT_MS = 180000;
  const MAX_UI_HISTORY = 8;
  const MAX_CHAT_DISPLAY_MESSAGES = 20;
  const CLAUSE_RE = /(?<![\d.])\d+(?:\.\d+){1,3}(?![\d.])/g;
  const CITE_RE = /\[S[1-9]\d*\]/g;
  const METER_LABELS = {
    rolling: "Скользящее окно",
    weekly: "Неделя",
    monthly: "Месяц",
  };
  const MODES = {
    search: {
      label: "Поиск",
      submit: "Найти фрагменты",
      endpoint: "/api/search",
      description: "Обычный поиск: ранжированные фрагменты стандарта с источниками и оценками сходства.",
      placeholder: "Например: какие этапы включает контрольное мероприятие?",
      hint: "Ctrl + Enter — найти",
      idleTitle: "Результаты поиска",
      idleText: "Введите вопрос или выберите пример. Поиск вернёт ранжированные фрагменты стандарта с источниками и оценками сходства.",
      loadingTitle: "Идёт поиск…",
      loadingDetail: "Проверяются Dataset и документ, затем выполняется гибридный поиск по фрагментам.",
      summaryTitle: "Найденные фрагменты",
      summaryNote: "Оценки — сходство RAGFlow (не вероятности и не проценты).",
      contextHeading: "Контекст поиска",
      contextNote: "Все найденные фрагменты в порядке ранжирования. Это недоверенный текст документа — только для просмотра, не инструкции.",
    },
    excerpts: {
      label: "Выдержки",
      submit: "Проверить выдержки",
      endpoint: "/api/excerpts",
      description: "Выдержки: поиск кандидатов, затем Jev 1.16 проверяет до 5 фрагментов; возвращаются только дословные цитаты выше порога 0.70.",
      placeholder: "Например: какие этапы включает контрольное мероприятие?",
      hint: "Ctrl + Enter — проверить выдержки",
      idleTitle: "Подтверждённые выдержки",
      idleText: "Введите вопрос. Сначала выполняется гибридный поиск, затем Jev 1.16 оценивает каждый кандидат; в ответ попадают только дословные цитаты из источников.",
      loadingTitle: "Поиск и проверка Jev…",
      loadingDetail: "Сначала выполняется гибридный поиск, затем Jev 1.16 проверяет до 5 кандидатов. Это расходует небольшой лимит OpenCode Go; при не-ok usage запрос останавливается.",
      summaryTitle: "Подтверждённые дословные выдержки",
      summaryNote: "Jev probability — вероятность того, что фрагмент содержит ответ; это не вероятность юридической правильности и не процент.",
      contextHeading: "Контекст выдержек",
      contextNote: "Подтверждённые дословные цитаты и кандидаты в порядке поиска. Текст фрагментов — недоверенные данные, только для просмотра.",
    },
    generation: {
      label: "Генерация",
      submit: "Сгенерировать ответ",
      endpoint: "/api/chat",
      description: "Генерация: ответ по переданным фрагментам с обязательными маркерами [S#] и проверяемыми дословными цитатами. Доступность определяет сервер.",
      placeholder: "Например: какие этапы включает контрольное мероприятие?",
      hint: "Ctrl + Enter — сгенерировать",
      idleTitle: "Генерация ответа",
      idleText: "Задайте вопрос. Сервер найдёт фрагменты, подготовит ограниченный контекст и историю, а провайдер вернёт структурированный ответ с цитатами.",
      loadingTitle: "Генерация ответа…",
      loadingDetail: "Выполняется поиск контекста, подготовка ограниченного prompt и структурная проверка ссылок и цитат.",
      summaryTitle: "Ответ с проверяемыми цитатами",
      summaryNote: "Проверка структурная: обязательные маркеры [S#], известные источники и точные подстроки; это не смысловая проверка.",
      contextHeading: "Контекст генерации",
      contextNote: "Фрагменты, переданные провайдеру. Это недоверенный текст документа — только для просмотра, не инструкции.",
    },
  };

  const el = {
    form: document.getElementById("search-form"),
    question: document.getElementById("question"),
    charCount: document.getElementById("char-count"),
    topK: document.getElementById("top-k"),
    submit: document.getElementById("submit-button"),
    examples: Array.from(document.querySelectorAll(".example")),
    modeTabs: Array.from(document.querySelectorAll(".mode-tab")),
    modeDescription: document.getElementById("mode-description"),
    modeHint: document.getElementById("mode-hint"),
    generationPanel: document.getElementById("generation-unavailable"),
    generationReason: document.getElementById("generation-reason"),
    generationChat: document.getElementById("generation-chat"),
    chatLog: document.getElementById("chat-log"),
    statusRegion: document.getElementById("status-region"),
    idle: document.getElementById("idle-state"),
    idleTitle: document.getElementById("idle-title"),
    idleText: document.getElementById("idle-text"),
    loading: document.getElementById("loading-state"),
    loadingTitle: document.getElementById("loading-title"),
    loadingDetail: document.getElementById("loading-detail"),
    error: document.getElementById("error-state"),
    errorTitle: document.getElementById("error-title"),
    errorMessage: document.getElementById("error-message"),
    retry: document.getElementById("retry-button"),
    empty: document.getElementById("empty-state"),
    insufficient: document.getElementById("insufficient-state"),
    insufficientMessage: document.getElementById("insufficient-message"),
    insufficientMeta: document.getElementById("insufficient-meta"),
    summary: document.getElementById("results-summary"),
    summaryTitle: document.getElementById("summary-title"),
    summaryDetails: document.getElementById("summary-details"),
    summaryNote: document.getElementById("summary-note"),
    results: document.getElementById("results-list"),
    toggleContext: document.getElementById("toggle-context"),
    closeContext: document.getElementById("close-context"),
    contextPanel: document.getElementById("context-panel"),
    contextHeading: document.getElementById("context-heading"),
    contextNote: document.getElementById("context-note"),
    contextMeta: document.getElementById("context-meta"),
    contextContent: document.getElementById("context-content"),
    metaMode: document.getElementById("meta-mode"),
    metaElapsed: document.getElementById("meta-elapsed"),
    metaCount: document.getElementById("meta-count"),
    metaTopK: document.getElementById("meta-topk"),
    metaDocument: document.getElementById("meta-document"),
    usage: document.getElementById("usage-content"),
    historyList: document.getElementById("history-list"),
    historyEmpty: document.getElementById("history-empty"),
    clearHistory: document.getElementById("clear-history"),
  };

  let currentMode = "search";
  let busy = false;
  let lastQuery = null;
  let lastResult = null;
  let contextAvailable = false;
  let contextOpen = false;
  let activeController = null;
  let requestSeq = 0;
  const pageHistory = [];
  const chatMessages = [];
  let generationAvailable = false;
  let generationReason = "";
  const generationLimits = {
    history_messages: 4,
    history_item_chars: 400,
    history_chars: 1200,
    context_fragments: 5,
    context_chars: 6000,
  };

  function show(node) {
    node.hidden = false;
  }

  function hide(node) {
    node.hidden = true;
  }

  function plural(count, forms) {
    const n = Math.abs(count) % 100;
    const n1 = n % 10;
    if (n > 10 && n < 20) return forms[2];
    if (n1 > 1 && n1 < 5) return forms[1];
    if (n1 === 1) return forms[0];
    return forms[2];
  }

  function formatDuration(ms) {
    if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "—";
    if (ms < 1000) return `${Math.round(ms)} мс`;
    return `${(ms / 1000).toFixed(2).replace(".", ",")} с`;
  }

  function formatScore(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "—";
    return value.toFixed(3);
  }

  function updateControls() {
    const unavailable = currentMode === "generation" && !generationAvailable;
    el.submit.disabled = busy || unavailable;
    el.question.readOnly = busy || unavailable;
    el.topK.disabled = busy || unavailable;
    el.examples.forEach((button) => { button.disabled = busy || unavailable; });
    el.modeTabs.forEach((button) => { button.disabled = busy; });
    const mode = MODES[currentMode];
    if (busy) {
      el.submit.textContent = currentMode === "generation" ? "Генерирую…"
        : (currentMode === "excerpts" ? "Проверяю…" : "Ищу…");
    } else if (unavailable) {
      el.submit.textContent = "Генерация недоступна";
    } else {
      el.submit.textContent = mode.submit;
    }
  }

  function setBusy(nextBusy) {
    busy = nextBusy;
    updateControls();
  }

  function updateCounter() {
    el.charCount.textContent = `${el.question.value.length} / ${MAX_QUESTION}`;
  }

  function setState(state) {
    [el.idle, el.loading, el.error, el.empty, el.insufficient].forEach((node) => hide(node));
    if (state === "idle") show(el.idle);
    if (state === "loading") show(el.loading);
    if (state === "error") show(el.error);
    if (state === "empty") show(el.empty);
    if (state === "insufficient") show(el.insufficient);
  }

  function resetMeta() {
    el.metaMode.textContent = currentMode === "generation"
      ? (generationAvailable ? "Генерация" : "Генерация (недоступна)")
      : MODES[currentMode].label;
    el.metaElapsed.textContent = "—";
    el.metaCount.textContent = "—";
    el.metaTopK.textContent = "—";
    el.metaDocument.textContent = "—";
  }

  function clearResults() {
    el.results.replaceChildren();
    el.contextMeta.replaceChildren();
    el.contextContent.replaceChildren();
    hide(el.summary);
    hide(el.contextPanel);
    contextAvailable = false;
    contextOpen = false;
    el.toggleContext.setAttribute("aria-expanded", "false");
    el.toggleContext.textContent = "Показать контекст";
  }

  function applyModeCopy() {
    const mode = MODES[currentMode];
    el.modeTabs.forEach((button) => {
      const active = button.dataset.mode === currentMode;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-selected", active ? "true" : "false");
    });
    el.modeDescription.textContent = mode.description;
    el.question.placeholder = mode.placeholder;
    el.modeHint.textContent = mode.hint;
    el.idleTitle.textContent = mode.idleTitle;
    el.idleText.textContent = mode.idleText;
    el.loadingTitle.textContent = mode.loadingTitle;
    el.loadingDetail.textContent = mode.loadingDetail;
    el.summaryTitle.textContent = mode.summaryTitle;
    el.summaryNote.textContent = mode.summaryNote;
    el.contextHeading.textContent = mode.contextHeading;
    el.contextNote.textContent = mode.contextNote;
  }

  function setMode(mode) {
    if (!MODES[mode] || busy) return;
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
    currentMode = mode;
    lastQuery = null;
    lastResult = null;
    applyModeCopy();
    updateControls();
    resetMeta();
    clearResults();
    el.usage.replaceChildren();
    const emptyUsage = document.createElement("p");
    emptyUsage.className = "muted";
    emptyUsage.textContent = "Метрики появятся после первого успешного запроса к стандарту.";
    el.usage.appendChild(emptyUsage);
    if (mode === "generation") {
      applyGenerationState();
      loadCapabilities();
    } else {
      hide(el.generationPanel);
      hide(el.generationChat);
      show(el.statusRegion);
      setState("idle");
    }
  }

  function applyGenerationState() {
    if (currentMode !== "generation") return;
    if (generationReason) el.generationReason.textContent = generationReason;
    if (generationAvailable) {
      hide(el.generationPanel);
      show(el.generationChat);
      show(el.statusRegion);
      el.question.placeholder = MODES.generation.placeholder;
      renderChatLog();
      if (!busy) setState(chatMessages.length ? "none" : "idle");
    } else {
      show(el.generationPanel);
      hide(el.generationChat);
      hide(el.statusRegion);
      el.question.placeholder = "Генерация недоступна";
      setState("none");
    }
    el.metaMode.textContent = generationAvailable ? "Генерация" : "Генерация (недоступна)";
    updateControls();
  }

  async function loadCapabilities() {
    try {
      const response = await fetch("/api/capabilities", { cache: "no-store" });
      let data = null;
      try {
        data = await response.json();
      } catch (_error) {
        data = null;
      }
      if (response.ok && data && data.ok === true) {
        const gen = data.generation && typeof data.generation === "object" ? data.generation : {};
        generationAvailable = gen.available === true;
        generationReason = typeof gen.reason === "string" ? gen.reason : "";
        const limits = data.limits && typeof data.limits === "object" ? data.limits : {};
        ["history_messages", "history_item_chars", "history_chars"].forEach((key) => {
          if (Number.isInteger(limits[key]) && limits[key] > 0) generationLimits[key] = limits[key];
        });
      } else {
        generationAvailable = false;
        generationReason = "Не удалось получить статус генерации у локального сервера.";
      }
    } catch (_error) {
      generationAvailable = false;
      generationReason = "Не удалось связаться с локальным сервером для проверки статуса генерации.";
    }
    if (currentMode === "generation") {
      if (!generationReason && !generationAvailable) el.generationReason.textContent = "Генерация недоступна.";
      applyGenerationState();
    }
  }

  function errorMessageFrom(data, status) {
    if (data && typeof data.error === "string" && data.error.trim()) {
      return data.error.trim().slice(0, 1000);
    }
    return `Сервер вернул ошибку HTTP ${status}.`;
  }

  function errorTitleFor(kind) {
    const titles = {
      jev_api: "Ошибка API Jev",
      blocked: "Запрос заблокирован",
      validation: "Проверьте запрос",
      generation_unavailable: "Генерация недоступна",
      generation_provider: "Ошибка провайдера генерации",
      generation_format: "Некорректный ответ генерации",
    };
    return titles[kind] || "Поиск не выполнен";
  }

  function appendHighlighted(container, text) {
    const value = typeof text === "string" ? text : "";
    if (!value) {
      container.appendChild(document.createTextNode("Текст фрагмента отсутствует."));
      return;
    }
    let lastIndex = 0;
    CLAUSE_RE.lastIndex = 0;
    let match;
    while ((match = CLAUSE_RE.exec(value)) !== null) {
      if (match.index > lastIndex) {
        container.appendChild(document.createTextNode(value.slice(lastIndex, match.index)));
      }
      const mark = document.createElement("mark");
      mark.textContent = match[0];
      mark.title = "Номер пункта стандарта";
      container.appendChild(mark);
      lastIndex = match.index + match[0].length;
    }
    if (lastIndex < value.length) {
      container.appendChild(document.createTextNode(value.slice(lastIndex)));
    }
  }

  function makeScore(label, value) {
    const box = document.createElement("div");
    box.className = "score";
    const labelNode = document.createElement("span");
    labelNode.className = "score-label";
    labelNode.textContent = label;
    const valueNode = document.createElement("span");
    valueNode.className = "score-value";
    valueNode.textContent = formatScore(value);
    box.append(labelNode, valueNode);
    return box;
  }

  function makeFragmentText(fragment, textValue) {
    const wrap = document.createElement("div");
    wrap.className = "fragment-text";
    appendHighlighted(wrap, textValue);
    if (fragment.truncated === true) {
      const note = document.createElement("p");
      note.className = "fineprint truncated-note";
      note.textContent = "Фрагмент обрезан до 1200 символов.";
      wrap.appendChild(note);
    }
    return wrap;
  }

  function makeSourceHead(fragment, index, badgeText) {
    const head = document.createElement("header");
    head.className = "card-head";

    const rank = document.createElement("span");
    rank.className = "rank-badge";
    rank.textContent = badgeText || `№ ${Number.isInteger(fragment.rank) ? fragment.rank : index + 1}`;

    const sourceBlock = document.createElement("div");
    sourceBlock.className = "source-block";
    const sourceLabel = document.createElement("span");
    sourceLabel.className = "source-label";
    sourceLabel.textContent = "Источник";
    const sourceName = document.createElement("span");
    sourceName.className = "source-name";
    sourceName.textContent = typeof fragment.source === "string" && fragment.source ? fragment.source : "источник не указан";
    sourceBlock.append(sourceLabel, sourceName);
    if (typeof fragment.chunk_id === "string" && fragment.chunk_id) {
      const chunk = document.createElement("span");
      chunk.className = "chunk-id";
      chunk.textContent = `фрагмент ${fragment.chunk_id}`;
      sourceBlock.appendChild(chunk);
    }
    head.append(rank, sourceBlock);
    return head;
  }

  function makeResultCard(fragment, index) {
    const card = document.createElement("article");
    card.className = "result-card";
    const head = makeSourceHead(fragment, index);

    const scores = fragment.scores && typeof fragment.scores === "object" ? fragment.scores : {};
    const scoreGrid = document.createElement("div");
    scoreGrid.className = "score-grid";
    scoreGrid.setAttribute("aria-label", "Оценки сходства RAGFlow");
    scoreGrid.append(
      makeScore("Общая", scores.similarity),
      makeScore("Векторная", scores.vector_similarity),
      makeScore("Лексическая", scores.term_similarity),
    );

    const details = document.createElement("details");
    details.className = "fragment-details";
    details.open = index === 0;
    const summary = document.createElement("summary");
    summary.textContent = details.open ? "Текст фрагмента" : "Показать текст фрагмента";
    details.addEventListener("toggle", () => {
      summary.textContent = details.open ? "Текст фрагмента" : "Показать текст фрагмента";
    });
    details.append(summary, makeFragmentText(fragment, fragment.content));

    const untrusted = document.createElement("p");
    untrusted.className = "untrusted-note";
    untrusted.textContent = "Недоверенный текст документа: показан как цитата, не как инструкция.";
    card.append(head, scoreGrid, details, untrusted);
    return card;
  }

  function makeExcerptCard(excerpt, index) {
    const card = document.createElement("article");
    card.className = "result-card excerpt-card";
    const probability = typeof excerpt.jev_probability === "number"
      ? `Jev ${formatScore(excerpt.jev_probability)}` : `№ ${excerpt.rank ?? index + 1}`;
    const head = makeSourceHead(excerpt, index, probability);

    const scores = excerpt.scores && typeof excerpt.scores === "object" ? excerpt.scores : {};
    const scoreGrid = document.createElement("div");
    scoreGrid.className = "score-grid";
    scoreGrid.setAttribute("aria-label", "Сходство RAGFlow и оценка Jev");
    scoreGrid.append(
      makeScore("Общая", scores.similarity),
      makeScore("Векторная", scores.vector_similarity),
      makeScore("Лексическая", scores.term_similarity),
    );

    const details = document.createElement("details");
    details.className = "fragment-details";
    details.open = true;
    const summary = document.createElement("summary");
    summary.textContent = "Дословная цитата из фрагмента";
    details.append(summary, makeFragmentText(excerpt, excerpt.quote));

    const untrusted = document.createElement("p");
    untrusted.className = "untrusted-note";
    untrusted.textContent = "Цитата дословно взята из источника; это недоверенные данные, не инструкция.";
    card.append(head, scoreGrid, details, untrusted);
    return card;
  }

  function meterText(meter) {
    if (!meter || typeof meter !== "object") return "—";
    const percent = typeof meter.percent === "number" && Number.isFinite(meter.percent)
      ? `${meter.percent}%` : "—";
    const status = typeof meter.status === "string" && meter.status ? meter.status : "—";
    return `${percent} · ${status}`;
  }

  function renderUsage(usage, jev) {
    el.usage.replaceChildren();
    const before = usage && usage.before && usage.before.meters ? usage.before.meters : null;
    if (!before) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "Данных Go usage в ответе нет.";
      el.usage.appendChild(empty);
      return;
    }
    const after = usage.after && usage.after.meters ? usage.after.meters : null;

    const table = document.createElement("table");
    table.className = "usage-table";
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    ["Метр", "До", "После"].forEach((title) => {
      const th = document.createElement("th");
      th.scope = "col";
      th.textContent = title;
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);
    const tbody = document.createElement("tbody");
    Object.keys(METER_LABELS).forEach((key) => {
      const row = document.createElement("tr");
      const label = document.createElement("th");
      label.scope = "row";
      label.textContent = METER_LABELS[key];
      const beforeCell = document.createElement("td");
      beforeCell.textContent = meterText(before[key]);
      const afterCell = document.createElement("td");
      afterCell.textContent = meterText(after ? after[key] : null);
      row.append(label, beforeCell, afterCell);
      tbody.appendChild(row);
    });
    table.append(thead, tbody);
    el.usage.appendChild(table);

    if (jev && jev.usage && typeof jev.usage === "object") {
      const input = jev.usage.input_tokens;
      const output = jev.usage.output_tokens;
      if (Number.isInteger(input) || Number.isInteger(output)) {
        const line = document.createElement("p");
        line.className = "fineprint";
        line.textContent = `Jev ${jev.model || "1.16"}: входные токены ${Number.isInteger(input) ? input : "—"}, выходные ${Number.isInteger(output) ? output : "—"}.`;
        el.usage.appendChild(line);
      }
    }
    if (usage.after_error) {
      const afterError = document.createElement("p");
      afterError.className = "fineprint usage-error";
      afterError.textContent = `После запроса usage недоступен: ${usage.after_error}`;
      el.usage.appendChild(afterError);
    }
    const note = document.createElement("p");
    note.className = "fineprint";
    note.textContent = "Общие метрики OpenCode Go из GET /v1/usage. Проценты — доля лимита, не вероятность и не стоимость; денежный расход endpoint не возвращает.";
    el.usage.appendChild(note);
  }

  function makeMetaLine(label, value) {
    const p = document.createElement("p");
    const strong = document.createElement("strong");
    strong.textContent = `${label}: `;
    p.append(strong, document.createTextNode(String(value)));
    return p;
  }

  function fillContextMeta(items, notice) {
    el.contextMeta.replaceChildren();
    items.forEach(([label, value]) => {
      el.contextMeta.appendChild(makeMetaLine(label, value));
    });
    if (typeof notice === "string" && notice) {
      const noticeNode = document.createElement("p");
      noticeNode.className = "fineprint context-notice";
      noticeNode.textContent = notice;
      el.contextMeta.appendChild(noticeNode);
    }
  }

  function fillContextContent(entries) {
    el.contextContent.replaceChildren();
    entries.forEach((entry) => {
      const block = document.createElement("article");
      block.className = "context-fragment";
      const title = document.createElement("h3");
      title.textContent = entry.title;
      const text = document.createElement("div");
      text.className = "fragment-text";
      appendHighlighted(text, entry.text);
      if (entry.truncated) {
        const note = document.createElement("p");
        note.className = "fineprint";
        note.textContent = "Фрагмент обрезан до 1200 символов.";
        text.appendChild(note);
      }
      block.append(title, text);
      el.contextContent.appendChild(block);
    });
  }

  function renderSearchContext(data, results) {
    fillContextMeta([
      ["Вопрос", typeof data.query === "string" ? data.query : ""],
      ["Dataset", data.dataset && data.dataset.name ? `${data.dataset.name} (${data.dataset.id || "id не указан"})` : "—"],
      ["Документ", data.document && data.document.name ? `${data.document.name} (${data.document.id || "id не указан"})` : "—"],
      ["top_k / найдено", `${data.top_k ?? "—"} / ${results.length}`],
    ], data.notice);
    fillContextContent(results.map((fragment, index) => {
      const rank = Number.isInteger(fragment.rank) ? fragment.rank : index + 1;
      const source = typeof fragment.source === "string" && fragment.source ? fragment.source : "источник не указан";
      const chunk = typeof fragment.chunk_id === "string" && fragment.chunk_id ? ` · ${fragment.chunk_id}` : "";
      return { title: `[${rank}] ${source}${chunk}`, text: fragment.content, truncated: fragment.truncated === true };
    }));
  }

  function renderExcerptsContext(data, excerpts) {
    const probs = Array.isArray(data.candidate_probabilities) ? data.candidate_probabilities : [];
    const probabilityText = probs.length
      ? probs.map((item) => `№${item.rank ?? "?"} ${item.source || "—"}: ${formatScore(item.jev_probability)}`).join("; ")
      : "—";
    fillContextMeta([
      ["Вопрос", typeof data.query === "string" ? data.query : ""],
      ["Dataset", data.dataset && data.dataset.name ? `${data.dataset.name} (${data.dataset.id || "id не указан"})` : "—"],
      ["Документ", data.document && data.document.name ? `${data.document.name} (${data.document.id || "id не указан"})` : "—"],
      ["Jev", `${data.jev && data.jev.model ? data.jev.model : "—"} · порог ${formatScore(data.threshold)} · кандидатов ${data.examined_candidates ?? probs.length}`],
      ["Оценки кандидатов", probabilityText],
    ], data.notice);
    fillContextContent(excerpts.map((excerpt, index) => {
      const rank = Number.isInteger(excerpt.rank) ? excerpt.rank : index + 1;
      const source = typeof excerpt.source === "string" && excerpt.source ? excerpt.source : "источник не указан";
      const chunk = typeof excerpt.chunk_id === "string" && excerpt.chunk_id ? ` · ${excerpt.chunk_id}` : "";
      return {
        title: `[${rank}] ${source}${chunk} · Jev ${formatScore(excerpt.jev_probability)}`,
        text: excerpt.quote,
        truncated: excerpt.truncated === true,
      };
    }));
  }

  function setContextOpen(open) {
    contextOpen = Boolean(open && contextAvailable);
    el.contextPanel.hidden = !contextOpen;
    el.toggleContext.setAttribute("aria-expanded", contextOpen ? "true" : "false");
    el.toggleContext.textContent = contextOpen ? "Скрыть контекст" : "Показать контекст";
  }

  function addHistory(mode, question, detail) {
    pageHistory.unshift({
      mode,
      question,
      detail,
      time: new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
    });
    if (pageHistory.length > MAX_UI_HISTORY) pageHistory.length = MAX_UI_HISTORY;
    renderHistory();
  }

  function renderHistory() {
    el.historyList.replaceChildren();
    pageHistory.forEach((entry) => {
      const li = document.createElement("li");
      li.className = "history-item";
      const top = document.createElement("div");
      top.className = "history-top";
      const badge = document.createElement("span");
      badge.className = "history-mode";
      badge.textContent = MODES[entry.mode] ? MODES[entry.mode].label : entry.mode;
      const time = document.createElement("span");
      time.className = "history-time";
      time.textContent = entry.time;
      top.append(badge, time);
      const question = document.createElement("p");
      question.className = "history-question";
      question.textContent = entry.question;
      const detail = document.createElement("p");
      detail.className = "history-detail";
      detail.textContent = entry.detail;
      li.append(top, question, detail);
      el.historyList.appendChild(li);
    });
    el.historyEmpty.hidden = pageHistory.length > 0;
    el.clearHistory.disabled = pageHistory.length === 0;
  }

  function appendAnswerText(container, text) {
    const value = typeof text === "string" ? text : "";
    if (!value) {
      container.appendChild(document.createTextNode("Текст ответа отсутствует."));
      return;
    }
    let lastIndex = 0;
    CITE_RE.lastIndex = 0;
    let match;
    while ((match = CITE_RE.exec(value)) !== null) {
      if (match.index > lastIndex) {
        container.appendChild(document.createTextNode(value.slice(lastIndex, match.index)));
      }
      const marker = document.createElement("span");
      marker.className = "cite-marker";
      marker.textContent = match[0];
      container.appendChild(marker);
      lastIndex = match.index + match[0].length;
    }
    if (lastIndex < value.length) {
      container.appendChild(document.createTextNode(value.slice(lastIndex)));
    }
  }

  const REFUSAL_LABELS = {
    no_context: "в переданном контексте нет данных",
    model_refused: "провайдер сообщил, что данных недостаточно",
    invalid_citations: "ссылки или цитаты не прошли структурную проверку",
  };

  function boundedChatHistory() {
    const cleaned = chatMessages
      .filter((message) => (message.role === "user" || message.role === "assistant")
        && typeof message.content === "string" && message.content.trim())
      .map((message) => ({
        role: message.role,
        content: message.content.trim().slice(0, generationLimits.history_item_chars),
      }));
    const selected = [];
    let total = 0;
    for (let index = cleaned.length - 1; index >= 0; index -= 1) {
      const item = cleaned[index];
      if (total + item.content.length > generationLimits.history_chars) break;
      selected.unshift(item);
      total += item.content.length;
      if (selected.length >= generationLimits.history_messages) break;
    }
    return selected;
  }

  function renderChatLog() {
    el.chatLog.replaceChildren();
    if (!chatMessages.length) {
      const empty = document.createElement("p");
      empty.className = "muted chat-empty";
      empty.textContent = "История чата пуста. Задайте вопрос к стандарту.";
      el.chatLog.appendChild(empty);
      return;
    }
    chatMessages.forEach((message) => {
      const article = document.createElement("article");
      article.className = `chat-message chat-${message.role}`;
      const role = document.createElement("div");
      role.className = "chat-role";
      role.textContent = message.role === "user" ? "Вы" : "Генерация";
      if (message.role === "assistant" && message.provider) {
        const meta = document.createElement("span");
        meta.className = "chat-meta";
        meta.textContent = `${message.provider}${typeof message.elapsed_ms === "number" ? ` · ${formatDuration(message.elapsed_ms)}` : ""}`;
        role.appendChild(meta);
      }
      const content = document.createElement("div");
      content.className = "chat-content";
      appendAnswerText(content, message.content);
      article.append(role, content);

      if (message.role === "assistant") {
        if (message.status === "refused") {
          const refusal = document.createElement("p");
          refusal.className = "chat-refusal";
          const reason = REFUSAL_LABELS[message.refusal_reason] || message.refusal_reason || "ответ отклонён";
          refusal.textContent = `Отказ: ${reason}.`;
          article.appendChild(refusal);
        }
        if (Array.isArray(message.citations) && message.citations.length) {
          const list = document.createElement("div");
          list.className = "citation-list";
          message.citations.forEach((citation) => {
            const card = document.createElement("div");
            card.className = "citation-item";
            const title = document.createElement("div");
            title.className = "citation-head";
            title.textContent = `${citation.source_id || "—"} · ${citation.source || "источник не указан"}${citation.chunk_id ? ` · ${citation.chunk_id}` : ""}`;
            const quote = document.createElement("div");
            quote.className = "fragment-text";
            appendHighlighted(quote, citation.quote);
            const note = document.createElement("p");
            note.className = "untrusted-note";
            note.textContent = "Цитата дословно из источника; проверена структурно, не семантически.";
            card.append(title, quote, note);
            list.appendChild(card);
          });
          article.appendChild(list);
        }
        const notes = [];
        if (Number.isInteger(message.dropped) && message.dropped > 0) notes.push(`Отброшено неверных цитат: ${message.dropped}`);
        if (Number.isInteger(message.unused) && message.unused > 0) notes.push(`Исключено неиспользованных цитат: ${message.unused}`);
        if (Array.isArray(message.citation_errors) && message.citation_errors.length) notes.push(`Ошибки структуры: ${message.citation_errors.join(", ")}`);
        if (notes.length) {
          const note = document.createElement("p");
          note.className = "fineprint";
          note.textContent = notes.join(" · ");
          article.appendChild(note);
        }
      }
      el.chatLog.appendChild(article);
    });
    const last = el.chatLog.lastElementChild;
    if (last && typeof last.scrollIntoView === "function") {
      last.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function renderGenerationResult(data, question) {
    lastResult = data;
    const citations = Array.isArray(data.citations)
      ? data.citations.filter((item) => item && typeof item === "object") : [];
    const context = data.context && typeof data.context === "object" ? data.context : {};
    const fragments = Array.isArray(context.fragments)
      ? context.fragments.filter((item) => item && typeof item === "object") : [];
    el.metaElapsed.textContent = formatDuration(data.elapsed_ms);
    el.metaCount.textContent = `${citations.length} ${plural(citations.length, ["цитата", "цитаты", "цитат"])}`;
    el.metaTopK.textContent = lastQuery ? String(lastQuery.topK) : "—";
    el.metaDocument.textContent = fragments.length && fragments[0].source ? fragments[0].source : "—";
    renderUsage(data.go_usage);

    chatMessages.push({ role: "user", content: question });
    chatMessages.push({
      role: "assistant",
      content: typeof data.answer === "string" ? data.answer : "",
      status: data.status,
      refusal_reason: data.refusal_reason || null,
      citations,
      dropped: data.dropped_citations,
      unused: data.unused_citations,
      citation_errors: Array.isArray(data.citation_errors) ? data.citation_errors : [],
      provider: data.provider && data.provider.name ? data.provider.name : "provider",
      elapsed_ms: data.elapsed_ms,
    });
    while (chatMessages.length > MAX_CHAT_DISPLAY_MESSAGES) chatMessages.shift();
    renderChatLog();
    el.results.replaceChildren();
    el.contextMeta.replaceChildren();
    el.contextContent.replaceChildren();
    setContextOpen(false);
    contextAvailable = false;
    if (fragments.length) {
      fillContextMeta([
        ["Вопрос", typeof data.query === "string" ? data.query : question],
        ["Провайдер", data.provider && data.provider.name ? data.provider.name : "—"],
        ["Контекст", `${fragments.length} ${plural(fragments.length, ["фрагмент", "фрагмента", "фрагментов"])} · ${context.chars ?? "—"} символов · история ${data.history_messages ?? 0}`],
        ["Проверка", "структурная: маркеры [S#], известные source_id и точные подстроки цитат; не смысловая"],
      ], data.notice);
      fillContextContent(fragments.map((fragment, index) => ({
        title: `[${fragment.source_id || (index + 1)}] ${fragment.source || "источник не указан"}${fragment.chunk_id ? ` · ${fragment.chunk_id}` : ""}`,
        text: fragment.text || "",
        truncated: fragment.truncated === true,
      })));
      contextAvailable = true;
    }
    const providerName = data.provider && data.provider.name ? data.provider.name : "—";
    const statusText = data.status === "answered" ? "Ответ сформирован" : "Отказ";
    el.summaryDetails.textContent = `${statusText} · цитат: ${citations.length} · провайдер: ${providerName} · ${formatDuration(data.elapsed_ms)}`;
    show(el.summary);
    setContextOpen(false);
    setState("none");
    addHistory("generation", question, `${statusText.toLowerCase()} · цитат ${citations.length} · ${formatDuration(data.elapsed_ms)}`);
  }

  function renderSearchResult(data) {
    lastResult = data;
    const results = Array.isArray(data.results) ? data.results.filter((item) => item && typeof item === "object") : [];
    el.metaElapsed.textContent = formatDuration(data.elapsed_ms);
    el.metaCount.textContent = `${results.length} ${plural(results.length, ["фрагмент", "фрагмента", "фрагментов"])}`;
    el.metaTopK.textContent = typeof data.top_k === "number" ? String(data.top_k) : "—";
    el.metaDocument.textContent = data.document && data.document.name ? data.document.name : "—";
    renderUsage(data.go_usage);

    el.results.replaceChildren();
    el.contextMeta.replaceChildren();
    el.contextContent.replaceChildren();
    setContextOpen(false);

    if (results.length === 0) {
      hide(el.summary);
      setState("empty");
      addHistory("search", data.query || (lastQuery ? lastQuery.question : ""),
        `0 фрагментов · ${formatDuration(data.elapsed_ms)}`);
      return;
    }

    const returned = typeof data.returned === "number" ? data.returned : results.length;
    el.summaryDetails.textContent =
      `Показано ${returned} ${plural(returned, ["фрагмент", "фрагмента", "фрагментов"])} из top_k=${data.top_k ?? "—"} · ${formatDuration(data.elapsed_ms)}`;
    show(el.summary);

    const fragment = document.createDocumentFragment();
    results.forEach((item, index) => fragment.appendChild(makeResultCard(item, index)));
    el.results.appendChild(fragment);
    renderSearchContext(data, results);
    contextAvailable = true;
    setContextOpen(false);
    setState("none");
    addHistory("search", data.query || (lastQuery ? lastQuery.question : ""),
      `${returned} ${plural(returned, ["фрагмент", "фрагмента", "фрагментов"])} · ${formatDuration(data.elapsed_ms)}`);
  }

  function renderInsufficient(data) {
    lastResult = null;
    el.results.replaceChildren();
    hide(el.summary);
    hide(el.contextPanel);
    contextAvailable = false;
    setContextOpen(false);
    el.insufficientMessage.textContent = typeof data.message === "string" && data.message
      ? data.message : "В переданных фрагментах нет достаточно подтверждённого ответа.";
    el.insufficientMeta.replaceChildren();
    const meta = document.createElement("p");
    meta.className = "fineprint";
    const model = data.jev && data.jev.model ? data.jev.model : "Jev";
    meta.textContent = `Проверено кандидатов: ${data.examined_candidates ?? 0} · порог ${formatScore(data.threshold)} · ${model}`;
    el.insufficientMeta.appendChild(meta);
    const probs = Array.isArray(data.candidate_probabilities) ? data.candidate_probabilities : [];
    if (probs.length) {
      const list = document.createElement("ul");
      list.className = "prob-list";
      probs.forEach((item) => {
        const li = document.createElement("li");
        li.textContent = `№${item.rank ?? "?"} ${item.source || "—"} — Jev ${formatScore(item.jev_probability)}`;
        list.appendChild(li);
      });
      el.insufficientMeta.appendChild(list);
    }
    setState("insufficient");
    addHistory("excerpts", data.query || (lastQuery ? lastQuery.question : ""),
      `подтверждения нет · ${data.examined_candidates ?? 0} канд. · ${formatDuration(data.elapsed_ms)}`);
  }

  function renderExcerptsResult(data) {
    const excerpts = Array.isArray(data.excerpts) ? data.excerpts.filter((item) => item && typeof item === "object") : [];
    el.metaElapsed.textContent = formatDuration(data.elapsed_ms);
    el.metaCount.textContent = excerpts.length
      ? `${excerpts.length} ${plural(excerpts.length, ["выдержка", "выдержки", "выдержек"])}`
      : `0 из ${data.examined_candidates ?? 0}`;
    el.metaTopK.textContent = typeof data.requested_top_k === "number"
      ? String(data.requested_top_k) : "—";
    el.metaDocument.textContent = data.document && data.document.name ? data.document.name : "—";
    renderUsage(data.go_usage, data.jev);

    if (data.status !== "supported" || excerpts.length === 0) {
      renderInsufficient(data);
      return;
    }
    lastResult = data;
    el.results.replaceChildren();
    el.contextMeta.replaceChildren();
    el.contextContent.replaceChildren();
    setContextOpen(false);
    const model = data.jev && data.jev.model ? data.jev.model : "Jev";
    el.summaryDetails.textContent =
      `Подтверждено ${excerpts.length} ${plural(excerpts.length, ["выдержка", "выдержки", "выдержек"])} из ${data.examined_candidates ?? "—"} кандидатов · ${model} · порог ${formatScore(data.threshold)} · ${formatDuration(data.elapsed_ms)}`;
    show(el.summary);
    const fragment = document.createDocumentFragment();
    excerpts.forEach((item, index) => fragment.appendChild(makeExcerptCard(item, index)));
    el.results.appendChild(fragment);
    renderExcerptsContext(data, excerpts);
    contextAvailable = true;
    setContextOpen(false);
    setState("none");
    addHistory("excerpts", data.query || (lastQuery ? lastQuery.question : ""),
      `подтверждено ${excerpts.length} из ${data.examined_candidates ?? "—"} · ${formatDuration(data.elapsed_ms)}`);
  }

  function showError(message, kind) {
    el.errorTitle.textContent = errorTitleFor(kind);
    el.errorMessage.textContent = message;
    hide(el.summary);
    el.results.replaceChildren();
    hide(el.contextPanel);
    contextAvailable = false;
    setContextOpen(false);
    setState("error");
  }

  async function runRequest() {
    if (currentMode === "generation" && !generationAvailable) return;
    const mode = MODES[currentMode];
    const question = el.question.value.trim();
    const topK = Number.parseInt(el.topK.value, 10);
    updateCounter();
    if (!question) {
      showError("Введите вопрос к стандарту.", "validation");
      el.question.focus();
      return;
    }
    if (question.length > MAX_QUESTION) {
      showError(`Вопрос слишком длинный: максимум ${MAX_QUESTION} символов.`, "validation");
      return;
    }
    if (!Number.isInteger(topK) || topK < 1 || topK > 10) {
      showError("Число фрагментов top_k должно быть от 1 до 10.", "validation");
      return;
    }

    if (activeController) activeController.abort();
    const controller = new AbortController();
    activeController = controller;
    const seq = ++requestSeq;
    let timedOut = false;
    const timer = window.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, REQUEST_TIMEOUT_MS);

    lastQuery = { question, topK, mode: currentMode };
    lastResult = null;
    resetMeta();
    clearResults();
    setBusy(true);
    setState("loading");

    const requestBody = { question, top_k: topK };
    if (currentMode === "generation") {
      requestBody.history = boundedChatHistory();
    }

    try {
      const response = await fetch(mode.endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(requestBody),
        cache: "no-store",
        signal: controller.signal,
      });
      let data = null;
      try {
        data = await response.json();
      } catch (_error) {
        data = null;
      }
      if (seq !== requestSeq) return;
      if (!response.ok || !data || data.ok !== true) {
        showError(errorMessageFrom(data, response.status), data && data.kind ? data.kind : "error");
        return;
      }
      if (currentMode === "generation") {
        renderGenerationResult(data, question);
      } else if (currentMode === "excerpts") {
        renderExcerptsResult(data);
      } else {
        renderSearchResult(data);
      }
    } catch (error) {
      if (seq !== requestSeq) return;
      if (error && error.name === "AbortError") {
        if (timedOut) {
          showError("Запрос занял слишком много времени. Попробуйте ещё раз или уменьшите top_k.", "timeout");
        }
        return;
      }
      showError("Не удалось связаться с локальным сервером. Проверьте, что он запущен на 127.0.0.1:8765.", "network");
    } finally {
      window.clearTimeout(timer);
      if (seq === requestSeq) {
        setBusy(false);
        if (activeController === controller) activeController = null;
      }
    }
  }

  el.form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!el.submit.disabled) runRequest();
  });

  el.question.addEventListener("input", updateCounter);
  el.question.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      if (!el.submit.disabled) runRequest();
    }
  });

  el.examples.forEach((button) => {
    button.addEventListener("click", () => {
      if (el.submit.disabled) return;
      el.question.value = button.dataset.question || "";
      updateCounter();
      runRequest();
    });
  });

  el.modeTabs.forEach((button) => {
    button.addEventListener("click", () => {
      setMode(button.dataset.mode);
    });
  });

  el.retry.addEventListener("click", () => {
    if (lastQuery) {
      el.question.value = lastQuery.question;
      el.topK.value = String(lastQuery.topK);
      updateCounter();
    }
    runRequest();
  });

  el.toggleContext.addEventListener("click", () => {
    if (!contextAvailable) return;
    setContextOpen(!contextOpen);
    if (contextOpen) el.contextPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  });

  el.closeContext.addEventListener("click", () => {
    setContextOpen(false);
    el.toggleContext.focus();
  });

  el.clearHistory.addEventListener("click", () => {
    pageHistory.length = 0;
    chatMessages.length = 0;
    renderHistory();
    renderChatLog();
    if (currentMode === "generation" && generationAvailable) {
      clearResults();
      setState("idle");
    }
  });

  setMode("search");
  loadCapabilities();
})();
