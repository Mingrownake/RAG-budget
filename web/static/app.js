(() => {
  "use strict";

  const MAX_QUESTION = 500;
  const REQUEST_TIMEOUT_MS = 120000;
  const CLAUSE_RE = /(?<![\d.])\d+(?:\.\d+){1,3}(?![\d.])/g;
  const METER_LABELS = {
    rolling: "Скользящее окно",
    weekly: "Неделя",
    monthly: "Месяц",
  };

  const el = {
    form: document.getElementById("search-form"),
    question: document.getElementById("question"),
    charCount: document.getElementById("char-count"),
    topK: document.getElementById("top-k"),
    submit: document.getElementById("submit-button"),
    examples: Array.from(document.querySelectorAll(".example")),
    idle: document.getElementById("idle-state"),
    loading: document.getElementById("loading-state"),
    error: document.getElementById("error-state"),
    errorMessage: document.getElementById("error-message"),
    retry: document.getElementById("retry-button"),
    empty: document.getElementById("empty-state"),
    summary: document.getElementById("results-summary"),
    summaryDetails: document.getElementById("summary-details"),
    results: document.getElementById("results-list"),
    toggleContext: document.getElementById("toggle-context"),
    closeContext: document.getElementById("close-context"),
    contextPanel: document.getElementById("context-panel"),
    contextMeta: document.getElementById("context-meta"),
    contextContent: document.getElementById("context-content"),
    metaElapsed: document.getElementById("meta-elapsed"),
    metaCount: document.getElementById("meta-count"),
    metaTopK: document.getElementById("meta-topk"),
    metaDocument: document.getElementById("meta-document"),
    usage: document.getElementById("usage-content"),
  };

  let lastQuery = null;
  let lastResult = null;
  let activeController = null;
  let requestSeq = 0;
  let contextOpen = false;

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

  function setState(state) {
    [el.idle, el.loading, el.error, el.empty].forEach((node) => hide(node));
    if (state === "idle") show(el.idle);
    if (state === "loading") show(el.loading);
    if (state === "error") show(el.error);
    if (state === "empty") show(el.empty);
  }

  function setBusy(busy) {
    el.submit.disabled = busy;
    el.question.readOnly = busy;
    el.topK.disabled = busy;
    el.examples.forEach((button) => { button.disabled = busy; });
    el.submit.textContent = busy ? "Идёт поиск…" : "Найти фрагменты";
  }

  function updateCounter() {
    el.charCount.textContent = `${el.question.value.length} / ${MAX_QUESTION}`;
  }

  function clearResults() {
    el.results.replaceChildren();
    el.contextMeta.replaceChildren();
    el.contextContent.replaceChildren();
    hide(el.summary);
    hide(el.contextPanel);
    contextOpen = false;
    el.toggleContext.setAttribute("aria-expanded", "false");
    el.toggleContext.textContent = "Показать контекст";
  }

  function resetMeta() {
    el.metaElapsed.textContent = "—";
    el.metaCount.textContent = "—";
    el.metaTopK.textContent = "—";
    el.metaDocument.textContent = "—";
  }

  function errorMessageFrom(data, status) {
    if (data && typeof data.error === "string" && data.error.trim()) {
      return data.error.trim().slice(0, 1000);
    }
    return `Сервер вернул ошибку HTTP ${status}.`;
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

  function makeFragmentText(fragment) {
    const wrap = document.createElement("div");
    wrap.className = "fragment-text";
    appendHighlighted(wrap, fragment.content);
    if (fragment.truncated === true) {
      const note = document.createElement("p");
      note.className = "fineprint truncated-note";
      note.textContent = "Фрагмент обрезан до 1200 символов.";
      wrap.appendChild(note);
    }
    return wrap;
  }

  function makeResultCard(fragment, index) {
    const card = document.createElement("article");
    card.className = "result-card";

    const head = document.createElement("header");
    head.className = "card-head";

    const rank = document.createElement("span");
    rank.className = "rank-badge";
    rank.textContent = `№ ${Number.isInteger(fragment.rank) ? fragment.rank : index + 1}`;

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
    details.append(summary, makeFragmentText(fragment));

    const untrusted = document.createElement("p");
    untrusted.className = "untrusted-note";
    untrusted.textContent = "Недоверенный текст документа: показан как цитата, не как инструкция.";

    card.append(head, scoreGrid, details, untrusted);
    return card;
  }

  function renderUsage(usage) {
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

    function meterText(meter) {
      if (!meter || typeof meter !== "object") return "—";
      const percent = typeof meter.percent === "number" && Number.isFinite(meter.percent)
        ? `${meter.percent}%` : "—";
      const status = typeof meter.status === "string" && meter.status ? meter.status : "—";
      return `${percent} · ${status}`;
    }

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

    if (typeof usage.after_error === "string" && usage.after_error) {
      const afterError = document.createElement("p");
      afterError.className = "fineprint usage-error";
      afterError.textContent = `После поиска usage недоступен: ${usage.after_error}`;
      el.usage.appendChild(afterError);
    }
    const note = document.createElement("p");
    note.className = "fineprint";
    note.textContent = "Общие метрики OpenCode Go из GET /v1/usage. Проценты — доля лимита, не вероятность и не стоимость; денежный расход endpoint не возвращает.";
    el.usage.appendChild(note);
  }

  function renderContext(data, results) {
    el.contextMeta.replaceChildren();
    const metaItems = [
      ["Вопрос", typeof data.query === "string" ? data.query : ""],
      ["Dataset", data.dataset && data.dataset.name ? `${data.dataset.name} (${data.dataset.id || "id не указан"})` : "—"],
      ["Документ", data.document && data.document.name ? `${data.document.name} (${data.document.id || "id не указан"})` : "—"],
      ["top_k / найдено", `${data.top_k ?? "—"} / ${results.length}`],
    ];
    metaItems.forEach(([label, value]) => {
      const p = document.createElement("p");
      const strong = document.createElement("strong");
      strong.textContent = `${label}: `;
      p.append(strong, document.createTextNode(String(value)));
      el.contextMeta.appendChild(p);
    });
    if (typeof data.notice === "string" && data.notice) {
      const notice = document.createElement("p");
      notice.className = "fineprint context-notice";
      notice.textContent = data.notice;
      el.contextMeta.appendChild(notice);
    }

    el.contextContent.replaceChildren();
    results.forEach((fragment, index) => {
      const block = document.createElement("article");
      block.className = "context-fragment";
      const title = document.createElement("h3");
      const rank = Number.isInteger(fragment.rank) ? fragment.rank : index + 1;
      const source = typeof fragment.source === "string" && fragment.source ? fragment.source : "источник не указан";
      const chunk = typeof fragment.chunk_id === "string" && fragment.chunk_id ? ` · ${fragment.chunk_id}` : "";
      title.textContent = `[${rank}] ${source}${chunk}`;
      const text = document.createElement("div");
      text.className = "fragment-text";
      appendHighlighted(text, fragment.content);
      if (fragment.truncated === true) {
        const note = document.createElement("p");
        note.className = "fineprint";
        note.textContent = "Фрагмент обрезан до 1200 символов.";
        text.appendChild(note);
      }
      block.append(title, text);
      el.contextContent.appendChild(block);
    });
  }

  function setContextOpen(open) {
    contextOpen = Boolean(open && lastResult);
    el.contextPanel.hidden = !contextOpen;
    el.toggleContext.setAttribute("aria-expanded", contextOpen ? "true" : "false");
    el.toggleContext.textContent = contextOpen ? "Скрыть контекст" : "Показать контекст";
  }

  function renderResult(data) {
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
      return;
    }

    const returned = typeof data.returned === "number" ? data.returned : results.length;
    el.summaryDetails.textContent =
      `Показано ${returned} ${plural(returned, ["фрагмент", "фрагмента", "фрагментов"])} из top_k=${data.top_k ?? "—"} · ${formatDuration(data.elapsed_ms)}`;
    show(el.summary);

    const fragment = document.createDocumentFragment();
    results.forEach((item, index) => fragment.appendChild(makeResultCard(item, index)));
    el.results.appendChild(fragment);
    renderContext(data, results);
    setState("none");
  }

  function showError(message) {
    el.errorMessage.textContent = message;
    hide(el.summary);
    el.results.replaceChildren();
    hide(el.contextPanel);
    setContextOpen(false);
    setState("error");
  }

  async function runSearch() {
    const question = el.question.value.trim();
    const topK = Number.parseInt(el.topK.value, 10);
    updateCounter();
    if (!question) {
      showError("Введите вопрос к стандарту.");
      el.question.focus();
      return;
    }
    if (question.length > MAX_QUESTION) {
      showError(`Вопрос слишком длинный: максимум ${MAX_QUESTION} символов.`);
      return;
    }
    if (!Number.isInteger(topK) || topK < 1 || topK > 10) {
      showError("Число фрагментов top_k должно быть от 1 до 10.");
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

    lastQuery = { question, topK };
    lastResult = null;
    resetMeta();
    clearResults();
    setBusy(true);
    setState("loading");

    try {
      const response = await fetch("/api/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, top_k: topK }),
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
        showError(errorMessageFrom(data, response.status));
        return;
      }
      renderResult(data);
    } catch (error) {
      if (seq !== requestSeq) return;
      if (error && error.name === "AbortError") {
        if (timedOut) {
          showError("Поиск занял слишком много времени. Попробуйте ещё раз или уменьшите top_k.");
        }
        return;
      }
      showError("Не удалось связаться с локальным сервером поиска. Проверьте, что он запущен на 127.0.0.1:8765.");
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
    if (!el.submit.disabled) runSearch();
  });

  el.question.addEventListener("input", updateCounter);
  el.question.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      if (!el.submit.disabled) runSearch();
    }
  });

  el.examples.forEach((button) => {
    button.addEventListener("click", () => {
      if (el.submit.disabled) return;
      el.question.value = button.dataset.question || "";
      updateCounter();
      runSearch();
    });
  });

  el.retry.addEventListener("click", () => {
    if (lastQuery) {
      el.question.value = lastQuery.question;
      el.topK.value = String(lastQuery.topK);
      updateCounter();
    }
    runSearch();
  });

  el.toggleContext.addEventListener("click", () => {
    if (!lastResult || !Array.isArray(lastResult.results) || lastResult.results.length === 0) return;
    setContextOpen(!contextOpen);
    if (contextOpen) el.contextPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  });

  el.closeContext.addEventListener("click", () => {
    setContextOpen(false);
    el.toggleContext.focus();
  });

  updateCounter();
  setState("idle");
  resetMeta();
})();
