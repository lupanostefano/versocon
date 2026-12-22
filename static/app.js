/* VersoCon frontend */
(() => {
  "use strict";

  const $ = (s) => document.querySelector(s);
  const IC = window.IC || { t: (k) => k };
  const fileBatchEnqueue = new Map();

  const dropCard = $("#dropCard");
  const dropzone = $("#dropzone");
  const fileInput = $("#fileInput");
  const fileList = $("#fileList");
  const controlsCard = $("#controlsCard");
  const btnConvert = $("#btnConvert");
  const btnZip = $("#btnZip");
  const resultsCard = $("#resultsCard");
  const resultsList = $("#resultsList");
  const btnResultsZip = $("#btnResultsZip");
  const toast = $("#toast");
  const qualityInput = $("#quality");
  const qualityVal = $("#qualityVal");
  const maxSideInput = $("#maxSide");
  const stripExifInput = $("#stripExif");

  const ACCEPT_RE = /\.(heic|heif|jpe?g|png|webp|bmp|tiff?|gif)$/i;

  let files = [];       // [File]
  let results = [];     // [{name, download, ...}]
  let fmt = "jpeg";
  let bootCfg = null;   // last /api/config, to re-render i18n-dependent status lines

  /* ---------- sakura petals ---------- */
  (function petals() {
    const host = $("#petals");
    const n = 18;
    for (let i = 0; i < n; i++) {
      const p = document.createElement("div");
      p.className = "petal";
      const dur = 9 + Math.random() * 10;
      p.style.left = Math.random() * 100 + "vw";
      p.style.animationDuration = dur + "s";
      p.style.animationDelay = -Math.random() * dur + "s";
      p.style.setProperty("--sway", (Math.random() * 120 - 60).toFixed(0) + "px");
      p.style.setProperty("--o", (0.35 + Math.random() * 0.5).toFixed(2));
      const s = 8 + Math.random() * 10;
      p.style.width = s + "px";
      p.style.height = s + "px";
      host.appendChild(p);
    }
  })();

  /* ---------- helpers ---------- */
  let toastTimer = 0;
  function showToast(msg, kind) {
    toast.textContent = msg;
    toast.classList.remove("ok", "err", "warn");
    if (kind) toast.classList.add(kind);
    toast.classList.add("show");
    clearTimeout(toastTimer);
    // i messaggi lunghi (avvisi) restano visibili il tempo di leggerli
    const ms = Math.min(12000, Math.max(3200, String(msg).length * 55));
    toastTimer = setTimeout(() => toast.classList.remove("show"), ms);
  }

  const fmtBytes = (n) => {
    if (n < 1024) return n + " B";
    if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
    return (n / 1048576).toFixed(2) + " MB";
  };

  function esc(s) {
    const d = document.createElement("div");
    d.textContent = s;
    return d.innerHTML.replace(/"/g, "&quot;");
  }

  /* ---------- job in background: progresso reale + annulla ---------- */
  const jobBar = $("#jobBar");
  const jobLabel = $("#jobLabel");
  const jobProg = $("#jobProg");
  const jobCount = $("#jobCount");
  const jobCancel = $("#jobCancel");
  let activeJob = null;   // una sola operazione lunga per volta nell'UI

  function jobTicker(state) {
    if (!jobBar || !jobLabel) return;
    jobLabel.textContent = state.message || IC.t("job.running");
    if (state.total != null && state.done != null) {
      jobProg.max = 100;
      jobProg.value = Math.max(0, Math.min(100, (state.done / state.total) * 100));
    } else {
      jobProg.max = 100;
      jobProg.removeAttribute("value");   // niente totale reale → indeterminata
    }
    if (state.unit === "file" || state.unit === "page") {
      jobCount.textContent = state.total != null ? `${state.done ?? 0} / ${state.total}` : "";
    } else {
      jobCount.textContent = state.total != null
        ? Math.round(((state.done || 0) / state.total) * 100) + "%" : "";
    }
  }

  async function pollJob(id) {
    for (;;) {
      await new Promise((r) => setTimeout(r, 350));
      const r = await fetch(`/api/jobs/${id}`);
      if (!r.ok) throw new Error(IC.t("dyn.generic_error"));
      const state = await r.json();
      jobTicker(state);
      if (state.status === "done" || state.status === "error" || state.status === "cancelled") return state;
    }
  }

  /* Avvia un job e torna lo stato finale; onDone/onError opzionali. */
  async function runJob(url, fd, onDone, onError) {
    if (activeJob) {
      showToast(IC.t("job.busy"), "warn");
      return null;
    }
    const res = await fetch(url, { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const detail = data && data.detail;
      const msg = (typeof detail === "string" && detail) || (detail && detail.message) || IC.t("dyn.generic_error");
      if (onError) onError(new Error(msg), null); else showToast(msg, "err");
      return null;
    }
    activeJob = data.id;
    jobCancel.disabled = false;
    jobBar.hidden = false;
    jobTicker({ message: null, done: null, total: null });
    try {
      const state = await pollJob(data.id);
      if (state.status === "done") {
        if (onDone) onDone(state.result, state);
      } else if (state.status === "cancelled") {
        showToast(IC.t("job.cancelled"), "warn");
      } else {
        const msg = state.error || IC.t("dyn.generic_error");
        if (onError) onError(new Error(msg), state); else showToast(msg, "err");
      }
      return state;
    } finally {
      activeJob = null;
      jobBar.hidden = true;
    }
  }

  if (jobCancel) {
    jobCancel.addEventListener("click", async () => {
      if (!activeJob) return;
      jobCancel.disabled = true;
      jobLabel.textContent = IC.t("job.cancelling");
      try {
        await fetch(`/api/jobs/${activeJob}/cancel`, { method: "POST" });
      } catch (_) { /* il polling riporta comunque lo stato */ }
    });
  }

  /* ---------- queue ---------- */
  function addFiles(list) {
    for (const f of list) {
        if (!ACCEPT_RE.test(f.name)) {
          showToast(IC.t("dyn.fmt_unsupported", { name: f.name }), "err");
          continue;
        }
      if (files.some((x) => x.name === f.name && x.size === f.size)) continue;
      files.push(f);
    }
    renderQueue();
  }

  function renderQueue() {
    if (files.length === 0) {
      fileList.hidden = true;
      controlsCard.hidden = true;
      dropCard.classList.remove("has-files");
      return;
    }
    fileList.hidden = false;
    controlsCard.hidden = false;
    dropCard.classList.add("has-files");
    fileList.innerHTML = files
      .map(
        (f, i) => `
      <li class="file" data-i="${i}">
        <span class="ficon">🖼</span>
        <span class="fname" title="${esc(f.name)}">${esc(f.name)}</span>
        <span class="fsize">${fmtBytes(f.size)}</span>
        <button class="rm" data-rm aria-label="${IC.t("list.remove")}">✕</button>
      </li>`
      )
      .join("");
  }

  fileList.addEventListener("click", (e) => {
    const btn = e.target.closest(".rm");
    if (!btn) return;
    const li = btn.closest("[data-i]");
    files.splice(+li.dataset.i, 1);
    renderQueue();
  });

  /* ---------- format selection ---------- */
  document.querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll(".seg-btn").forEach((x) => {
        x.classList.remove("active");
        x.setAttribute("aria-checked", "false");
      });
      b.classList.add("active");
      b.setAttribute("aria-checked", "true");
      fmt = b.dataset.fmt;
      const q = qualityInput, w = q.closest(".ctl");
      const noQ = fmt === "png" || fmt === "gif";
      q.disabled = noQ;
      w.style.opacity = noQ ? ".45" : "1";
    });
  });

  /* ---------- quality & size ---------- */
  qualityInput.addEventListener("input", () => {
    qualityVal.textContent = qualityInput.value;
  });

  /* ---------- convert ---------- */
  btnConvert.addEventListener("click", async () => {
    if (!files.length) return showToast(IC.t("dyn.no_files"), "err");
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    fd.append("fmt", fmt);
    if (fmt !== "png" && fmt !== "gif" && qualityInput.value) fd.append("quality", qualityInput.value);
    const ms = (maxSideInput.value || "").trim();
    if (ms && +ms > 0) fd.append("max_side", ms);
    if (stripExifInput && stripExifInput.checked) fd.append("strip_exif", "1");

    btnConvert.disabled = true;
    btnConvert.textContent = IC.t("btn.converting");
    try {
      const res = await fetch("/api/convert", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) {
        const detail = (data && data.detail && data.detail !== "All files failed to convert")
          ? `: ${data.detail}` : "";
        throw new Error(`${IC.t("dyn.conversion_failed")}${detail}`);
      }
      setResults("photos", data.results);
      showToast(IC.t("dyn.n_files_converted", { n: data.results.filter((r) => !r.error).length }), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnConvert.disabled = false;
      btnConvert.textContent = IC.t("btn.convert");
    }
  });

  /* Ogni strumento mostra i propri risultati: gli altri restano ad aspettare. */
  const resultsByTool = {};
  function activeTool() {
    const tab = document.querySelector(".tabs .tab.active");
    if (!tab) return "";
    const sub = TABS[tab.dataset.tab].querySelector(".subtab.active");
    return sub ? sub.dataset.sub || sub.dataset.csub : tab.dataset.tab;
  }
  function setResults(tool, list) {
    resultsByTool[tool] = list;
    results = list;
    renderResults();
  }
  function renderResults() {
    results = resultsByTool[activeTool()] || [];
    const ok = results.filter((r) => !r.error);
    if (!results.length) {
      resultsCard.hidden = true;
      btnZip.hidden = true;
      return;
    }
    resultsCard.hidden = false;
    resultsList.innerHTML = results.map((entry) => resultRow(entry)).join("");
    btnZip.hidden = ok.length < 2;
    btnResultsZip.hidden = ok.length < 2;
  }

  function resultRow(r, index, showPreview = false) {
    if (r.error) {
      return `<li class="file"><span class="ficon" aria-hidden="true">⚠</span>
        <span class="fname" title="${esc(r.name)}">${esc(r.name)}</span><span class="ferr">${esc(r.error)}</span></li>`;
    }
    return `<li class="file"><span class="ficon" aria-hidden="true">✓</span>
      <span class="fname" title="${esc(r.name)}">${esc(r.name)}</span>
      ${r.src_size ? `<span class="fsize muted">${fmtBytes(r.src_size)} → </span>` : ""}
      <span class="fsize">${fmtBytes(r.size)}</span>
      ${r.saved_pct > 0 ? `<span class="fsaved">-${r.saved_pct}%</span>` : ""}
      ${r.src_size && r.size >= r.src_size ? `<span class="fsize muted">${esc(IC.t("dyn.already_small"))}</span>` : ""}
      ${r.warning ? `<span class="ferr">${esc(r.warning)}</span>` : ""}
      ${r.reached_target === false ? `<span class="ferr">${esc(IC.t("batch.target_missed"))}</span>` : ""}
      ${showPreview ? `<button type="button" class="btn btn-ghost office-result-preview" data-batch-preview="${index}" aria-label="${esc(IC.t("office.preview_named", { name: r.name }))}">${esc(IC.t("table.preview"))}</button>` : ""}
      <a href="${esc(r.download)}" aria-label="${esc(IC.t("dyn.download_named", { name: r.name }))}" download>${esc(IC.t("dyn.download"))}</a></li>`;
  }

  function downloadResultsZip() {
    downloadZip(results);
  }

  /** One ZIP with exactly these results; names travel one by one, so commas are safe. */
  function downloadZip(entries) {
    const form = document.createElement("form");
    form.method = "POST";
    form.action = "/api/download";
    form.hidden = true;
    for (const entry of entries.filter((item) => !item.error)) {
      const field = document.createElement("input");
      field.type = "hidden";
      field.name = "names";
      field.value = entry.name;
      form.append(field);
    }
    if (!form.childElementCount) return;
    document.body.append(form);
    form.requestSubmit();
    form.remove();
  }

  /** Add files to a list without silent losses: duplicates are ignored, the limit is announced. */
  function addToList(list, added, max) {
    const same = (a, b) => a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;
    const fresh = added.filter((file) => !list.some((known) => same(known, file)));
    const room = Math.max(0, max - list.length);
    list.push(...fresh.slice(0, room));
    if (fresh.length > room) showToast(IC.t("dyn.files_over_limit", { max, n: fresh.length - room }), "warn");
  }

  /** File list whose order matters: each row can move up, move down or be removed. */
  function renderOrderedList(root, files, changed) {
    root.hidden = !files.length;
    const row = (file, i) => `<li class="file" data-i="${i}"><span class="ficon">${i + 1}</span>
      <span class="fname" title="${esc(file.name)}">${esc(file.name)}</span><span class="fsize">${fmtBytes(file.size)}</span>
      <button type="button" class="rm" data-move="-1" aria-label="${esc(IC.t("list.up", { name: file.name }))}" ${i ? "" : "disabled"}>↑</button>
      <button type="button" class="rm" data-move="1" aria-label="${esc(IC.t("list.down", { name: file.name }))}" ${i < files.length - 1 ? "" : "disabled"}>↓</button>
      <button type="button" class="rm" data-rm aria-label="${esc(IC.t("list.remove"))}: ${esc(file.name)}">✕</button></li>`;
    root.innerHTML = files.map(row).join("");
    root.onclick = (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      const i = Number(button.closest("[data-i]").dataset.i);
      const [file] = files.splice(i, 1);
      const step = Number(button.dataset.move || 0);
      if (step) files.splice(i + step, 0, file);
      changed();
      const next = step
        ? root.children[i + step].querySelector(`[data-move="${step}"]:not(:disabled), [data-move]:not(:disabled)`)
        : root.children[Math.min(i, files.length - 1)]?.querySelector("[data-rm]");
      next?.focus();
    };
  }

  btnZip.addEventListener("click", downloadResultsZip);
  btnResultsZip.addEventListener("click", downloadResultsZip);

  function bindFileBatch(root, input, start, endpoint, getOptions, showText = () => {}, preview = null, resultPreview = null) {
    const pick = root.querySelector("[data-batch-pick]");
    const queueList = root.querySelector("[data-batch-files]");
    const resultList = root.querySelector("[data-batch-results]");
    const status = root.querySelector("[data-batch-status]");
    const cancel = root.querySelector("[data-batch-cancel]");
    const zip = root.querySelector("[data-batch-zip]");
    const output = root.querySelector("[data-batch-output]");
    const options = [...root.querySelectorAll("select, input[type=number], [data-batch-option]")].filter((option) => option !== preview?.select);
    const queue = [];
    const maxFiles = 500;
    let entries = [];
    let busy = false;
    let stopping = false;
    let statusKey = "";
    let statusValues;
    let previewRequest;
    let previewFile;
    let previewEnabled = false;

    function setStatus(key, values) {
      statusKey = key;
      statusValues = values;
      status.textContent = key ? IC.t(key, values) : "";
    }

    function renderQueue() {
      queueList.hidden = queue.length === 0;
      queueList.innerHTML = queue.map((file, i) => `
        <li class="file"><span class="fname" title="${esc(file.name)}">${esc(file.name)}</span>
          ${preview ? `<span class="table-route">${esc(preview.route(file))}</span>` : ""}
          <span class="fsize">${fmtBytes(file.size)}</span>
          <button type="button" class="rm" data-batch-remove="${i}" ${busy ? "disabled" : ""}
            aria-label="${esc(IC.t("batch.remove", { name: file.name }))}">✕</button></li>`).join("");
      start.disabled = busy || queue.length === 0;
      if (preview) {
        preview.sync(queue);
        preview.button.disabled = busy || queue.length === 0;
        preview.button.setAttribute("aria-disabled", String(busy || queue.length === 0 || !!previewRequest));
        const selected = Math.max(0, queue.indexOf(previewFile));
        previewFile = queue[selected];
        if (preview.select.options.length !== queue.length || [...preview.select.options].some((option, i) => option.text !== queue[i]?.name)) {
          preview.select.replaceChildren(...queue.map((file, i) => new Option(file.name, String(i))));
        }
        preview.select.value = String(selected);
        preview.select.disabled = busy;
      }
    }

    function renderBatchResults() {
      const active = resultList.contains(document.activeElement) ? document.activeElement : null;
      const href = active?.getAttribute("href");
      const index = active?.dataset.batchPreview;
      if (output) output.hidden = entries.length === 0;
      resultList.hidden = entries.length === 0;
      resultList.innerHTML = entries.map((entry, i) =>
        resultPreview?.row?.(entry, i) ?? resultRow(entry, i, !!resultPreview)).join("");
      if (href) [...resultList.querySelectorAll("a[download]")]
        .find((link) => link.getAttribute("href") === href)?.focus({ preventScroll: true });
      if (index !== undefined) resultList.querySelector(`[data-batch-preview="${index}"]`)?.focus({ preventScroll: true });
      zip.hidden = busy || entries.filter((entry) => !entry.error).length < 2;
    }

    if (resultPreview) resultList.addEventListener("click", (event) => {
      const button = event.target.closest("[data-batch-preview]");
      if (button) resultPreview.open(entries[Number(button.dataset.batchPreview)], true);
    });

    pick.addEventListener("click", () => input.click());
    function clearPreview() {
      previewRequest?.abort();
      previewRequest = null;
      preview?.render(null);
      if (statusKey.startsWith("table.preview_")) setStatus("");
    }
    function enqueue(files) {
      if (busy || !files.length) return false;
      if (queue.length + files.length > maxFiles) {
        setStatus("api.too_many_files", { max: maxFiles, n: queue.length + files.length });
        return false;
      }
      clearPreview();
      queue.push(...files);
      setStatus("", undefined);
      renderQueue();
      return true;
    }
    fileBatchEnqueue.set(input, enqueue);
    input.addEventListener("change", () => {
      enqueue(input.files);
      input.value = "";
    });
    if (root.hasAttribute("data-batch-drop")) {
      const zone = root.querySelector("[data-batch-drop-zone]");
      root.addEventListener("dragover", (event) => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        if (zone) zone.classList.toggle("is-dragging", !busy);
      });
      root.addEventListener("dragleave", (event) => {
        if (!root.contains(event.relatedTarget)) zone?.classList.remove("is-dragging");
      });
      root.addEventListener("drop", (event) => {
        event.preventDefault();
        zone?.classList.remove("is-dragging");
        enqueue(event.dataTransfer.files);
      });
    }
    queueList.addEventListener("click", (event) => {
      const remove = event.target.closest("[data-batch-remove]");
      if (!remove || busy) return;
      const i = Number(remove.dataset.batchRemove);
      queue.splice(i, 1);
      clearPreview();
      renderQueue();
      const next = queueList.querySelector(`[data-batch-remove="${Math.min(i, queue.length - 1)}"]`);
      (next || pick).focus();
    });
    if (preview) {
      function refreshPreview() {
        clearPreview();
        renderQueue();
        if (previewEnabled) requestPreview(true);
      }
      preview.select.addEventListener("change", () => {
        previewFile = queue[Number(preview.select.value)];
        refreshPreview();
      });
      for (const option of options) option.addEventListener("change", refreshPreview);
      preview.button.addEventListener("click", () => {
        previewEnabled = true;
        requestPreview();
      });
      async function requestPreview(quiet = false) {
        if (busy || !previewFile || previewRequest) return;
        const file = previewFile;
        const settings = getOptions([file], quiet);
        if (!settings) return;
        clearPreview();
        const controller = new AbortController();
        previewRequest = controller;
        renderQueue();
        setStatus("table.preview_working");
        try {
          const form = new FormData();
          form.append("file", file);
          form.append("preview_only", "true");
          for (const [name, value] of Object.entries(settings)) form.append(name, value);
          const response = await fetch(endpoint, { method: "POST", body: form, signal: controller.signal });
          const data = await response.json().catch(() => ({}));
          if (previewRequest !== controller) return;
          if (response.ok) {
            preview.render(data, file);
            setStatus(data.rows.length ? "table.preview_ready" : "table.preview_empty");
          } else {
            setStatus("table.preview_error", { error: typeof data.detail === "string" ? data.detail : IC.t("dyn.generic_error") });
          }
        } catch (error) {
          if (previewRequest === controller) setStatus("table.preview_error", { error: error.message });
        } finally {
          if (previewRequest === controller) {
            previewRequest = null;
            renderQueue();
          }
        }
      }
    }
    cancel.addEventListener("click", () => {
      stopping = true;
      cancel.disabled = true;
      setStatus("job.cancelling");
    });
    zip.addEventListener("click", () => {
      downloadZip(entries);
    });
    start.addEventListener("click", async () => {
      if (busy || !queue.length) return;
      const settings = getOptions(queue);
      if (!settings) return;
      previewEnabled = false;
      clearPreview();
      resultPreview?.clear();
      const restoreFocus = document.activeElement === start;
      busy = true;
      stopping = false;
      let completedFiles = 0;
      entries = [];
      showText(null);
      pick.disabled = true;
      for (const option of options) option.disabled = true;
      cancel.hidden = false;
      cancel.disabled = false;
      if (restoreFocus) cancel.focus();
      renderQueue();
      renderBatchResults();
      try {
        for (const file of queue) {
          if (stopping) break;
          setStatus("batch.progress", { current: completedFiles + 1, total: queue.length });
          try {
            const form = new FormData();
            form.append("file", file);
            for (const [name, value] of Object.entries(settings)) {
              for (const part of Array.isArray(value) ? value : [value]) form.append(name, part);
            }
            const response = await fetch(endpoint, { method: "POST", body: form });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
              if (response.status === 501) stopping = true;
              throw new Error(typeof data.detail === "string" ? data.detail : IC.t("dyn.generic_error"));
            }
            const first = !entries.some((entry) => !entry.error);
            entries.push(...data.results);
            const ready = first && data.results.find((entry) => !entry.error);
            if (ready) resultPreview?.complete(ready);
            if (queue.length === 1 && typeof data.text === "string") showText(data.text);
          } catch (error) {
            entries.push({ name: file.name, error: error.message || IC.t("dyn.generic_error") });
          }
          completedFiles++;
          if (output) renderBatchResults();
        }
      } finally {
        const failed = entries.filter((entry) => entry.error).length;
        const stopped = completedFiles < queue.length;
        setStatus(resultPreview?.summary?.(stopped) ?? (stopped ? "batch.stopped" : "batch.summary"), {
          ok: entries.length - failed, failed, remaining: queue.length - completedFiles,
        });
        const focusStart = document.activeElement === cancel || (restoreFocus && document.activeElement === document.body);
        busy = false;
        cancel.hidden = true;
        pick.disabled = false;
        for (const option of options) option.disabled = false;
        renderQueue();
        renderBatchResults();
        if (focusStart) start.focus();
      }
    });
    document.addEventListener("vscon:lang", () => {
      if (queueList.contains(document.activeElement)) {
        const i = document.activeElement.dataset.batchRemove;
        renderQueue();
        queueList.querySelector(`[data-batch-remove="${i}"]`)?.focus();
      } else {
        renderQueue();
      }
      renderBatchResults();
      setStatus(statusKey, statusValues);
    });
    return () => {
      if (busy) return;
      entries = [];
      resultPreview?.clear();
      renderBatchResults();
      setStatus("");
    };
  }

  /* ---------- drag & drop / picker ---------- */
  document.querySelectorAll("[data-file-picker]").forEach((button) => {
    const input = document.getElementById(button.dataset.filePicker);
    button.addEventListener("click", () => input.click());
  });
  dropzone.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    addFiles([...fileInput.files]);
    fileInput.value = "";
  });

  ["dragenter", "dragover"].forEach((ev) =>
    dropCard.addEventListener(ev, (e) => {
      e.preventDefault();
      dropCard.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dropCard.addEventListener(ev, (e) => {
      e.preventDefault();
      if (ev === "drop") {
        dropCard.classList.remove("dragover");
        if (e.dataTransfer && e.dataTransfer.files) addFiles([...e.dataTransfer.files]);
      } else if (e.target === dropCard || !dropCard.contains(e.relatedTarget)) {
        dropCard.classList.remove("dragover");
      }
    })
  );

  /* ---------- rail: drawer apribile sotto 900px ---------- */
  const navToggle = $("#navToggle");
  const navScrim = $("#navScrim");
  const mainTabs = $("#mainTabs");
  const narrowNav = window.matchMedia("(max-width: 900px)");
  const navIsOpen = () => document.body.classList.contains("nav-open");
  const currentTab = () => mainTabs.querySelector('.tab[tabindex="0"]');

  function setNavOpen(open) {
    document.body.classList.toggle("nav-open", open);
    navToggle.setAttribute("aria-expanded", String(open));
    mainTabs.inert = narrowNav.matches && !open;
  }

  function closeNav(focusTarget) {
    setNavOpen(false);
    focusTarget.focus({ preventScroll: true });
  }

  navToggle.addEventListener("click", () => {
    if (navIsOpen()) {
      closeNav(navToggle);
    } else {
      setNavOpen(true);
      currentTab().focus({ preventScroll: true });
    }
  });
  navScrim.addEventListener("click", () => closeNav(navToggle));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && navIsOpen()) {
      e.preventDefault();
      closeNav(navToggle);
    }
  });
  narrowNav.addEventListener("change", () => {
    const previousFocus = document.activeElement;
    setNavOpen(false);
    if (narrowNav.matches && mainTabs.contains(previousFocus)) navToggle.focus();
    if (!narrowNav.matches && previousFocus === navToggle) currentTab().focus();
  });
  setNavOpen(false);

  /* ---------- tabs ---------- */
  const tabPhotos = $("#tabPhotos");
  const tabPdf = $("#tabPdf");
  const tabCompress = $("#tabCompress");
  const tabVideo = $("#tabVideo");
  const TABS = { photos: tabPhotos, pdf: tabPdf, compress: tabCompress, tables: $("#tabTables"), video: tabVideo };
  const studioHome = $("#studioHome");
  const studioHomeButton = $("#studioHomeButton");
  const shellEl = document.querySelector(".shell");
  /* Gli strumenti con anteprima usano la shell ampia e la navigazione compatta. */
  function syncShellWide() {
    if (!shellEl) return;
    const editing =
      !TABS.pdf.hidden && !!document.querySelector(
        '#tabPdf .subtab.active[data-sub="pdf-edit"], #tabPdf .subtab.active[data-sub="scan"], ' +
        '#tabPdf .subtab.active:is([data-sub="office-pdf"], [data-sub="cad-pdf"], [data-sub="pdf-print"])'
      );
    shellEl.classList.toggle("wide", editing);
  }
  const tabButtons = [...document.querySelectorAll(".tabs .tab")];
  function selectTab(btn, focus) {
    studioHome.hidden = true;
    studioHomeButton.removeAttribute("aria-current");
    tabButtons.forEach((x) => {
      const on = x === btn;
      x.classList.toggle("active", on);
      x.setAttribute("aria-selected", String(on));
      x.tabIndex = on ? 0 : -1;
    });
    const t = btn.dataset.tab;
    for (const k in TABS) TABS[k].hidden = k !== t;
    syncShellWide();
    renderResults();
    if (focus) btn.focus();
  }
  tabButtons.forEach((b) => b.addEventListener("click", () => {
    selectTab(b);
    if (navIsOpen()) closeNav(TABS[b.dataset.tab]);
  }));
  /* tablist verticale: frecce/Home/End spostano il focus e attivano la voce */
  mainTabs.addEventListener("keydown", (e) => {
    const i = tabButtons.indexOf(document.activeElement);
    if (i === -1) return;
    if (e.key === "Tab" && navIsOpen()) {
      e.preventDefault();
      closeNav(e.shiftKey ? navToggle : TABS[tabButtons[i].dataset.tab]);
      return;
    }
    let j = null;
    if (e.key === "ArrowDown" || e.key === "ArrowRight") j = (i + 1) % tabButtons.length;
    else if (e.key === "ArrowUp" || e.key === "ArrowLeft") j = (i - 1 + tabButtons.length) % tabButtons.length;
    else if (e.key === "Home") j = 0;
    else if (e.key === "End") j = tabButtons.length - 1;
    if (j === null) return;
    e.preventDefault();
    selectTab(tabButtons[j], true);
  });
  function showStudioHome(focus = false) {
    for (const pane of Object.values(TABS)) pane.hidden = true;
    for (const button of tabButtons) {
      button.classList.remove("active");
      button.setAttribute("aria-selected", "false");
    }
    studioHome.hidden = false;
    studioHomeButton.setAttribute("aria-current", "page");
    syncShellWide();
    renderResults();
    if (focus) {
      closeNav($("#studioTitle"));
      window.scrollTo(0, 0);
    }
  }
  studioHomeButton.addEventListener("click", () => showStudioHome(true));
  showStudioHome();

  const studioTools = [
    ["office.title", "pdf", "office-pdf", "officeInput", "DOCX · XLSX · PPTX"],
    ["cad.title", "pdf", "cad-pdf", "cadInput", "DWG"],
    ["pdf.sub.edit", "pdf", "pdf-edit", "edPdfIn", "PDF"],
    ["pdf.sub.text", "pdf", "pdf-text", "txtPdfIn", "PDF · OCR"],
    ["pdf.sub.merge", "pdf", "pdf-merge", "mergeIn", "PDF"],
    ["studio.compress_image", "compress", "image", "cImgIn", "JPEG · PNG"],
    ["table.title", "tables", "", "tableInput", "CSV · XLSX · PDF"],
    ["studio.media", "video", "", "videoIn", "MP4 · MP3 · GIF"],
    ["print.title", "pdf", "pdf-print", "printPdfInput", "PDF"],
    ["studio.ocr_images", "pdf", "pdf-text", "txtImgIn", "JPEG · PNG · OCR", "image-ocr"],
    ["nav.photos", "photos", "", "fileInput", "HEIC · JPEG · PNG"],
    ["pdf.sub.images", "pdf", "pdf-images", "pdfIn", "PDF · JPEG"],
    ["pdf.sub.impdf", "pdf", "images-pdf", "imgToPdfIn", "JPEG · PDF"],
    ["pdf.compare.title", "pdf", "pdf-compare", "", "PDF"],
    ["pdf.sub.split", "pdf", "pdf-split", "splitIn", "PDF"],
    ["pdf.sub.scan", "pdf", "scan", "scanIn", "PDF · OCR"],
    ["studio.compress_pdf", "compress", "pdf", "cPdfIn", "PDF"],
    ["cp.sub.name", "compress", "rename", "", ""],
  ];
  const studioSearch = $("#studioSearch");
  const studioFiles = $("#studioFiles");
  const studioDrop = $("#studioDrop");
  let studioSelection = [];

  function studioMatches(file, input) {
    return !!input && input.accept.split(",").some((accept) => {
      const rule = accept.trim().toLowerCase();
      if (rule.startsWith(".")) return file.name.toLowerCase().endsWith(rule);
      if (rule.endsWith("/*")) return file.type.toLowerCase().startsWith(rule.slice(0, -1));
      return !!rule && file.type.toLowerCase() === rule;
    });
  }

  function openStudioTool(tab, sub, input, pending) {
    selectTab(tabButtons.find((button) => button.dataset.tab === tab));
    const pane = TABS[tab];
    const subButton = sub && pane.querySelector(`[data-${tab === "compress" ? "csub" : "sub"}="${sub}"]`);
    if (subButton) subButton.click();
    if (input && pending.length) {
      const selected = input.multiple ? pending : pending.slice(0, 1);
      const enqueue = fileBatchEnqueue.get(input);
      if (!enqueue) {
        const transfer = new DataTransfer();
        for (const file of selected) transfer.items.add(file);
        input.files = transfer.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
      }
      if (!enqueue || enqueue(selected)) {
        const assigned = new Set(selected);
        studioSelection = studioSelection.filter((file) => !assigned.has(file));
        renderStudioTools();
      }
    }
    closeNav(subButton || pane);
    pane.scrollIntoView({ block: "nearest" });
  }

  function renderStudioTools() {
    const query = studioSearch.value.toLocaleLowerCase().trim();
    const previous = document.activeElement?.dataset.studioTool;
    const cards = [];
    for (const [label, tab, sub, inputId, formats, shortcut = sub || tab] of studioTools) {
      const input = inputId && document.getElementById(inputId);
      const pending = studioSelection.filter((file) => studioMatches(file, input));
      const name = IC.t(label);
      if (studioSelection.length && !pending.length) continue;
      if (query && !`${name} ${formats}`.toLocaleLowerCase().includes(query)) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "studio-tool";
      button.dataset.studioTool = shortcut;
      const title = document.createElement("strong");
      title.textContent = stripEmoji(name);
      const details = document.createElement("span");
      details.textContent = pending.length
        ? IC.t(input.multiple ? "studio.files" : "studio.first_file", { name: pending[0].name, count: pending.length })
        : formats;
      button.append(title, details);
      button.addEventListener("click", () => openStudioTool(tab, sub, input, pending));
      cards.push(button);
    }
    $("#studioTools").replaceChildren(...cards);
    if (previous) cards.find((card) => card.dataset.studioTool === previous)?.focus({ preventScroll: true });
    $("#studioSelection").hidden = !studioSelection.length;
    $("#studioFilterStatus").textContent = studioSelection.length
      ? IC.t("studio.filtered", { count: studioSelection.length }) : "";
    $("#studioNoTools").hidden = !!cards.length;
  }

  function selectStudioFiles(selected) {
    studioSelection = [...selected];
    studioSearch.value = "";
    renderStudioTools();
    $("#studioToolsTitle").focus();
  }

  $("#studioPick").addEventListener("click", () => studioFiles.click());
  studioFiles.addEventListener("change", () => {
    if (studioFiles.files.length) selectStudioFiles(studioFiles.files);
    studioFiles.value = "";
  });
  studioSearch.addEventListener("input", renderStudioTools);
  $("#studioReset").addEventListener("click", () => selectStudioFiles([]));
  studioDrop.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    studioDrop.classList.add("is-dragging");
  });
  studioDrop.addEventListener("dragleave", (event) => {
    if (!studioDrop.contains(event.relatedTarget)) studioDrop.classList.remove("is-dragging");
  });
  studioDrop.addEventListener("drop", (event) => {
    event.preventDefault();
    studioDrop.classList.remove("is-dragging");
    if (event.dataTransfer.files.length) selectStudioFiles(event.dataTransfer.files);
  });
  document.addEventListener("vscon:lang", renderStudioTools);
  renderStudioTools();

  const tablePreview = $("#tablePreview");
  const tableSheet = $("#tableSheet");
  const tablePage = $("#tablePage");
  const tableFormats = { csv: "CSV → XLSX", xlsx: "XLSX → CSV", pdf: "PDF → XLSX" };
  function tableType(file) {
    const dot = file.name.lastIndexOf(".");
    return dot > 0 ? file.name.slice(dot + 1).toLowerCase() : "";
  }
  function tableRoute(file) {
    const type = tableType(file);
    return Object.hasOwn(tableFormats, type) ? tableFormats[type] : IC.t("table.unsupported");
  }
  function showTableNote(key) {
    const note = document.createElement("p");
    note.className = "table-preview-note muted";
    note.dataset.i18n = key;
    note.textContent = IC.t(key);
    tablePreview.append(note);
  }
  bindFileBatch(TABS.tables, $("#tableInput"), $("#tableConvert"), "/api/convert-table", (files, quiet) => {
    const types = new Set(files.map(tableType));
    const validity = quiet ? "checkValidity" : "reportValidity";
    if (types.has("xlsx") && !tableSheet[validity]()) return null;
    return {
      delimiter: $("#tableDelimiter").value, encoding: $("#tableEncoding").value,
      sheet: types.has("xlsx") ? tableSheet.value : 1, page: types.has("pdf") ? tablePage.value.trim() || "all" : 1,
      numbers: $("#tableNumbers").checked,
    };
  }, undefined, {
    button: $("#tablePreviewButton"),
    select: $("#tablePreviewFile"),
    route: tableRoute,
    sync(files) {
      const types = new Set(files.map(tableType));
      $("#tableOptions").hidden = !Object.keys(tableFormats).some((type) => types.has(type));
      $("#tableActions").hidden = files.length === 0;
      $("#tableConvertActions").hidden = files.length === 0;
      for (const element of TABS.tables.querySelectorAll("[data-table-for]")) {
        element.hidden = !element.dataset.tableFor.split(" ").some((type) => types.has(type));
      }
    },
    render(data, file) {
      tablePreview.hidden = !data?.rows.length;
      if (tablePreview.hidden) {
        tablePreview.replaceChildren();
        return;
      }
      const columns = Math.max(...data.rows.map((row) => row.length));
      const protectedCells = new Map((data.protected_cells || []).map((cell) => [`${cell.row}:${cell.column}`, cell.before]));
      const heading = [file.name, data.sheet].filter(Boolean).join(" · ");
      tablePreview.innerHTML = `<table><caption id="tablePreviewCaption"><span>${esc(heading)}</span><span class="table-route">${esc(tableRoute(file))}</span></caption><thead><tr>${
        Array.from({ length: columns }, (_, i) => `<th scope="col">${i + 1}</th>`).join("")
      }</tr></thead><tbody>${data.rows.map((row, index) => `<tr>${
        Array.from({ length: columns }, (_, i) => {
          const before = protectedCells.get(`${index}:${i}`);
          if (before === undefined) return `<td>${esc(row[i] ?? "")}</td>`;
          return `<td class="table-cell-change"><del>${esc(before)}</del><ins>${esc(row[i])}</ins></td>`;
        }).join("")
      }</tr>`).join("")}</tbody></table>`;
      if (protectedCells.size) showTableNote("table.protected_note");
      if (data.table_count > 1) showTableNote("table.first_detected");
      if (data.truncated) showTableNote("table.preview_truncated");
    },
  });

  const printDialog = $("#pdfPrintDialog");
  const printFirst = $("#pdfPrintFirst");
  const printLast = $("#pdfPrintLast");
  const printConfirm = $("#pdfPrintConfirm");
  const printCancel = $("#pdfPrintCancel");
  const printSheet = $("#pdfPrintSheet");
  const printSizes = $("#pdfPrintSizes");
  const maxPrintPages = 50;
  let printDocument;
  let printStatusKey = "";

  function setPrintStatus(key) {
    printStatusKey = key;
    $("#pdfPrintStatus").textContent = key ? IC.t(key, { max: maxPrintPages }) : "";
  }
  function updatePrintLanguage() {
    $("#pdfPrintLimit").textContent = IC.t("print.range", { max: maxPrintPages });
    setPrintStatus(printStatusKey);
  }
  function clearPrintSheet() {
    document.body.classList.remove("pdf-printing");
    printSheet.replaceChildren();
    printSizes.textContent = "";
  }
  function showPrintDialog(doc, page) {
    if (printDialog.open || printConfirm.disabled) return;
    printDocument = doc;
    printFirst.max = printLast.max = doc.numPages;
    printFirst.value = doc.numPages <= maxPrintPages ? 1 : page;
    printLast.value = doc.numPages <= maxPrintPages ? doc.numPages : page;
    setPrintStatus("");
    updatePrintLanguage();
    printDialog.showModal();
  }
  document.addEventListener("vscon:lang", updatePrintLanguage);
  window.addEventListener("afterprint", clearPrintSheet);
  printCancel.addEventListener("click", () => printDialog.close());
  printDialog.addEventListener("cancel", (event) => {
    if (printConfirm.disabled) event.preventDefault();
  });
  printDialog.addEventListener("close", () => { printDocument = null; });

  $("#pdfPrintForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const doc = printDocument;
    if (!doc || printConfirm.disabled) return;
    const first = printFirst.valueAsNumber, last = printLast.valueAsNumber;
    if (!Number.isInteger(first) || !Number.isInteger(last) || first > last || first < 1
      || last > doc.numPages || last - first >= maxPrintPages) {
      setPrintStatus("print.invalid");
      return;
    }

    printConfirm.disabled = printCancel.disabled = true;
    setPrintStatus("print.preparing");
    clearPrintSheet();
    try {
      const permissions = await doc.getPermissions();
      const { PRINT, PRINT_HIGH_QUALITY } = window.pdfjsLib.PermissionFlag;
      if (permissions && !permissions.includes(PRINT) && !permissions.includes(PRINT_HIGH_QUALITY)) {
        setPrintStatus("print.restricted");
        return;
      }

      const pages = [];
      let totalArea = 0;
      for (let number = first; number <= last; number++) {
        const page = await doc.getPage(number);
        const { width, height } = page.getViewport({ scale: 1 });
        if (![width, height].every((extent) => Number.isFinite(extent) && extent > 0 && extent <= 14400)) {
          throw new Error("Unsupported print page dimensions");
        }
        pages.push({ page, width, height });
        totalArea += width * height;
      }
      // Bound the raster buffers without changing the physical size of the printed pages.
      const scale = Math.min(150 / 72, Math.sqrt(32000000 / totalArea),
        8192 / Math.max(...pages.map(({ width, height }) => Math.max(width, height))));
      const output = document.createDocumentFragment(), sizes = [];
      const printAnnotationStorage = doc.annotationStorage.print;
      for (const [index, { page, width, height }] of pages.entries()) {
        const name = `vscon-page-${index}`;
        const wrap = document.createElement("div");
        wrap.className = "pdf-print-page";
        wrap.style.page = name;
        const canvas = document.createElement("canvas");
        const viewport = page.getViewport({ scale });
        canvas.width = Math.max(1, Math.floor(viewport.width));
        canvas.height = Math.max(1, Math.floor(viewport.height));
        canvas.style.width = `${width}pt`;
        canvas.style.height = `${height}pt`;
        await page.render({
          canvasContext: canvas.getContext("2d", { alpha: false }),
          viewport,
          intent: "print",
          annotationMode: window.pdfjsLib.AnnotationMode.ENABLE_STORAGE,
          printAnnotationStorage,
        }).promise;
        sizes.push(`@page ${name} { size: ${width}pt ${height}pt; margin: 0 }`);
        wrap.append(canvas);
        output.append(wrap);
      }
      printSizes.textContent = sizes.join("\n");
      printSheet.append(output);
      document.body.classList.add("pdf-printing");
      printDialog.close();
      window.print();
    } catch (error) {
      clearPrintSheet();
      if (printDialog.open) setPrintStatus("print.failed");
      else showToast(IC.t("print.failed"), "err");
    } finally {
      printConfirm.disabled = printCancel.disabled = false;
    }
  });

  function bindPdfResultPreview(prefix) {
    const officePreview = $("#" + prefix + "Preview");
    const officeName = $("#" + prefix + "PreviewName");
    const officeStatus = $("#" + prefix + "PreviewStatus");
    const officePaper = $("#" + prefix + "Paper");
    const officeCanvas = officePaper.querySelector("canvas");
    const officeText = $("#" + prefix + "PageText");
    const officePage = $("#" + prefix + "PreviewPage");
    const officePrevious = $("#" + prefix + "PrevPage");
    const officeNext = $("#" + prefix + "NextPage");
    const officeFit = $("#" + prefix + "Fit");
    const printButton = $("#" + prefix + "Print");
    let officeLoading;
    let officeDocument;
    let officeRendering;
    let officePageNumber = 1;
    let officeStatusKey = "";

    function setOfficeStatus(key) {
      officeStatusKey = key;
      officeStatus.textContent = key ? IC.t(key) : "";
    }

    function syncOfficePages() {
      const total = officeDocument?.numPages || 0;
      if (officePage) officePage.textContent = total ? IC.t("office.page", { page: officePageNumber, total }) : "";
      officePrevious?.setAttribute("aria-disabled", String(!!officeStatusKey || officePageNumber <= 1));
      officeNext?.setAttribute("aria-disabled", String(!!officeStatusKey || officePageNumber >= total));
      printButton.disabled = !total || !!officeStatusKey;
    }

    function clearOfficePreview() {
      officeRendering?.cancel();
      officeLoading?.destroy().catch(() => {});
      officeLoading = null;
      officeDocument = null;
      officeRendering = null;
      officePaper.hidden = true;
      officeText.hidden = true;
      officeText.open = false;
      officePreview.hidden = true;
      setOfficeStatus("");
      syncOfficePages();
    }

    async function renderOfficePage(number) {
      const doc = officeDocument;
      setOfficeStatus("office.previewing");
      syncOfficePages();
      officePaper.hidden = true;
      officeText.hidden = true;
      try {
        const page = await doc.getPage(number);
        if (officeDocument !== doc) return;
        const original = page.getViewport({ scale: 1 });
        const scale = Math.min(1400 / original.width, 1600 / original.height);
        const viewport = page.getViewport({ scale });
        officeCanvas.width = Math.ceil(viewport.width);
        officeCanvas.height = Math.ceil(viewport.height);
        officeRendering = page.render({ canvasContext: officeCanvas.getContext("2d"), viewport });
        const [contents] = await Promise.all([page.getTextContent(), officeRendering.promise]);
        if (officeDocument !== doc) return;
        officePageNumber = number;
        const text = contents.items.map((item) => item.str + (item.hasEOL ? "\n" : " ")).join("").trim();
        officeText.querySelector("p").textContent = text;
        officeText.hidden = !text;
        officePaper.hidden = false;
        setOfficeStatus("");
      } catch (error) {
        if (officeDocument === doc) setOfficeStatus("office.preview_failed");
      } finally {
        if (officeDocument === doc) {
          officeRendering = null;
          syncOfficePages();
        }
      }
    }

    async function openOfficePreview(entry, focus = false) {
      clearOfficePreview();
      officePageNumber = 1;
      officePreview.hidden = false;
      officeName.textContent = entry.layout ? entry.source + " · " + entry.layout : entry.name;
      if (focus) officeName.focus();
      if (!window.pdfjsLib) return setOfficeStatus("dyn.pdfjs_missing");
      const source = entry.data ? { data: entry.data } : { url: entry.download };
      const task = window.pdfjsLib.getDocument({ ...source, isEvalSupported: false });
      officeLoading = task;
      setOfficeStatus("office.previewing");
      try {
        const doc = await task.promise;
        if (officeLoading !== task) return;
        officeDocument = doc;
        await renderOfficePage(1);
      } catch (error) {
        if (officeLoading === task) setOfficeStatus("office.preview_failed");
      }
    }

    printButton.addEventListener("click", () => {
      if (officeDocument) showPrintDialog(officeDocument, officePageNumber);
    });
    for (const [button, step] of [[officePrevious, -1], [officeNext, 1]]) {
      if (!button) continue;
      button.disabled = false;
      button.addEventListener("click", () => {
        if (button.getAttribute("aria-disabled") !== "true") renderOfficePage(officePageNumber + step);
      });
    }
    syncOfficePages();
    officeFit.addEventListener("click", () => {
      const fitWidth = officeFit.getAttribute("aria-pressed") !== "true";
      officeFit.setAttribute("aria-pressed", String(fitWidth));
      officePaper.classList.toggle("office-fit-width", fitWidth);
      officePaper.tabIndex = fitWidth ? 0 : -1;
    });
    document.addEventListener("vscon:lang", () => {
      setOfficeStatus(officeStatusKey);
      syncOfficePages();
    });
    return {
      open: openOfficePreview,
      clear: clearOfficePreview,
      complete(entry) { if (officePreview.hidden) openOfficePreview(entry); },
    };
  }

  const localPdfPreview = bindPdfResultPreview("printPdf");
  let printFileRequest = 0;
  $("#printPdfInput").addEventListener("change", async (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (!file) return;
    const request = ++printFileRequest;
    localPdfPreview.clear();
    if (file.size > 100 * 1024 * 1024) return showToast(IC.t("print.large"), "err");
    try {
      const data = await file.arrayBuffer();
      if (request === printFileRequest) await localPdfPreview.open({ name: file.name, data }, true);
    } catch (error) {
      if (request === printFileRequest) showToast(IC.t("print.failed"), "err");
    }
  });

  const officeRoot = $("#suboffice-pdf");
  function bindEnginePicker(kind, tab, name) {
    const notice = $(`#${kind}EngineNotice`);
    const button = $(`#${kind}EnginePick`);
    let available;
    let message;
    function render() {
      button.hidden = !window.pywebview?.api?.choose_engine || (available === true && !message);
      button.textContent = IC.t("engine.pick", { name });
      const key = message || (available === false ? (button.hidden ? kind + ".engine" : "engine.missing") : "");
      notice.hidden = !key;
      notice.textContent = key ? IC.t(key, { name }) : "";
    }
    document.addEventListener("vscon:lang", render);
    window.addEventListener("pywebviewready", render);
    document.querySelector(`[data-sub="${tab}"]`).addEventListener("click", async () => {
      try {
        const response = await fetch(`/api/${kind}-engine`);
        if (response.ok) available = (await response.json()).available;
      } catch (_) {
        // The conversion endpoint reports server errors.
      }
      render();
    });
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const result = await window.pywebview.api.choose_engine(kind);
        if (result === "ready") available = true;
        if (result !== "cancelled") message = "engine." + result;
      } catch (_) {
        message = "engine.unavailable";
      } finally {
        button.disabled = false;
        render();
        button.focus();
      }
    });
    render();
  }
  bindEnginePicker("office", "office-pdf", "LibreOffice");
  bindFileBatch(officeRoot, $("#officeInput"), $("#officeConvert"), "/api/office-to-pdf", () => ({}),
    undefined, null, bindPdfResultPreview("office"));

  const cadRoot = $("#subcad-pdf");
  const cadPreview = bindPdfResultPreview("cad");
  bindEnginePicker("cad", "cad-pdf", "LibreDWG");

  function cadResultRow(entry, index) {
    if (!entry.layout) return resultRow(entry, index);
    const scale = entry.scale === "fit" ? IC.t("cad.fit") : entry.scale;
    const format = entry.width_mm > 0
      ? [entry.paper, IC.t("cad.dimensions", { width: entry.width_mm, height: entry.height_mm })].filter(Boolean).join(" · ")
      : "";
    const details = [format, scale && IC.t("cad.scale", { scale })].filter(Boolean).join(" · ");
    const issues = entry.issues.map(({ code, item }) => {
      return `<li>${esc(IC.t(code, { name: item }))}</li>`;
    }).join("");
    return `<li class="file cad-result">
      <div class="cad-result-info">
        <strong class="fname">${esc(entry.layout)}</strong>
        <span class="muted cad-source">${esc(entry.source)}${details ? " · " + esc(details) : ""}</span>
        ${issues ? `<div class="ferr">${esc(IC.t("cad.blocked"))}</div><ul class="cad-issues">${issues}</ul>` : ""}
      </div>
      ${issues ? "" : `<button type="button" class="btn btn-ghost office-result-preview" data-batch-preview="${index}"
        aria-label="${esc(IC.t("office.preview_named", { name: entry.layout }))}">${esc(IC.t("table.preview"))}</button>
      <a href="${esc(entry.download)}" aria-label="${esc(IC.t("dyn.download_named", { name: entry.layout }))}" download>${esc(IC.t("dyn.download"))}</a>`}
    </li>`;
  }

  const cadFontInput = $("#cadFontInput");
  const cadFontsClear = $("#cadFontsClear");
  const cadFontsStatus = $("#cadFontsStatus");
  let cadFonts = [];
  let cadFontIssue = "";
  const resetCadResults = bindFileBatch(cadRoot, $("#cadInput"), $("#cadInspect"), "/api/cad-inspect", () => ({
    paper: $("#cadPaperSize").value, fonts: cadFonts,
  }),
    undefined, null, { ...cadPreview, row: cadResultRow, summary: (stopped) => stopped ? "cad.stopped" : "cad.summary" });

  function showCadFonts() {
    cadFontsClear.hidden = cadFonts.length === 0;
    cadFontsStatus.textContent = cadFontIssue ? IC.t(cadFontIssue) : cadFonts.map((font) => font.name).join(" · ");
  }
  cadFontInput.addEventListener("change", () => {
    const files = [...cadFontInput.files];
    cadFontInput.value = "";
    if (!files.length) return;
    if (files.length > 8 || files.some((font) => font.size > 2 * 1024 * 1024)) {
      cadFonts = [];
      cadFontIssue = "cad.font_limit";
    } else {
      cadFonts = files;
      cadFontIssue = "";
    }
    resetCadResults();
    showCadFonts();
  });
  cadFontsClear.addEventListener("click", () => {
    cadFonts = [];
    cadFontIssue = "";
    resetCadResults();
    showCadFonts();
    cadRoot.querySelector('[data-file-picker="cadFontInput"]').focus();
  });
  document.addEventListener("vscon:lang", showCadFonts);

   /* ---------- PDF sub-tabs ---------- */
  document.querySelectorAll("#tabPdf .subtabs .subtab").forEach((b) => {
    b.addEventListener("click", () => {
      for (const tab of b.parentElement.querySelectorAll(".subtab")) {
        tab.classList.toggle("active", tab === b);
        tab.setAttribute("aria-pressed", String(tab === b));
      }
      const s = b.dataset.sub;
      document.querySelectorAll("#tabPdf .subpane").forEach((p) => {
        p.hidden = (p.id !== "sub" + s);
      });
      syncShellWide();
      renderResults();
    });
  });

  /* ---------- Confronto testuale PDF ---------- */
  const compareOld = $("#compareOld");
  const compareNew = $("#compareNew");
  const compareRun = $("#compareRun");
  const compareStatus = $("#compareStatus");
  const compareResult = $("#compareResult");
  const comparePage = $("#comparePage");
  let comparison = null;
  let comparing = false;

  function showComparisonPage() {
    const change = comparison?.changes[Number(comparePage.value)];
    $("#compareBefore").textContent = change?.before || "—";
    $("#compareAfter").textContent = change?.after || "—";
  }
  function renderComparison() {
    const selected = comparePage.value;
    compareResult.hidden = !comparison?.changes.length;
    comparePage.replaceChildren();
    if (!comparison) return;
    compareStatus.textContent = IC.t("pdf.compare.summary", {
      old: comparison.old_pages, revised: comparison.new_pages, total: comparison.changes.length,
    });
    comparison.changes.forEach((change, i) => {
      const state = IC.t("pdf.compare." + change.status);
      comparePage.add(new Option(`${change.old_page ?? "—"} → ${change.new_page ?? "—"} · ${state}`, i));
    });
    if (selected) comparePage.value = selected;
    showComparisonPage();
  }
  for (const input of [compareOld, compareNew]) {
    input.addEventListener("change", () => {
      $("#" + input.id + "Name").textContent = input.files[0]?.name || "";
      comparison = null;
      compareStatus.textContent = "";
      renderComparison();
      compareRun.disabled = comparing || !compareOld.files.length || !compareNew.files.length;
    });
  }
  comparePage.addEventListener("change", showComparisonPage);
  document.addEventListener("vscon:lang", renderComparison);
  compareRun.addEventListener("click", async () => {
    if (comparing || !compareOld.files.length || !compareNew.files.length) return;
    const original = compareOld.files[0];
    const revised = compareNew.files[0];
    const form = new FormData();
    form.append("original", original);
    form.append("revised", revised);
    comparing = compareRun.disabled = true;
    comparison = null;
    renderComparison();
    compareStatus.textContent = IC.t("pdf.compare.working");
    const current = () => original === compareOld.files[0] && revised === compareNew.files[0];
    try {
      const response = await fetch("/api/pdf-compare", { method: "POST", body: form });
      const data = await response.json();
      if (!current()) return;
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : IC.t("dyn.generic_error"));
      comparison = data;
      renderComparison();
    } catch (error) {
      if (current()) compareStatus.textContent = error.message || IC.t("dyn.generic_error");
    } finally {
      comparing = false;
      compareRun.disabled = !compareOld.files.length || !compareNew.files.length;
    }
  });

  /* ---------- Compress: sub-tabs (Immagine / PDF / Rinomina) ---------- */
  const cPanes = {
    image: $("#cimg"),
    pdf: $("#cpdf"),
    rename: $("#crename"),
  };
  document.querySelectorAll("#tabCompress .subtabs .subtab").forEach((b) => {
    b.addEventListener("click", () => {
      for (const tab of b.parentElement.querySelectorAll(".subtab")) {
        tab.classList.toggle("active", tab === b);
        tab.setAttribute("aria-pressed", String(tab === b));
      }
      const s = b.dataset.csub;
      for (const k in cPanes) cPanes[k].hidden = s !== k;
      renderResults();
    });
  });

  /* ---------- PDF -> immagini ---------- */
  const pdfFmt = $("#pdfFmt");
  const pdfQ = $("#pdfQ");
  const pdfQVal = $("#pdfQVal");
  const pdfDpi = $("#pdfDpi");
  const pdfDpiVal = $("#pdfDpiVal");
  const btnPdfConvert = $("#btnPdfConvert");
  let pdfFile = null;

  function syncPdfQuality() {
    const hideQ = pdfFmt.value === "png";
    pdfQ.disabled = hideQ;
    pdfQ.parentElement.style.opacity = hideQ ? ".45" : "1";
  }
  pdfFmt.addEventListener("change", syncPdfQuality);
  pdfQ.addEventListener("input", () => (pdfQVal.textContent = pdfQ.value));
  pdfDpi.addEventListener("input", () => (pdfDpiVal.textContent = pdfDpi.value || "150"));

  $("input#pdfIn").addEventListener("change", function () {
    pdfFile = this.files[0] || null;
    this.value = "";
  });

  btnPdfConvert.addEventListener("click", async () => {
    if (!pdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const fd = new FormData();
    fd.append("file", pdfFile);
    fd.append("fmt", pdfFmt.value);
    if (pdfFmt.value !== "png" && pdfQ.value) fd.append("quality", pdfQ.value);
    if (pdfDpi.value) fd.append("dpi", pdfDpi.value);

    btnPdfConvert.disabled = true;
    btnPdfConvert.textContent = IC.t("btn.converting");
    try {
      const res = await fetch("/api/convert-pdf-to-images", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      setResults("pdf-images", data.results);
      showToast(IC.t("dyn.n_pages_converted", { n: data.results.length }), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnPdfConvert.disabled = false;
      btnPdfConvert.textContent = IC.t("btn.convert");
    }
  });

  /* ---------- Immagini -> PDF ---------- */
  const imgToPdfListEl = $("#imgToPdfList");
  const btnImgToPdf = $("#btnImgToPdf");
  const imgToPdfMaxSide = $("#imgToPdfMaxSide");
  const imgToPdfFiles = [];
  const IMG_PDF_EXT_RE = /\.(jpe?g|png|webp|bmp|tiff?|gif|hei[cf])$/i;

  $("input#imgToPdfIn").addEventListener("change", function () {
    const added = [...this.files];
    this.value = "";
    const wrong = added.find((f) => !IMG_PDF_EXT_RE.test(f.name));
    if (wrong) showToast(IC.t("dyn.fmt_unsupported", { name: wrong.name }), "err");
    addToList(imgToPdfFiles, added.filter((f) => IMG_PDF_EXT_RE.test(f.name)), 300);
    renderImgToPdf();
  });

  function renderImgToPdf() {
    renderOrderedList(imgToPdfListEl, imgToPdfFiles, renderImgToPdf);
  }

  btnImgToPdf.addEventListener("click", async () => {
    if (!imgToPdfFiles.length) return showToast(IC.t("dyn.no_images"), "err");
    const fd = new FormData();
    imgToPdfFiles.forEach((f) => fd.append("files", f));
    const ms = (imgToPdfMaxSide.value || "").trim();
    if (ms && +ms > 0) fd.append("max_side", ms);

    btnImgToPdf.disabled = true;
    btnImgToPdf.textContent = IC.t("btn.creating");
    try {
      const res = await fetch("/api/convert-images-to-pdf", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      setResults("images-pdf", data.results);
      showToast(IC.t("dyn.pdf_created", { n: data.images }), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnImgToPdf.disabled = false;
      btnImgToPdf.textContent = IC.t("btn.img2pdf");
    }
  });

  /* ---------- PDF -> testo (estrazione + OCR) ---------- */
  const txtPdfIn = $("input#txtPdfIn");
  const txtOcrSel = $("#txtOcr");
  const txtLang = $("#txtLang");
  const txtOcrStatus = $("#txtOcrStatus");
  const btnTxtExtract = $("#btnTxtExtract");
  const txtResult = $("#txtResult");
  const txtPreview = $("#txtPreview");
  const txtCopy = $("#txtCopy");
  const txtDownload = $("#txtDownload");
  let txtFile = null;
  let lastText = "";

  txtPdfIn.addEventListener("change", function () {
    txtFile = this.files[0] || null;
    this.value = "";
  });

  btnTxtExtract.addEventListener("click", async () => {
    if (!txtFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const fd = new FormData();
    fd.append("file", txtFile);
    fd.append("ocr", txtOcrSel.value);
    fd.append("lang", txtLang.value);
    fd.append("layout", $("#txtLayout").value);

    btnTxtExtract.disabled = true;
    btnTxtExtract.textContent = IC.t("btn.extracing");
    try {
      const res = await fetch("/api/pdf-to-text", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      lastText = data.text || "";
      txtPreview.textContent = lastText || IC.t("dyn.no_text");
      txtResult.hidden = false;
      txtDownload.href = data.results[0].download;
      txtDownload.textContent = IC.t("dyn.download_named", { name: data.results[0].name });
      // un toast solo: l'avviso, se c'è, non va coperto da quello di successo
      if (data.warning) showToast(data.warning, "warn");
      else showToast(IC.t("dyn.text_extracted", { n: (data.pages || []).length }), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnTxtExtract.disabled = false;
      btnTxtExtract.textContent = IC.t("btn.extract");
    }
  });

  txtCopy.addEventListener("click", async (e) => {
    e.preventDefault();
    await copyRecognizedText(lastText);
  });

  async function copyRecognizedText(text) {
    if (!text) return showToast(IC.t("dyn.nothing_to_copy"), "err");
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        document.body.removeChild(ta);
      }
      showToast(IC.t("dyn.text_copied"), "ok");
    } catch (err) {
      showToast(IC.t("dyn.copy_failed"), "err");
    }
  }

  /* ---------- Immagine -> testo / PDF ricercabile (OCR) ---------- */
  const txtImgIn = $("input#txtImgIn");
  const txtImgMode = $("#txtImgMode");
  const txtImgLang = $("#txtImgLang");
  const btnImgOcr = $("#btnImgOcr");
  const imgOcrTextResult = $("#imgOcrTextResult");
  const imgOcrTextPreview = $("#imgOcrTextPreview");
  const imgOcrTextCopy = $("#imgOcrTextCopy");
  let imgOcrText = null;
  function showImageOcrText(text) {
    imgOcrText = text;
    imgOcrTextResult.hidden = text === null;
    imgOcrTextPreview.textContent = text || IC.t("dyn.no_text");
    imgOcrTextCopy.disabled = !text;
  }
  imgOcrTextCopy.addEventListener("click", () => copyRecognizedText(imgOcrText));
  document.addEventListener("vscon:lang", () => showImageOcrText(imgOcrText));
  bindFileBatch($("#ocrImageBatch"), txtImgIn, btnImgOcr, "/api/image-ocr",
    () => ({ mode: txtImgMode.value, lang: txtImgLang.value }), showImageOcrText);

  /* ---------- Video -> mp4/webm, audio (mp3/m4a), GIF ---------- */
  const videoIn = $("input#videoIn");
  const videoOp = $("#videoOp");
  const videoFmt = $("#videoFmt");
  const videoCrf = $("#videoCrf");
  const vidTranscodeRow = $("#vidTranscodeRow");
  const vidGifRow = $("#vidGifRow");
  const videoGifFps = $("#videoGifFps");
  const videoGifWidth = $("#videoGifWidth");
  const videoGifStart = $("#videoGifStart");
  const videoGifEnd = $("#videoGifEnd");
  const videoStatus = $("#videoStatus");
  const btnVideoConvert = $("#btnVideoConvert");
  let videoFile = null;

  videoIn.addEventListener("change", function () {
    videoFile = this.files[0] || null;
    this.value = "";
  });

  videoOp.addEventListener("change", function () {
    vidTranscodeRow.hidden = this.value !== "convert";
    vidGifRow.hidden = this.value !== "gif";
  });

  btnVideoConvert.addEventListener("click", async () => {
    if (!videoFile) return showToast(IC.t("dyn.pick_video_first"), "err");
    const op = videoOp.value;
    const fd = new FormData();
    fd.append("file", videoFile);
    let url = "/api/jobs/video-convert";
    let okKey = "dyn.video_converted";
    if (op === "gif") {
      url = "/api/jobs/video-gif";
      okKey = "dyn.gif_created";
      if (videoGifFps.value) fd.append("fps", videoGifFps.value);
      if (videoGifWidth.value) fd.append("width", videoGifWidth.value);
      if (videoGifStart.value) fd.append("start", videoGifStart.value);
      if (videoGifEnd.value) fd.append("end", videoGifEnd.value);
    } else if (op === "audio_mp3" || op === "audio_m4a") {
      url = "/api/jobs/video-audio";
      okKey = "dyn.audio_extracted";
      fd.append("fmt", op === "audio_m4a" ? "m4a" : "mp3");
    } else {
      fd.append("fmt", videoFmt.value);
      if (videoCrf.value) fd.append("crf", videoCrf.value);
    }
    btnVideoConvert.disabled = true;
    btnVideoConvert.textContent = IC.t("btn.transcoding");
    try {
      const state = await runJob(url, fd);
      if (state && state.status === "done") {
        setResults("video", state.result.results);
        showToast(IC.t(okKey), "ok");
      }
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnVideoConvert.disabled = false;
      btnVideoConvert.textContent = IC.t("btn.convert");
    }
  });

  function downloadBlobResponse(res, fallbackName) {
    return res.blob().then((blob) => {
      const cd = res.headers.get("Content-Disposition") || "";
      const m = /filename\*?="?([^";]+)"?/.exec(cd);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = (m && m[1]) || fallbackName || "download";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
      return true;
    });
  }

  /* ---------- Extra: merge / split / rename (pannelli ora dentro PDF / Comprimi; i binding restano per-id) ---------- */

  /* --- Unisci PDF --- */
  const mergeIn = $("input#mergeIn");
  const mergeListEl = $("#mergeList");
  const btnMerge = $("#btnMerge");
  const mergeFiles = [];
  mergeIn.addEventListener("change", function () {
    const added = [...this.files];
    const wrong = added.find((f) => !f.name.toLowerCase().endsWith(".pdf"));
    if (wrong) showToast(IC.t("dyn.not_pdf", { name: wrong.name }), "err");
    addToList(mergeFiles, added.filter((f) => f.name.toLowerCase().endsWith(".pdf")), 40);
    this.value = "";
    renderMergeList();
  });
  function renderMergeList() {
    renderOrderedList(mergeListEl, mergeFiles, renderMergeList);
  }
  btnMerge.addEventListener("click", async () => {
    if (mergeFiles.length < 2) return showToast(IC.t("dyn.need_2_pdfs"), "err");
    const fd = new FormData();
    mergeFiles.forEach((f) => fd.append("files", f));
    btnMerge.disabled = true; btnMerge.textContent = IC.t("btn.merging");
    try {
      const res = await fetch("/api/merge-pdfs", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      setResults("pdf-merge", data.results);
      showToast(IC.t("dyn.pdf_merged", { pages: data.pages, inputs: data.inputs }), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnMerge.disabled = false; btnMerge.textContent = IC.t("btn.merge");
    }
  });

  /* --- Estrai pagine --- */
  const splitIn = $("input#splitIn");
  const splitPages = $("#splitPages");
  const splitMode = $("#splitMode");
  const btnSplit = $("#btnSplit");
  let splitFile = null;
  splitIn.addEventListener("change", function () { splitFile = this.files[0] || null; this.value = ""; });
  btnSplit.addEventListener("click", async () => {
    if (!splitFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const fd = new FormData();
    fd.append("file", splitFile);
    fd.append("pages", splitPages.value.trim());
    fd.append("separate", String(splitMode.value === "each"));
    btnSplit.disabled = true; btnSplit.textContent = IC.t("btn.extracting_pages");
    try {
      const res = await fetch("/api/split-pdf", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      setResults("pdf-split", data.results);
      showToast(IC.t("dyn.pages_extracted", { n: data.pages, total: data.total_pages_source }), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnSplit.disabled = false; btnSplit.textContent = IC.t("btn.extract");
    }
  });

  /* --- Rinomina --- */
  const renameMode = $("#renameMode");
  const renameValue = $("#renameValue");
  const renameValueLabel = $("#renameValueLabel");
  const renameNumRow = $("#renameNumRow");
  const renameReplaceRow = $("#renameReplaceRow");
  const renameReplace = $("#renameReplace");
  const renameStart = $("#renameStart");
  const renameStep = $("#renameStep");
  const renameSep = $("#renameSep");
  const renameIn = $("input#renameIn");
  const renameListEl = $("#renameList");
  const renamePreviewEl = $("#renamePreview");
  const btnRename = $("#btnRename");
  const btnRenamePreview = $("#btnRenamePreview");
  const renameFiles = [];
  renameIn.addEventListener("change", function () {
    addToList(renameFiles, [...this.files], 500);
    this.value = "";
    renderRenameList();
  });
  function renderRenameList() {
    renderOrderedList(renameListEl, renameFiles, renderRenameList);
    btnRenamePreview.hidden = !renameFiles.length;
    renamePreviewEl.hidden = true;
  }
  function renameLabelFor(mode) {
    if (mode === "prefix") return IC.t("cp.rn.label_prefix");
    if (mode === "suffix") return IC.t("cp.rn.label_suffix");
    if (mode === "find") return IC.t("cp.rn.label_find");
    return IC.t("cp.rn.label_num");
  }
  renameMode.addEventListener("change", () => {
    renameValueLabel.textContent = renameLabelFor(renameMode.value);
    renameNumRow.hidden = renameMode.value !== "number";
    renameReplaceRow.hidden = renameMode.value !== "find";
  });
  function buildRenameForm() {
    const fd = new FormData();
    renameFiles.forEach((f) => fd.append("files", f));
    return addRenameRule(fd);
  }
  function addRenameRule(fd) {
    fd.append("mode", renameMode.value);
    fd.append("value", renameValue.value || "");
    if (renameMode.value === "find") fd.append("replace", renameReplace.value);
    if (renameMode.value === "number") {
      fd.append("start", renameStart.value || "1");
      fd.append("step", renameStep.value || "1");
      fd.append("sep", renameSep.value);
    }
    return fd;
  }
  btnRenamePreview.addEventListener("click", async () => {
    if (!renameFiles.length) return showToast(IC.t("dyn.pick_files_first"), "err");
    const names = renameFiles.map((f) => f.name);
    const fd = new FormData();
    names.forEach((n) => fd.append("names", n));
    addRenameRule(fd);
    try {
      const res = await fetch("/api/rename-preview", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      renamePreviewEl.hidden = false;
      renamePreviewEl.innerHTML = data.mapping
        .map((m) => `<li class="file renameprev"><span class="fname">${esc(m.from)} → <b>${esc(m.to)}</b></span></li>`)
        .join("");
    } catch (err) {
      showToast(err.message || String(err), "err");
    }
  });
  btnRename.addEventListener("click", async () => {
    if (!renameFiles.length) return showToast(IC.t("dyn.pick_files_first"), "err");
    btnRename.disabled = true; btnRename.textContent = IC.t("btn.renaming");
    try {
      const res = await fetch("/api/rename-batch", { method: "POST", body: buildRenameForm() });
      if (!res.ok) {
        let msg = "Errore";
        try { const j = await res.json(); msg = (j && j.detail) || msg; } catch (_) {}
        throw new Error(msg);
      }
      await downloadBlobResponse(res, "versocon_renamed.zip");
      showToast(IC.t("dyn.rename_zip_ready"), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnRename.disabled = false; btnRename.textContent = IC.t("btn.crn");
    }
  });

  /* ---------- Comprimi: immagine ---------- */
  const cImgMode = $("#cImgMode");
  const cImgModeRowT = $("#cImgTargetRow");
  const cImgModeRowQ = $("#cImgQualityRow");
  const cImgTarget = $("#cImgTarget");
  const cImgQ = $("#cImgQ");
  const cImgMaxSide = $("#cImgMaxSide");
  const btnCImg = $("#btnCImg");

  function syncCImgMode() {
    const isT = cImgMode.value === "target";
    cImgModeRowT.hidden = !isT;
    cImgModeRowQ.hidden = isT;
  }
  cImgMode.addEventListener("change", syncCImgMode);
  syncCImgMode();
  bindFileBatch($("#cimg"), $("#cImgIn"), btnCImg, "/api/compress-image", () => {
    const settings = { fmt: $("#cImgFmt").value };
    if (cImgMode.value === "target") {
      if (!cImgTarget.reportValidity()) return null;
      settings.target_bytes = Number(cImgTarget.value) * 1024;
    } else {
      if (!cImgQ.reportValidity()) return null;
      settings.quality = cImgQ.value;
    }
    if (!cImgMaxSide.reportValidity()) return null;
    if (Number(cImgMaxSide.value) > 0) settings.max_side = cImgMaxSide.value;
    return settings;
  });

  /* ---------- Comprimi: PDF ---------- */
  let cPdfFile = null;
  const cPdfLevel = $("#cPdfLevel");
  const btnCPdf = $("#btnCPdf");
  $("input#cPdfIn").addEventListener("change", function () {
    cPdfFile = this.files[0] || null;
    this.value = "";
  });
  btnCPdf.addEventListener("click", async () => {
    if (!cPdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const fd = new FormData();
    fd.append("file", cPdfFile);
    fd.append("level", cPdfLevel.value);
    btnCPdf.disabled = true;
    btnCPdf.textContent = IC.t("btn.compressing");
    try {
      const res = await fetch("/api/compress-pdf", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      setResults("pdf", data.results);
      showToast(IC.t("dyn.pdf_compressed"), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnCPdf.disabled = false;
      btnCPdf.textContent = IC.t("btn.cpdf");
    }
  });

  /* ---------- Editor PDF ---------- */
  let edPdfFile = null;
  let edSigFile = null;
  let edPdfDoc = null;
  let edPdfPw = "";
  let edCurPage = 1;
  let edPageCount = 0;
  let edSigBox = { x: 50, y: 80, w: 30, rot: 0, op: 100 };
  const edAction = $("#edAction");
  const edStatus = $("#edStatus");
  const btnEdApply = $("#btnEdApply");
  const edDownload = $("#edDownload");
  const edCleanupInspect = $("#edCleanupInspect");
  const edCleanupStatus = $("#edCleanupStatus");
  let edCleanupCounts = null;
  const edPreview = document.getElementById("edPreview");
  const edPageEl = document.getElementById("edPage");
  const edCanvas = document.getElementById("edCanvas");
  const edSigOverlay = document.getElementById("edSigOverlay");
  const edSigImag = document.getElementById("edSigImag");
  const edPageEmpty = document.getElementById("edPageEmpty");
  const edPgLabel = document.getElementById("edPgLabel");
  const edPgSel = document.getElementById("edPgSel");
  const edPgPrev = document.getElementById("edPgPrev");
  const edPgNext = document.getElementById("edPgNext");
  const edZoomIn = document.getElementById("edZoomIn");
  const edZoomOut = document.getElementById("edZoomOut");
  const edZoomFit = document.getElementById("edZoomFit");
  const edZoomLabel = document.getElementById("edZoomLabel");
  const edPageWrap = edPageEl.parentElement;
  /* FEAT-E2: anteprima live dry-run (debounce + AbortController). */
  const edPrevImg = document.getElementById("edPrevImg");
  const edPrevBadge = document.getElementById("edPrevBadge");
  const edLeftPanel = document.querySelector("#subpdf-edit .ed-left");
  let edLastScale = 1;
  let edPrevTimer = null;
  let edPrevCtl = null;
  let edPrevSeq = 0;
  let edPrevUrl = null;
  let edApplyBusy = false;
  let edAppliedSig = null;  /* firma dell'ultima azione applicata (vedi edFormSignature) */
  let edUndo = [], edRedo = [];
  let edOriginalName = "";
  let edRotPending = 0;     /* rotazione pendente accumulata dalle frecce (0/90/180/270) */

  if (window.pdfjsLib) {
    window.pdfjsLib.GlobalWorkerOptions.workerSrc = "vendor/pdfjs/pdf.worker.min.js";
  }

  let overlayBound = false;
  function bindOverlayOnce() {
    if (overlayBound) return;
    overlayBound = true;
    bindOverlayGestures(edSigOverlay, edPageEl, (pct) => {
      edSigBox.x = pct.x; edSigBox.y = pct.y; edSigBox.w = pct.w;
    });
  }

  /* ---------- Editor v2: layer disegno (penna) + rettangoli redazione ---------- */
  const edInkLayer = document.getElementById("edInkLayer");
  const edRectLayer = document.getElementById("edRectLayer");
  /* Segni in attesa di «Applica», per numero di pagina: ognuno resta sulla
     pagina su cui è stato disegnato, anche sfogliando il documento. */
  let edInkMarks = {};
  let edRectMarks = {};
  const pageMarks = (marks) => marks[edCurPage] || (marks[edCurPage] = []);
  function marksPayload(marks) {
    const filled = Object.entries(marks).filter(([, list]) => list.length);
    return filled.length ? JSON.stringify(Object.fromEntries(filled)) : "";
  }
  function clearEdMarks() { edInkMarks = {}; edRectMarks = {}; redrawInk(); redrawRects(); }
  let edInkColor = "#e2382c";
  let edInkW = 2;
  let edRectDraft = null;

  function layerSize(layer) {
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round((edPageEl.clientWidth || 0) * dpr));
    const h = Math.max(1, Math.round((edPageEl.clientHeight || 0) * dpr));
    if (layer.width !== w) layer.width = w;
    if (layer.height !== h) layer.height = h;
  }
  function pctPoint(layer, e) {
    const r = layer.getBoundingClientRect();
    const cl = (v) => Math.max(0, Math.min(100, v));
    return [cl((e.clientX - r.left) / r.width * 100), cl((e.clientY - r.top) / r.height * 100)];
  }
  function redrawInk() {
    if (!edInkLayer) return;
    layerSize(edInkLayer);
    const ctx = edInkLayer.getContext("2d");
    const sx = edInkLayer.width / 100, sy = edInkLayer.height / 100;
    const lw = Math.max(1, edInkW * (edInkLayer.width / 600));
    ctx.clearRect(0, 0, edInkLayer.width, edInkLayer.height);
    ctx.strokeStyle = ctx.fillStyle = edInkColor;
    ctx.lineWidth = lw; ctx.lineCap = ctx.lineJoin = "round";
    pageMarks(edInkMarks).forEach((st) => {
      if (st.length === 1) {
        ctx.beginPath();
        ctx.arc(st[0][0] * sx, st[0][1] * sy, lw / 2, 0, Math.PI * 2);
        ctx.fill();
        return;
      }
      ctx.beginPath();
      st.forEach((p, i) => i ? ctx.lineTo(p[0] * sx, p[1] * sy) : ctx.moveTo(p[0] * sx, p[1] * sy));
      ctx.stroke();
    });
  }
  function redrawRects() {
    if (!edRectLayer) return;
    layerSize(edRectLayer);
    const ctx = edRectLayer.getContext("2d");
    const sx = edRectLayer.width / 100, sy = edRectLayer.height / 100;
    const fill = (document.getElementById("edRedactFill") || {}).value || "#000000";
    ctx.clearRect(0, 0, edRectLayer.width, edRectLayer.height);
    const all = edRectDraft ? pageMarks(edRectMarks).concat([edRectDraft]) : pageMarks(edRectMarks);
    ctx.fillStyle = fill; ctx.strokeStyle = "#e2382c"; ctx.lineWidth = 1.5; ctx.setLineDash([5, 3]);
    all.forEach((r) => {
      const x = r[0] * sx, y = r[1] * sy, w = r[2] * sx, h = r[3] * sy;
      ctx.globalAlpha = 0.45; ctx.fillRect(x, y, w, h);
      ctx.globalAlpha = 1; ctx.strokeRect(x, y, w, h);
    });
  }
  function syncDrawLayers() {
    const act = edAction.value;
    const redactMode = (document.getElementById("edRedactMode") || {}).value;
    if (edInkLayer) {
      edInkLayer.hidden = act !== "ink";
      edInkLayer.style.pointerEvents = act === "ink" ? "auto" : "none";
      if (act === "ink") redrawInk();
    }
    if (edRectLayer) {
      const on = act === "redact" && redactMode === "rect";
      const needle = document.getElementById("edRedactNeedle");
      if (needle) needle.hidden = needle.previousElementSibling.hidden = redactMode === "rect";
      edRectLayer.hidden = !on;
      edRectLayer.style.pointerEvents = on ? "auto" : "none";
      if (on) redrawRects();
    }
  }
  if (edInkLayer) {
    let drawing = false;
    edInkLayer.addEventListener("pointerdown", (e) => {
      if (edInkLayer.hidden) return;
      drawing = true;
      pageMarks(edInkMarks).push([pctPoint(edInkLayer, e)]);
      try { edInkLayer.setPointerCapture(e.pointerId); } catch (_) {}
      redrawInk();
    });
    edInkLayer.addEventListener("pointermove", (e) => {
      if (!drawing) return;
      const strokes = pageMarks(edInkMarks);
      strokes[strokes.length - 1].push(pctPoint(edInkLayer, e));
      redrawInk();
    });
    const inkEnd = (e) => {
      drawing = false;
      try { edInkLayer.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    edInkLayer.addEventListener("pointerup", inkEnd);
    edInkLayer.addEventListener("pointercancel", inkEnd);
    const cEl = document.getElementById("edInkColor");
    if (cEl) cEl.addEventListener("input", () => { edInkColor = cEl.value; redrawInk(); });
    const wEl = document.getElementById("edInkWidth");
    if (wEl) wEl.addEventListener("input", () => { edInkW = +wEl.value || 2; redrawInk(); });
    const clr = document.getElementById("btnInkLayerClear");
    if (clr) clr.addEventListener("click", () => { edInkMarks[edCurPage] = []; redrawInk(); });
  }
  if (edRectLayer) {
    let start = null;
    edRectLayer.addEventListener("pointerdown", (e) => {
      if (edRectLayer.hidden) return;
      start = pctPoint(edRectLayer, e);
      edRectDraft = [start[0], start[1], 0, 0];
      try { edRectLayer.setPointerCapture(e.pointerId); } catch (_) {}
      redrawRects();
    });
    edRectLayer.addEventListener("pointermove", (e) => {
      if (!start) return;
      const p = pctPoint(edRectLayer, e);
      edRectDraft = [Math.min(start[0], p[0]), Math.min(start[1], p[1]),
                     Math.abs(p[0] - start[0]), Math.abs(p[1] - start[1])];
      redrawRects();
    });
    const rectEnd = (e) => {
      if (start && edRectDraft && edRectDraft[2] > 0.5 && edRectDraft[3] > 0.5) {
        pageMarks(edRectMarks).push(edRectDraft);
      }
      start = null; edRectDraft = null;
      try { edRectLayer.releasePointerCapture(e.pointerId); } catch (_) {}
      redrawRects();
    };
    edRectLayer.addEventListener("pointerup", rectEnd);
    edRectLayer.addEventListener("pointercancel", rectEnd);
    const modeEl = document.getElementById("edRedactMode");
    if (modeEl) modeEl.addEventListener("change", () => { syncDrawLayers(); scheduleEdPreview(0, true); });
    const fillEl = document.getElementById("edRedactFill");
    if (fillEl) fillEl.addEventListener("input", redrawRects);
    const clr = document.getElementById("btnRedactClear");
    if (clr) clr.addEventListener("click", () => { edRectMarks[edCurPage] = []; redrawRects(); });
  }
  /* ---------- Editor v2: anteprima posizione (timbro: riquadro, nota/testo: marker) ---------- */
  const edStampBox = document.getElementById("edStampBox");
  const edPlaceMark = document.getElementById("edPlaceMark");
  const ED_PLACE_INPUTS = [
    "edNoteX", "edNoteY", "edTextX", "edTextY",
    "edStampX", "edStampY", "edStampW", "edStampH", "edStampRotate",
  ];
  function redrawPlacePreview() {
    const act = edAction.value;
    const ready = !!(edPreview && !edPreview.hidden);
    if (edPlaceMark) {
      const onMark = ready && (act === "note" || act === "text");
      edPlaceMark.hidden = !onMark;
      if (onMark) {
        const x = (document.getElementById(act === "note" ? "edNoteX" : "edTextX") || {}).value;
        const y = (document.getElementById(act === "note" ? "edNoteY" : "edTextY") || {}).value;
        edPlaceMark.style.left = (+x || 0) + "%";
        edPlaceMark.style.top = (+y || 0) + "%";
      }
    }
    if (edStampBox) {
      const onStamp = ready && act === "stamp";
      edStampBox.hidden = !onStamp;
      if (onStamp) {
        const g = (id) => { const el = document.getElementById(id); return el ? +el.value || 0 : 0; };
        edStampBox.style.left = g("edStampX") + "%";
        edStampBox.style.top = g("edStampY") + "%";
        edStampBox.style.width = g("edStampW") + "%";
        edStampBox.style.height = g("edStampH") + "%";
        const rot = document.getElementById("edStampRotate");
        edStampBox.style.transform = "rotate(" + ((rot && +rot.value) || 0) + "deg)";
      }
    }
  }
  ED_PLACE_INPUTS.forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("input", redrawPlacePreview);
    if (el) el.addEventListener("change", redrawPlacePreview);
  });
  function edPlaceFromClick(e) {
    const act = edAction.value;
    if (!["note", "text", "stamp"].includes(act)) return;
    if (!edPreview || edPreview.hidden) return;
    if (edSigOverlay && !edSigOverlay.hidden && edSigOverlay.contains(e.target)) return;
    if ((edInkLayer && !edInkLayer.hidden) || (edRectLayer && !edRectLayer.hidden)) return;
    const r = edPageEl.getBoundingClientRect();
    if (!r.width || !r.height) return;
    const x = Math.max(0, Math.min(100, (e.clientX - r.left) / r.width * 100));
    const y = Math.max(0, Math.min(100, (e.clientY - r.top) / r.height * 100));
    const map = { note: ["edNoteX", "edNoteY"], text: ["edTextX", "edTextY"], stamp: ["edStampX", "edStampY"] }[act];
    const xi = document.getElementById(map[0]), yi = document.getElementById(map[1]);
    if (!xi || !yi) return;
    const w = act === "stamp" ? (+(document.getElementById("edStampW") || {}).value || 0) : 0;
    const h = act === "stamp" ? (+(document.getElementById("edStampH") || {}).value || 0) : 0;
    xi.value = Math.max(0, Math.min(100, x - w / 2)).toFixed(1);
    yi.value = Math.max(0, Math.min(100, y - h / 2)).toFixed(1);
    redrawPlacePreview();
  }
  edPageEl.addEventListener("click", edPlaceFromClick);

  function   applySigBoxToDom() {
    edSigOverlay.hidden = !edSigFile;
    if (!edSigFile) return;
    edSigOverlay.style.left = edSigBox.x + "%";
    edSigOverlay.style.top = edSigBox.y + "%";
    edSigOverlay.style.width = edSigBox.w + "%";
    edSigOverlay.style.height = "";
    edSigOverlay.style.setProperty("--rot", (edSigBox.rot || 0) + "deg");
    edSigImag.style.opacity = edSigBox.op / 100;
  }

  function setEmpty(msg) {
    edPageEmpty.hidden = !msg;
    if (msg) edPageEmpty.querySelector("p").textContent = msg;
  }

  let edRenderToken = 0;
  let edRenderTask = null;
  const ED_ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3];
  let edZoom = 1;

  function fitWidthCss() {
    const avail = edPageWrap ? edPageWrap.clientWidth - 24 : 0;
    return Math.min(1280, Math.max(240, avail || 640));
  }

  function syncZoomUI() {
    if (edZoomLabel) edZoomLabel.textContent = Math.round(edZoom * 100) + "%";
    if (edZoomOut) edZoomOut.disabled = edZoom <= ED_ZOOM_STEPS[0];
    if (edZoomIn) edZoomIn.disabled = edZoom >= ED_ZOOM_STEPS[ED_ZOOM_STEPS.length - 1];
    if (edPageWrap) edPageWrap.classList.toggle("ed-zoomed", edZoom > 1);
  }

  function resetWrapScroll() {
    if (edPageWrap) { edPageWrap.scrollTop = 0; edPageWrap.scrollLeft = 0; }
  }

  function setZoom(z) {
    const min = ED_ZOOM_STEPS[0], max = ED_ZOOM_STEPS[ED_ZOOM_STEPS.length - 1];
    const clamped = Math.max(min, Math.min(max, z));
    if (clamped === edZoom) return;
    edZoom = clamped;
    syncZoomUI();
    renderEdPage();
  }

  function stepZoom(dir) {
    const idx = ED_ZOOM_STEPS.findIndex((s) => (dir > 0 ? s > edZoom + 0.001 : s >= edZoom - 0.001));
    if (idx === -1) return;
    setZoom(dir > 0 ? ED_ZOOM_STEPS[idx] : ED_ZOOM_STEPS[Math.max(0, idx - 1)]);
  }

  async function renderEdPage() {
    if (!edPdfDoc) return;
    scheduleEdPreview(0);
    const token = ++edRenderToken;
    const page = await edPdfDoc.getPage(edCurPage);
    if (token !== edRenderToken) return;
    if (edRenderTask) {
      /* pdf.js rifiuta due disegni sullo stesso canvas: aspetta la fine del primo. */
      edRenderTask.cancel();
      try { await edRenderTask.promise; } catch (_) {}
      if (token !== edRenderToken) return;
    }
    setEmpty("");
    /* La rotazione pendente delle frecce viene mostrata anche dal canvas: così
       card e anteprima server hanno lo stesso aspect e l'immagine non si stira. */
    const rot = ((page.rotate || 0) + edPendingRotation()) % 360;
    const vp1 = page.getViewport({ scale: 1, rotation: rot });
    const dpr = window.devicePixelRatio || 1;
    const scale = (fitWidthCss() / vp1.width) * edZoom;
    edLastScale = scale;
    const vp2 = page.getViewport({ scale: scale * dpr, rotation: rot });
    const cssW = Math.round(vp2.width / dpr);
    const cssH = Math.round(vp2.height / dpr);
    edCanvas.width  = Math.floor(vp2.width);
    edCanvas.height = Math.floor(vp2.height);
    edCanvas.style.width  = cssW + "px";
    edCanvas.style.height = cssH + "px";
    edPageEl.style.width = (cssW + 4) + "px";
    syncDrawLayers();
    redrawPlacePreview();
    const ctx = edCanvas.getContext("2d");
    ctx.clearRect(0, 0, edCanvas.width, edCanvas.height);
    edCanvas.hidden = false;
    try {
      const task = page.render({ canvasContext: ctx, viewport: vp2 });
      edRenderTask = task;
      try { await task.promise; } finally { if (edRenderTask === task) edRenderTask = null; }
    } catch (e) {
      if (token === edRenderToken) {
        setEmpty(IC.t("dyn.render_err", { msg: (e && e.message ? e.message : e) }));
        edCanvas.hidden = true;
        edPageEl.style.width = "";
        showToast(IC.t("dyn.render_failed"), "err");
      }
    }
  }

  async function loadEdPreview(file, keepView = false) {
    const keepPage = keepView ? edCurPage : 1;
    const keepZoom = keepView ? edZoom : 1;
    if (!keepView) clearEdPreview();
    if (!file) {
      if (edPdfDoc) { try { edPdfDoc.destroy(); } catch (e) {} edPdfDoc = null; }
      edPreview.hidden = true;
      edPageCount = 0; edSigFile = null; edSigBox = { x: 50, y: 80, w: 30, rot: 0, op: 100 };
      edPageEl.style.width = "";
      applySigBoxToDom();
      return;
    }
    if (!window.pdfjsLib) {
      showToast(IC.t("dyn.pdfjs_missing"), "err");
      edPreview.hidden = false;
      setEmpty(IC.t("dyn.ed_no_preview"));
      edCanvas.hidden = true;
      return;
    }
    edPreview.hidden = false;
    if (edPdfDoc) { try { edPdfDoc.destroy(); } catch (e) {} edPdfDoc = null; }
    bindOverlayOnce();
    edStatus.textContent = IC.t("dyn.preview_loading");
    edPageCount = 0; edCurPage = 1;
    edPgSel.innerHTML = "";
    setEmpty(IC.t("dyn.ed_page_loading"));
    try {
      const buf = await file.arrayBuffer();
      edPdfDoc = await window.pdfjsLib.getDocument({ data: buf, password: edPdfPw || undefined, isEvalSupported: false }).promise;
      edPageCount = edPdfDoc.numPages;
      edCurPage = Math.min(Math.max(1, keepPage), edPageCount);
      syncPager();
      edZoom = keepZoom;
      syncZoomUI();
      resetWrapScroll();
      edPgSel.innerHTML = "";
      for (let i = 1; i <= edPageCount; i++) {
        const o = document.createElement("option");
        o.value = i; o.textContent = i;
        edPgSel.appendChild(o);
      }
      edPgSel.value = String(edCurPage);
      edStatus.textContent = "";
      await renderEdPage();
    } catch (e) {
      const locked = e && (e.name === "PasswordException" || e.code === 1);
      edPdfDoc = null;
      edPageCount = 0;
      edPgSel.innerHTML = "";
      syncPager();
      clearEdPreview();
      edCanvas.hidden = true;
      if (locked) {
        edStatus.textContent = "";
        setEmpty(IC.t("dyn.pdf_locked"));
      } else {
        edStatus.textContent = IC.t("dyn.err_preview", { msg: (e && e.message ? e.message : e) });
        setEmpty(IC.t("dyn.err_preview", { msg: (e && e.message ? e.message : e) }));
      }
    }
    applySigBoxToDom();
  }

  /* I campi «Pagina» degli strumenti seguono sempre la pagina visibile (e
     viceversa): ciò che si vede è ciò che si modifica. */
  const ED_PAGE_INPUTS = ["edSigPage", "edAnnoPage", "edNotePage", "edInkPage",
    "edStampPage", "edTextPage", "edRedactPage"].map((id) => document.getElementById(id)).filter(Boolean);
  function goToEdPage(n) {
    const page = Math.min(Math.max(1, Math.round(+n) || 1), edPageCount || 1);
    if (page !== edCurPage) {
      edCurPage = page;
      resetWrapScroll();
      scheduleEdPreview(0, true);
      renderEdPage();
    }
    syncPager();
  }
  ED_PAGE_INPUTS.forEach((el) => el.addEventListener("change", () => goToEdPage(el.value)));

  function syncPager() {
    ED_PAGE_INPUTS.forEach((el) => { el.max = edPageCount || 1; el.value = edCurPage; });
    if (edPgLabel) edPgLabel.textContent = edPageCount ? `${edCurPage} / ${edPageCount}` : "-";
    if (edPgSel && edPgSel.options.length) edPgSel.value = String(edCurPage);
    if (edPgPrev) edPgPrev.disabled = !edPageCount || edCurPage <= 1;
    if (edPgNext) edPgNext.disabled = !edPageCount || edCurPage >= edPageCount;
  }

  edPgPrev.addEventListener("click", () => goToEdPage(edCurPage - 1));
  edPgNext.addEventListener("click", () => goToEdPage(edCurPage + 1));
  edPgSel.addEventListener("change", () => goToEdPage(edPgSel.value));

  if (edZoomIn) edZoomIn.addEventListener("click", () => stepZoom(1));
  if (edZoomOut) edZoomOut.addEventListener("click", () => stepZoom(-1));
  if (edZoomFit) edZoomFit.addEventListener("click", () => setZoom(1));
  if (edPageWrap) edPageWrap.addEventListener("wheel", (e) => {
    if (!e.ctrlKey) return;
    e.preventDefault();
    stepZoom(e.deltaY < 0 ? 1 : -1);
  }, { passive: false });

  let edResizeT = null;
  window.addEventListener("resize", () => {
    if (!edPdfDoc) return;
    clearTimeout(edResizeT);
    edResizeT = setTimeout(() => { renderEdPage(); }, 150);
  });

  let edPan = null;
  if (edPageWrap) {
    edPageWrap.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || edZoom <= 1) return;
      if (edSigOverlay && edSigOverlay.contains(e.target)) return;
      edPan = { x: e.clientX, y: e.clientY, sl: edPageWrap.scrollLeft, st: edPageWrap.scrollTop };
      edPageWrap.classList.add("ed-panning");
      edPageWrap.setPointerCapture(e.pointerId);
    });
    edPageWrap.addEventListener("pointermove", (e) => {
      if (!edPan) return;
      edPageWrap.scrollLeft = edPan.sl - (e.clientX - edPan.x);
      edPageWrap.scrollTop  = edPan.st - (e.clientY - edPan.y);
      e.preventDefault();
    });
    const edPanEnd = (e) => {
      if (!edPan) return;
      edPan = null;
      edPageWrap.classList.remove("ed-panning");
      try { edPageWrap.releasePointerCapture(e.pointerId); } catch (err) {}
    };
    edPageWrap.addEventListener("pointerup", edPanEnd);
    edPageWrap.addEventListener("pointercancel", edPanEnd);
  }
  syncZoomUI();

  function bindOverlayGestures(overlay, pageHost, onBoxChange) {
    const getBox = () => {
      const pr = pageHost.getBoundingClientRect();
      const b = overlay.getBoundingClientRect();
      const cx = (b.left + b.width / 2 - pr.left) / pr.width * 100;
      const cy = (b.top + b.height / 2 - pr.top) / pr.height * 100;
      const w = (b.width / pr.width) * 100;
      return { x: Math.round(cx * 10) / 10, y: Math.round(cy * 10) / 10, w: Math.max(1, Math.round(w * 10) / 10) };
    };
    const clampB = (b) => {
      b.x = Math.max(0, Math.min(100, b.x));
      b.y = Math.max(0, Math.min(100, b.y));
      b.w = Math.max(1, Math.min(100, b.w));
      return b;
    };
    let drag = null;
    overlay.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const h = e.target && e.target.dataset ? e.target.dataset.h : null;
      drag = h ? { mode: "resize", h, start: e, b: getBox() } : { mode: "move", start: e, b: getBox() };
      overlay.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    overlay.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const pr = pageHost.getBoundingClientRect();
      const dx = (e.clientX - drag.start.clientX) / pr.width * 100;
      const dy = (e.clientY - drag.start.clientY) / pr.height * 100;
      let nb = { x: drag.b.x, y: drag.b.y, w: drag.b.w };
      if (drag.mode === "move") {
        nb.x += dx; nb.y += dy;
      } else if (drag.h === "nw" || drag.h === "sw") {
        nb.w = drag.b.w - dx;
      } else if (drag.h === "ne" || drag.h === "se") {
        nb.w = drag.b.w + dx;
      }
      nb.w = Math.max(1, nb.w);
      nb = clampB(nb);
      overlay.style.left = nb.x + "%";
      overlay.style.top = nb.y + "%";
      overlay.style.width = nb.w + "%";
      if (onBoxChange) onBoxChange(nb);
    });
    const end = (e) => {
      if (!drag) return;
      drag = null;
      try { overlay.releasePointerCapture(e.pointerId); } catch (err) {}
    };
    overlay.addEventListener("pointerup", end);
    overlay.addEventListener("pointercancel", end);
  }

  $("input#edPdfIn").addEventListener("change", function () {
    edPdfFile = this.files[0] || null;
    edOriginalName = edPdfFile ? edPdfFile.name : "";
    edUndo = []; edRedo = []; syncEdHistory();
    edAppliedSig = null;
    edRotPending = 0; edUpdateRotUI();
    clearEdMarks();
    edDownload.hidden = true;
    resetEdCleanupStatus();
    edPdfPw = "";
    edSigBox = { x: 50, y: 80, w: 30, rot: 0, op: 100 };
    const formBox = document.getElementById("edFormFields");
    if (formBox) formBox.innerHTML = "";
    loadEdPreview(edPdfFile);
  });
  function resetEdCleanupStatus() {
    edCleanupCounts = null;
    edCleanupStatus.hidden = true;
    edCleanupStatus.textContent = "";
  }
  edCleanupInspect.addEventListener("click", async () => {
    if (!edPdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const file = edPdfFile;
    const restoreFocus = document.activeElement === edCleanupInspect;
    const fd = new FormData();
    fd.append("file", file);
    edCleanupInspect.disabled = true;
    edCleanupCounts = null;
    edCleanupStatus.hidden = false;
    edCleanupStatus.textContent = IC.t("pdf.edit.cleanup_checking");
    try {
      const response = await fetch("/api/pdf-cleanup-info", { method: "POST", body: fd });
      const data = await response.json();
      if (edPdfFile !== file) return;
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : IC.t("dyn.generic_error"));
      edCleanupCounts = data;
      edCleanupStatus.textContent = IC.t("pdf.edit.cleanup_counts", data);
    } catch (error) {
      if (edPdfFile !== file) return;
      edCleanupCounts = null;
      edCleanupStatus.textContent = error.message || IC.t("dyn.generic_error");
    } finally {
      edCleanupInspect.disabled = false;
      if (restoreFocus && !edBlocks.cleanup.hidden && document.activeElement === document.body) edCleanupInspect.focus();
    }
  });
  document.addEventListener("vscon:lang", () => {
    if (edCleanupCounts) edCleanupStatus.textContent = IC.t("pdf.edit.cleanup_counts", edCleanupCounts);
  });
  $("input#edSigImg").addEventListener("change", function () {
    const f = this.files[0] || null;
    if (f) {
      edSigFile = f;
      const u = URL.createObjectURL(f);
      edSigImag.src = u;
    } else {
      edSigFile = null;
    }
    applySigBoxToDom();
  });
  const ED_ACTIONS = ["rotate", "delete", "reorder", "watermark", "signature",
    "annotate", "note", "ink", "stamp", "text", "redact", "replace",
    "number", "headerfooter", "insertpage", "extract", "form",
    "protect", "unprotect", "cleanup", "searchable"];
  const edBlocks = {};
  ED_ACTIONS.forEach((a) => { edBlocks[a] = document.getElementById("edBlock-" + a); });
  let inkPadOpen = false;
  let edBlockCollapsed = false;  /* ripremere il tasto funzione collassa i parametri */
  function syncEdBlock() {
    const act = edAction.value;
    const host = document.getElementById("edBlocksHost");
    const btn = document.querySelector('#edTools .ed-tool[data-tool="' + act + '"]');
    for (const [k, el] of Object.entries(edBlocks)) {
      if (!el) continue;
      const active = (k === act);
      el.hidden = !active || edBlockCollapsed;
      if (active && !edBlockCollapsed && btn) {
        /* Parametri subito sotto il bottone premuto, non in fondo al pannello. */
        if (el.previousElementSibling !== btn) btn.insertAdjacentElement("afterend", el);
        el.classList.add("ed-block-inline");
      } else if (host && el.parentElement !== host) {
        el.classList.remove("ed-block-inline");
        host.appendChild(el);
      }
    }
    const pad = document.getElementById("edSignPad");
    if (pad) pad.hidden = (act !== "signature" || !inkPadOpen);
    const sigHint = document.getElementById("edHintSig");
    if (sigHint) sigHint.hidden = (act !== "signature");
    edUpdateRotUI();
    syncDrawLayers();
    redrawPlacePreview();
    updateEdToolsActive();
    scheduleEdPreview(0, true);
  }
  /* Griglia strumenti (la select #edAction resta come stato, nascosta). */
  const ED_TOOLS = [
    ["pdf.edit.group_pages", ["rotate", "delete", "reorder", "insertpage", "extract"]],
    ["pdf.edit.group_mark", ["annotate", "note", "ink", "stamp"]],
    ["pdf.edit.group_text", ["watermark", "text", "redact", "replace"]],
    ["pdf.edit.group_doc", ["signature", "number", "headerfooter"]],
    ["pdf.edit.group_form", ["form"]],
    ["pdf.edit.group_secure", ["protect", "unprotect", "cleanup", "searchable"]],
  ];
  const ED_TOOL_KEY = { watermark: "wm", signature: "sig", headerfooter: "hf" };
  /* Icone monocromatiche della griglia strumenti (solo tema Pro). */
  const ED_TOOL_ICONS = {
    rotate: '<path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/>',
    delete: '<path d="M4 6h16"/><path d="M9 6V4h6v2"/><path d="M6 6l1 15h10l1-15"/>',
    reorder: '<path d="M8 4v16m0-16-3 3m3-3 3 3"/><path d="M16 20V4m0 16 3-3m-3 3-3-3"/>',
    insertpage: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/><path d="M12 12v4m-2-2h4"/>',
    extract: '<path d="M6 3a3 3 0 1 0 0 6 3 3 0 0 0 0-6z"/><path d="M6 15a3 3 0 1 0 0 6 3 3 0 0 0 0-6z"/><path d="M20 4 7 9m13 11L7 15l10-6"/>',
    annotate: '<path d="m9 11-6 6v3h3l6-6"/><path d="m13 7 4-4 4 4-4 4z"/><path d="m11 9 4 4"/>',
    note: '<path d="M4 4h13l3 3v13H4z"/><path d="M8 9h8M8 13h5"/>',
    ink: '<path d="M20 4c-4 1-8 4-10 8-1 2-2 5-4 8 3-1 6-3 8-5 3-3 5-7 6-11z"/><path d="m6 18 6-6"/>',
    stamp: '<rect x="3" y="17" width="18" height="4" rx="1"/><path d="M6 13c0-2 2-3 2-5a4 4 0 0 1 8 0c0 2 2 3 2 5z"/>',
    watermark: '<path d="M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z"/>',
    text: '<path d="M5 6V4h14v2"/><path d="M12 4v16"/><path d="M9 20h6"/>',
    redact: '<rect x="4" y="6" width="16" height="5" rx="1"/><path d="M4 15h16M4 19h10"/>',
    replace: '<path d="M4 7h11m0 0-3-3m3 3-3 3"/><path d="M20 17H9m0 0 3-3m-3 3 3 3"/>',
    signature: '<path d="M3 18c3 0 5-2 7-5s3-6 5-6 2 2 1 4-1 3 0 3 2 0 3-1"/><path d="M4 21h16"/>',
    number: '<path d="M5 9h14M5 15h14M9 4 7 20M17 4l-2 16"/>',
    headerfooter: '<rect x="4" y="5" width="16" height="4" rx="1"/><rect x="4" y="15" width="16" height="4" rx="1"/>',
    form: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h4"/>',
    protect: '<rect x="4" y="10" width="16" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
    unprotect: '<rect x="4" y="10" width="16" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 7.5-2"/>',
    cleanup: '<path d="M4 20h16M8 16l7-10 5 4-5 7H9zM11 12l5 4"/>',
    searchable: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
  };
  function edToolLabel(k) {
    const raw = IC.t("pdf.edit." + (ED_TOOL_KEY[k] || k));
    return isProTheme() ? stripEmoji(raw) : raw;
  }
  function renderEdTools() {
    const box = document.getElementById("edTools");
    if (!box) return;
    box.setAttribute("aria-label", IC.t("pdf.edit.action"));
    box.innerHTML = ED_TOOLS.map(([group, keys]) =>
      `<h5>${IC.t(group)}</h5>` + keys.map((k) => {
        const ico = ED_TOOL_ICONS[k]
          ? `<svg class="tool-ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ED_TOOL_ICONS[k]}</svg>`
          : "";
        return `<button class="ed-tool" type="button" data-tool="${k}" aria-pressed="${k === edAction.value}">${ico}<span class="tool-lbl">${edToolLabel(k)}</span></button>`;
      }).join("")
    ).join("");
  }
  function updateEdToolsActive() {
    document.querySelectorAll("#edTools .ed-tool").forEach((b) => {
      const active = b.getAttribute("data-tool") === edAction.value;
      b.setAttribute("aria-pressed", String(active));
      b.setAttribute("aria-expanded", String(active && !edBlockCollapsed));
    });
  }
  const edToolsBox = document.getElementById("edTools");
  if (edToolsBox) edToolsBox.addEventListener("click", (e) => {
    const btn = e.target.closest(".ed-tool");
    if (!btn) return;
    const tool = btn.getAttribute("data-tool");
    if (tool === edAction.value) {
      edBlockCollapsed = !edBlockCollapsed;  /* ripremere lo stesso tasto: collassa/espandi */
    } else {
      edAction.value = tool;
      edBlockCollapsed = false;
    }
    syncEdBlock();
    btn.focus();
  });
  edAction.addEventListener("change", () => { edBlockCollapsed = false; syncEdBlock(); });
  renderEdTools();
  syncEdBlock();
  const pairs = [
    ["edWmSize", "edWmSizeVal", (v) => v],
    ["edWmOpacity", "edWmOpVal", (v) => v],
    ["edSigRot", "edSigRotVal", (v) => (+v) + "°"],
    ["edSigOpacity", "edSigOpVal", (v) => v],
    ["edAnnoOpacity", "edAnnoOpVal", (v) => v],
  ];
  for (const [id, labelId, fmt] of pairs) {
    const el = document.getElementById(id);
    const lab = document.getElementById(labelId);
    if (el && lab) {
      el.addEventListener("input", () => {
        lab.textContent = fmt(el.value);
        if (id === "edSigRot") {
          edSigBox.rot = +el.value;
          edSigOverlay.style.setProperty("--rot", edSigBox.rot + "deg");
        } else if (id === "edSigOpacity") {
          edSigBox.op = +el.value;
          edSigImag.style.opacity = edSigBox.op / 100;
        }
      });
    }
  }
  const btnSigReset = document.getElementById("btnSigResetPos");
  if (btnSigReset) btnSigReset.addEventListener("click", () => {
    edSigBox.x = 50; edSigBox.y = 80; edSigBox.rot = 0;
    const r = document.getElementById("edSigRot"); if (r) { r.value = "0"; }
    const rv = document.getElementById("edSigRotVal"); if (rv) rv.textContent = "0°";
    applySigBoxToDom();
  });
  const btnSigClear = document.getElementById("btnSigClear");
  if (btnSigClear) btnSigClear.addEventListener("click", () => {
    if (edSigImag.src && edSigImag.src.startsWith("blob:")) URL.revokeObjectURL(edSigImag.src);
    edSigImag.removeAttribute("src");
    edSigFile = null;
    const inp = document.getElementById("edSigImg");
    if (inp) inp.value = "";
    applySigBoxToDom();
  });

  /* ---------- InkPad (firma mano) ---------- */
  const inkPad = document.getElementById("inkPad");
  const inkCtx = inkPad ? inkPad.getContext("2d") : null;
  let inkDrawing = false;
  let inkLast = null;
  let inkStrokes = [];
  let inkColor = "#1a1a2e";
  let inkSize = 4;
  function inkWhite() {
    /* Fondo trasparente: la firma non deve coprire il documento. */
    inkCtx.clearRect(0, 0, inkPad.width, inkPad.height);
    inkStrokes = [];
  }
  function inkPoint(e) {
    const r = inkPad.getBoundingClientRect();
    return {
      x: (e.clientX - r.left) / r.width * inkPad.width,
      y: (e.clientY - r.top) / r.height * inkPad.height,
    };
  }
  function inkStroke(st) {
    inkCtx.strokeStyle = st.c; inkCtx.lineWidth = st.s;
    inkCtx.lineCap = "round"; inkCtx.lineJoin = "round";
    inkCtx.beginPath();
    st.points.forEach((p, idx) => { if (idx === 0) inkCtx.moveTo(p.x, p.y); else inkCtx.lineTo(p.x, p.y); });
    inkCtx.stroke();
  }
  /* Solo il tratto, senza i margini vuoti: la larghezza scelta è quella della firma. */
  function inkCropped() {
    const pts = inkStrokes.flatMap((st) => st.points.map((p) => [p.x, p.y, st.s]));
    const x0 = Math.max(0, Math.floor(Math.min(...pts.map((p) => p[0] - p[2]))));
    const y0 = Math.max(0, Math.floor(Math.min(...pts.map((p) => p[1] - p[2]))));
    const x1 = Math.min(inkPad.width, Math.ceil(Math.max(...pts.map((p) => p[0] + p[2]))));
    const y1 = Math.min(inkPad.height, Math.ceil(Math.max(...pts.map((p) => p[1] + p[2]))));
    const out = document.createElement("canvas");
    out.width = Math.max(1, x1 - x0); out.height = Math.max(1, y1 - y0);
    out.getContext("2d").drawImage(inkPad, x0, y0, out.width, out.height, 0, 0, out.width, out.height);
    return out;
  }
  if (inkPad) {
    inkWhite();
    inkPad.addEventListener("pointerdown", (e) => {
      inkDrawing = true;
      inkLast = inkPoint(e);
      inkPad.setPointerCapture(e.pointerId);
      const p = inkLast;
      inkLast = null;
      inkCtx.beginPath();
      inkCtx.moveTo(p.x, p.y); inkCtx.lineTo(p.x + 0.1, p.y + 0.1);
      inkCtx.strokeStyle = inkColor; inkCtx.lineWidth = inkSize;
      inkCtx.lineCap = "round"; inkCtx.lineJoin = "round";
      inkCtx.stroke();
      inkStrokes.push({ points: [p], c: inkColor, s: inkSize });
    });
    inkPad.addEventListener("pointermove", (e) => {
      if (!inkDrawing) return;
      const p = inkPoint(e);
      const prev = inkStrokes[inkStrokes.length - 1];
      if (prev) {
        const lp = prev.points[prev.points.length - 1];
        inkCtx.beginPath(); inkCtx.moveTo(lp.x, lp.y); inkCtx.lineTo(p.x, p.y);
        inkCtx.strokeStyle = prev.c; inkCtx.lineWidth = prev.s;
        inkCtx.lineCap = "round"; inkCtx.lineJoin = "round";
        inkCtx.stroke();
        prev.points.push(p);
      }
    });
    const inkEnd = (e) => {
      inkDrawing = false;
      try { inkPad.releasePointerCapture(e.pointerId); } catch (err) {}
    };
    inkPad.addEventListener("pointerup", inkEnd);
    inkPad.addEventListener("pointercancel", inkEnd);
    const cEl = document.getElementById("inkColor");
    if (cEl) cEl.addEventListener("input", () => { inkColor = cEl.value; });
    const sEl = document.getElementById("inkSize");
    if (sEl) sEl.addEventListener("input", () => { inkSize = +sEl.value; });
    const clearEl = document.getElementById("inkClear");
    if (clearEl) clearEl.addEventListener("click", inkWhite);
    const undoEl = document.getElementById("inkUndo");
    if (undoEl) undoEl.addEventListener("click", () => {
      if (!inkStrokes.length) return;
      const left = inkStrokes.slice(0, -1);
      inkWhite();
      inkStrokes = left;
      inkStrokes.forEach(inkStroke);
    });
    const okEl = document.getElementById("inkOk");
    if (okEl) okEl.addEventListener("click", async () => {
      if (!inkStrokes.length) return showToast(IC.t("dyn.draw_sign_first"), "err");
      let pngBlob;
      try {
        pngBlob = await new Promise((res, rej) =>
          inkCropped().toBlob((b) => (b ? res(b) : rej(new Error("pad vuoto"))), "image/png"));
      } catch (e) { return showToast(IC.t("dyn.no_pad_export"), "err"); }
      const name = "firma_disegnata_" + Date.now() + ".png";
      edSigFile = new File([pngBlob], name, { type: "image/png" });
      const u = URL.createObjectURL(pngBlob);
      edSigImag.src = u;
      applySigBoxToDom();
      showToast(IC.t("dyn.signature_created"), "ok");
    });
  }
  const btnInkOpen = document.getElementById("btnInkOpen");
  if (btnInkOpen) btnInkOpen.addEventListener("click", () => {
    inkPadOpen = !inkPadOpen;
    syncEdBlock();
  });

  /* ---------- Firma da testo (4 stili font, backend) ---------- */
  const edTxtName = document.getElementById("edTxtName");
  const edTxtStyle = document.getElementById("edTxtStyle");
  const btnTxtSign = document.getElementById("btnTxtSign");
  (async () => {
    try {
      const r = await fetch("/api/signature-styles");
      const d = await r.json();
      if (!edTxtStyle) return;
      edTxtStyle.innerHTML = (d.styles || [])
        .map((s) => s.key === "sigla"
          ? `<option value="sigla" data-i18n="pdf.edit.style_initials">${esc(IC.t("pdf.edit.style_initials"))}</option>`
          : `<option value="${esc(s.key)}">${esc(s.label)}</option>`)
        .join("");
    } catch (_) {}
  })();
  if (btnTxtSign) {
    btnTxtSign.addEventListener("click", async () => {
      const name = ((edTxtName && edTxtName.value) || "").trim();
      if (!name) return showToast(IC.t("dyn.write_name_first"), "err");
      btnTxtSign.disabled = true;
      try {
        const fd = new FormData();
        fd.append("name", name);
        if (edTxtStyle) fd.append("style", edTxtStyle.value);
        fd.append("color", (document.getElementById("edTxtColor") || {}).value || "#000000");
        const r = await fetch("/api/signature-generate", { method: "POST", body: fd });
        if (!r.ok) {
          let msg = IC.t("dyn.sign_gen_failed");
          try { const d = await r.json(); if (d && d.detail) msg = d.detail; } catch (_) {}
          throw new Error(msg);
        }
        const blob = await r.blob();
        edSigFile = new File([blob], "firma_" + name.replace(/\s+/g, "_") + ".png", { type: "image/png" });
        if (edSigImag) {
          const u = URL.createObjectURL(blob);
          if (edSigImag.src && edSigImag.src.startsWith("blob:")) URL.revokeObjectURL(edSigImag.src);
          edSigImag.src = u;
        }
        applySigBoxToDom();
        showToast(IC.t("dyn.signature_created"), "ok");
      } catch (err) {
        showToast(err.message || String(err), "err");
      } finally {
        btnTxtSign.disabled = false;
      }
    });
  }

  /* ---------- Compila modulo: elenco campi dal PDF ---------- */
  /* Ogni campo col suo controllo: casella, elenco di scelte o testo. */
  function formControl(f) {
    if (f.type === "checkbox") {
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = !["", "Off"].includes(f.value || "");
      return box;
    }
    if (f.options) {
      const sel = document.createElement("select");
      const known = f.options.some(([value]) => value === f.value);
      if (!known) sel.appendChild(new Option(f.type === "radiobutton" ? "—" : (f.value || "—"), f.value || ""));
      f.options.forEach(([value, label]) => sel.appendChild(new Option(label, value)));
      sel.value = f.value || "";
      return sel;
    }
    const text = document.createElement(f.multiline ? "textarea" : "input");
    if (!f.multiline) text.type = "text";
    text.className = "numin";
    text.value = f.value || "";
    return text;
  }
  const btnFormLoad = document.getElementById("btnFormLoad");
  if (btnFormLoad) btnFormLoad.addEventListener("click", async () => {
    if (!edPdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const box = document.getElementById("edFormFields");
    btnFormLoad.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", edPdfFile);
      const r = await fetch("/api/pdf-form-fields", { method: "POST", body: fd });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error((data && data.detail) || IC.t("dyn.generic_error"));
      const fields = data.fields || [];
      box.innerHTML = "";
      if (!fields.length) {
        showToast(IC.t("pdf.edit.form_none"), "warn");
      } else {
        fields.forEach((f, index) => {
          const lab = document.createElement("label");
          lab.textContent = (f.label || f.name) + (f.page ? " · p." + f.page : "");
          const inp = formControl(f);
          inp.id = "edField-" + index;
          lab.htmlFor = inp.id;
          inp.setAttribute("data-field", f.name);
          inp.disabled = !!f.readonly;
          box.appendChild(lab);
          box.appendChild(inp);
        });
        scheduleEdPreview(0);
      }
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnFormLoad.disabled = false;
    }
  });

  /* «1-3, 7, 12-»: l'intervallo lo espande il server, che conosce le pagine. */
  function pagesToPayload(raw) {
    const v = (raw || "").trim();
    if (/^(tutte|all|\*)?$/i.test(v)) return v.toLowerCase();
    if (!/\d/.test(v) || /[^\d\s,;–—-]/.test(v)) throw new Error(IC.t("dyn.pages_invalid"));
    return v;
  }
  function orderToPayload(raw) {
    const v = pagesToPayload(raw);
    if (!v) throw new Error(IC.t("dyn.order_required"));
    return v;
  }

  function buildEdForm() {
    const fd = new FormData();
    /* Nome originale: senza, ogni modifica aggiungerebbe un suffisso al precedente. */
    fd.append("file", edPdfFile, edOriginalName || edPdfFile.name);
    fd.append("action", edAction.value);
    buildEdParams(fd);
    return fd;
  }

  /* Firma azione+parametri: identifica l'esatta operazione in attesa di "Applica".
     Il documento di lavoro (campo `file`) è escluso: dopo un'applicazione viene
     sostituito dal risultato, ma l'operazione in attesa resta la stessa.
     Serve a non ri-applicare (anteprima e doppio click) ciò che è già nel documento. */
  function edFormSignature(fd) {
    return Array.from(fd.entries()).filter(([k]) => k !== "file").map(([k, v]) =>
      k + ":" + (typeof v === "string" ? v : "file:" + (v.name || "") + ":" + (v.size || 0))
    ).join("|");
  }

  /* Frecce di rotazione: accumulano l'angolo pendente (0/90/180/270), mostrato
     da canvas e anteprima live; «Applica» lo salva nel documento e lo azzera. */
  function edPendingRotation() {
    return edAction.value === "rotate" ? edRotPending : 0;
  }
  function edUpdateRotUI() {
    const el = document.getElementById("edRotPending");
    if (el) el.textContent = edRotPending + "\u00b0";
  }
  function edStepRotation(delta) {
    edRotPending = ((edRotPending + delta) % 360 + 360) % 360;
    edAppliedSig = null;
    edUpdateRotUI();
    renderEdPage();
    scheduleEdPreview(0, true);
  }
  {
    const left = document.getElementById("edRotLeft");
    const right = document.getElementById("edRotRight");
    if (left) left.addEventListener("click", () => edStepRotation(-90));
    if (right) right.addEventListener("click", () => edStepRotation(90));
  }

  /* Parametri Form dell'azione corrente: condivisi da "Applica" e anteprima live.
     Solleva Error (messaggio tradotto) se i campi obbligatori mancano. */
  function buildEdParams(fd) {
    const act = edAction.value;
    if (act === "rotate") {
      if (edRotPending === 0) throw new Error(IC.t("dyn.rot_choose"));
      fd.append("pages", pagesToPayload($("#edRotPages").value));
      fd.append("angle", String(edRotPending));
    } else if (act === "delete") {
      const payload = pagesToPayload($("#edDelPages").value);
      if (!payload) throw new Error(IC.t("dyn.pages_required"));
      fd.append("pages", payload);
    } else if (act === "reorder") {
      fd.append("order", orderToPayload($("#edReOrder").value));
    } else if (act === "watermark") {
      fd.append("wm_text", $("#edWmText").value);
      fd.append("wm_corner", $("#edWmCorner").value);
      fd.append("wm_size", $("#edWmSize").value);
      fd.append("wm_opacity", (+$("#edWmOpacity").value) / 100);
      fd.append("wm_rotate", $("#edWmRotate").value);
    } else if (act === "signature") {
      if (!edSigFile) throw new Error(IC.t("dyn.no_signature"));
      fd.append("signature", edSigFile);
      fd.append("sig_page", $("#edSigPage").value);
      // nuovo posizionamento libero (percentuali) + rotazione + opacità
      fd.append("sig_pos_x", String(edSigBox.x));
      fd.append("sig_pos_y", String(edSigBox.y));
      fd.append("sig_w_pct", String(edSigBox.w));
      fd.append("sig_rot", String(edSigBox.rot || 0));
      fd.append("sig_opacity", String(edSigBox.op || 100));
    } else if (act === "annotate") {
      const needle = $("#edAnnoNeedle").value.trim();
      if (!needle) throw new Error(IC.t("dyn.needle_required"));
      fd.append("needle", needle);
      fd.append("anno_kind", $("#edAnnoKind").value);
      fd.append("page_num", $("#edAnnoPage").value);
      fd.append("color", $("#edAnnoColor").value);
      fd.append("annot_opacity", String((+$("#edAnnoOpacity").value) / 100));
    } else if (act === "note") {
      const txt = $("#edNoteText").value.trim();
      if (!txt) throw new Error(IC.t("dyn.note_text_required"));
      fd.append("page_num", $("#edNotePage").value);
      fd.append("text_body", txt);
      fd.append("note_icon", $("#edNoteIcon").value);
      fd.append("x_pct", $("#edNoteX").value);
      fd.append("y_pct", $("#edNoteY").value);
      fd.append("color", $("#edNoteColor").value);
    } else if (act === "ink") {
      const strokes = marksPayload(edInkMarks);
      if (!strokes) throw new Error(IC.t("dyn.ink_empty"));
      fd.append("ink_strokes", strokes);
      fd.append("color", edInkColor);
      fd.append("text_size", String(edInkW));
    } else if (act === "stamp") {
      const txt = $("#edStampText").value.trim();
      if (!txt) throw new Error(IC.t("dyn.note_text_required"));
      fd.append("page_num", $("#edStampPage").value);
      fd.append("text_body", txt);
      fd.append("x_pct", $("#edStampX").value);
      fd.append("y_pct", $("#edStampY").value);
      fd.append("w_pct", $("#edStampW").value);
      fd.append("h_pct", $("#edStampH").value);
      fd.append("anno_rotate", $("#edStampRotate").value);
      fd.append("text_size", $("#edStampSize").value);
      fd.append("color", $("#edStampColor").value);
    } else if (act === "text") {
      const txt = $("#edTextBody").value.trim();
      if (!txt) throw new Error(IC.t("dyn.note_text_required"));
      fd.append("page_num", $("#edTextPage").value);
      fd.append("text_body", txt);
      fd.append("x_pct", $("#edTextX").value);
      fd.append("y_pct", $("#edTextY").value);
      fd.append("text_size", $("#edTextSize").value);
      fd.append("font_family", $("#edTextFont").value);
      fd.append("color", $("#edTextColor").value);
    } else if (act === "redact") {
      if ($("#edRedactMode").value === "rect") {
        const rects = marksPayload(edRectMarks);
        if (!rects) throw new Error(IC.t("dyn.redact_rects_empty"));
        fd.append("redact_rects", rects);
      } else {
        const needle = $("#edRedactNeedle").value.trim();
        if (!needle) throw new Error(IC.t("dyn.needle_required"));
        fd.append("needle", needle);
      }
      fd.append("redact_fill", $("#edRedactFill").value);
    } else if (act === "replace") {
      const needle = $("#edReplNeedle").value.trim();
      if (!needle) throw new Error(IC.t("dyn.needle_required"));
      fd.append("needle", needle);
      fd.append("replacement", $("#edReplWith").value);
      fd.append("pages", pagesToPayload($("#edReplPages").value));
    } else if (act === "number") {
      fd.append("num_start", $("#edNumStart").value);
      fd.append("num_prefix", $("#edNumPrefix").value);
      fd.append("num_suffix", $("#edNumSuffix").value);
      fd.append("num_digits", $("#edNumDigits").value);
      fd.append("num_position", $("#edNumPos").value);
      fd.append("text_size", $("#edNumSize").value);
      fd.append("hf_margin", $("#edNumMargin").value);
      fd.append("color", $("#edNumColor").value);
      fd.append("pages", pagesToPayload($("#edNumPages").value));
    } else if (act === "headerfooter") {
      const head = $("#edHfHeader").value.trim();
      const foot = $("#edHfFooter").value.trim();
      if (!head && !foot) throw new Error(IC.t("dyn.hf_empty"));
      fd.append("hf_header", head);
      fd.append("hf_footer", foot);
      fd.append("hf_position", $("#edHfPos").value);
      fd.append("hf_size", $("#edHfSize").value);
      fd.append("hf_margin", $("#edHfMargin").value);
      fd.append("color", $("#edHfColor").value);
      fd.append("pages", pagesToPayload($("#edHfPages").value));
    } else if (act === "insertpage") {
      fd.append("insert_at", String((+$("#edInsertAt").value || 0) + 1)); /* il server inserisce PRIMA di insert_at */
      fd.append("insert_count", $("#edInsertCount").value);
    } else if (act === "extract") {
      fd.append("pages", pagesToPayload($("#edExtractPages").value));
    } else if (act === "form") {
      const vals = {};
      document.querySelectorAll("#edFormFields [data-field]").forEach((el) => {
        if (!el.disabled) vals[el.getAttribute("data-field")] = el.type === "checkbox" ? el.checked : el.value;
      });
      if (!Object.keys(vals).length) throw new Error(IC.t("dyn.form_no_fields"));
      fd.append("form_values", JSON.stringify(vals));
    } else if (act === "protect") {
      const pw = $("#edPwA").value;
      if (!pw) throw new Error(IC.t("dyn.pw_required"));
      if (pw !== $("#edPwB").value) throw new Error(IC.t("dyn.pw_mismatch"));
      fd.append("pdf_pw", pw);
      fd.append("pdf_pw_owner", $("#edPwOwner").value);
      fd.append("allow_print", $("#edAllowPrint").checked ? "true" : "false");
      fd.append("allow_copy", $("#edAllowCopy").checked ? "true" : "false");
      fd.append("allow_modify", $("#edAllowModify").checked ? "true" : "false");
    } else if (act === "unprotect") {
      fd.append("pdf_pw", $("#edPwUnlock").value);
    } else if (act === "cleanup") {
      const metadata = $("#edCleanupMetadata").checked;
      const attachments = $("#edCleanupAttachments").checked;
      const annotations = $("#edCleanupAnnotations").checked;
      if (!metadata && !attachments && !annotations) throw new Error(IC.t("api.pdf_cleanup_no_category"));
      fd.append("cleanup_metadata", metadata);
      fd.append("cleanup_attachments", attachments);
      fd.append("cleanup_annotations", annotations);
    } else if (act === "searchable") {
      fd.append("ocr_lang", $("#edOcrLang").value);
      const raw = $("#edOcrPages").value.trim();
      if (raw) fd.append("pages", pagesToPayload(raw));
    }
  }

  /* ---------- FEAT-E2: anteprima live (dry-run server, debounce ~400ms) ---------- */
  /* Azioni con overlay geometrico client: l'anteprima è già istantanea, niente dry-run. */
  const ED_OVERLAY_ACTIONS = ["stamp", "note", "text", "ink", "signature"];
  function edSkipsServerPreview() {
    const act = edAction.value;
    if (act === "cleanup" || ED_OVERLAY_ACTIONS.includes(act)) return true;
    const mode = document.getElementById("edRedactMode");
    return act === "redact" && mode && mode.value === "rect";
  }
  function edPreviewDpi() {
    return Math.max(30, Math.min(300, Math.round((edLastScale || 1) * 72)));
  }
  function edRenderPreviewBadgeText() {
    if (!edPrevBadge || edPrevBadge.hidden) return;
    const el = edPrevBadge.querySelector(".ed-prev-txt");
    if (el) el.textContent = IC.t(edPrevBadge.dataset.state === "fail" ? "pdf.edit.prev_fail" : "pdf.edit.prev_live");
  }
  function edSetPreviewState(state) {
    if (!edPrevBadge) return;
    edPrevBadge.hidden = false;
    edPrevBadge.dataset.state = state;
    edRenderPreviewBadgeText();
  }
  function edHidePreview() {
    if (edPrevImg) edPrevImg.hidden = true;
    if (edPrevBadge) { edPrevBadge.hidden = true; edPrevBadge.title = ""; }
  }
  function clearEdPreview() {
    if (edPrevTimer !== null) { clearTimeout(edPrevTimer); edPrevTimer = null; }
    if (edPrevCtl) { try { edPrevCtl.abort(); } catch (e) {} edPrevCtl = null; }
    edPrevSeq++;
    if (edPrevUrl) { URL.revokeObjectURL(edPrevUrl); edPrevUrl = null; if (edPrevImg) edPrevImg.removeAttribute("src"); }
    edHidePreview();
  }
  function scheduleEdPreview(delay = 400, hideNow = false) {
    if (edPrevTimer !== null) { clearTimeout(edPrevTimer); edPrevTimer = null; }
    if (edPrevCtl) { try { edPrevCtl.abort(); } catch (e) {} edPrevCtl = null; }
    edPrevSeq++;
    if (hideNow) edHidePreview();
    if (!edPdfFile || !edPdfDoc || edApplyBusy || edSkipsServerPreview()) { edHidePreview(); return; }
    edPrevTimer = setTimeout(() => { edPrevTimer = null; refreshEdPreview(); }, delay);
  }
  async function refreshEdPreview() {
    if (!edPdfFile || !edPdfDoc || edApplyBusy || edSkipsServerPreview()) return;
    let fd;
    try {
      fd = buildEdForm();
    } catch (e) {
      edHidePreview();
      return;
    }
    if (edAppliedSig !== null && edFormSignature(fd) === edAppliedSig) {
      /* Già applicata sul documento di lavoro: l'anteprima mostrerebbe un doppio effetto. */
      edHidePreview();
      return;
    }
    fd.append("page", String(edCurPage));
    fd.append("dpi", String(edPreviewDpi()));
    const seq = ++edPrevSeq;
    const ctl = new AbortController();
    edPrevCtl = ctl;
    edSetPreviewState("busy");
    try {
      const r = await fetch("/api/pdf-edit-preview", { method: "POST", body: fd, signal: ctl.signal });
      if (seq !== edPrevSeq) return;
      if (!r.ok) {
        let detail = "";
        try { const j = await r.json(); detail = (j && j.detail) || ""; } catch (e) {}
        if (seq !== edPrevSeq) return;
        if (edPrevImg) edPrevImg.hidden = true;
        edSetPreviewState("fail");
        if (edPrevBadge) edPrevBadge.title = typeof detail === "string" ? detail : "";
        return;
      }
      const blob = await r.blob();
      if (seq !== edPrevSeq) return;
      if (edPrevUrl) URL.revokeObjectURL(edPrevUrl);
      edPrevUrl = URL.createObjectURL(blob);
      if (edPrevImg) { edPrevImg.src = edPrevUrl; edPrevImg.hidden = false; }
      edSetPreviewState("ok");
      if (edPrevBadge) edPrevBadge.title = "";
    } catch (e) {
      if (e && e.name === "AbortError") return;
      if (seq !== edPrevSeq) return;
      if (edPrevImg) edPrevImg.hidden = true;
      edSetPreviewState("fail");
    } finally {
      if (edPrevCtl === ctl) edPrevCtl = null;
    }
  }
  /* Cambio parametri nel pannello sinistro: ridisegno con debounce. */
  if (edLeftPanel) {
    edLeftPanel.addEventListener("input", () => scheduleEdPreview());
    edLeftPanel.addEventListener("change", () => scheduleEdPreview());
  }
  /* PDF protetto: la password di «Rimuovi password» sblocca l'anteprima pdf.js. */
  const edPwUnlockEl = document.getElementById("edPwUnlock");
  if (edPwUnlockEl) edPwUnlockEl.addEventListener("input", () => {
    if (edAction.value !== "unprotect" || !edPdfFile || edPdfDoc) return;
    const v = edPwUnlockEl.value;
    if (!v) return;
    edPdfPw = v;
    loadEdPreview(edPdfFile);
  });

  /* ---------- Annulla / ripeti: ogni passo conserva il documento precedente ---------- */
  const btnEdUndo = document.getElementById("btnEdUndo");
  const btnEdRedo = document.getElementById("btnEdRedo");
  const ED_HISTORY_BYTES = 400 * 1024 * 1024;
  function syncEdHistory() {
    if (btnEdUndo) btnEdUndo.disabled = !edUndo.length || edApplyBusy;
    if (btnEdRedo) btnEdRedo.disabled = !edRedo.length || edApplyBusy;
  }
  const edSnapshot = () => ({
    file: edPdfFile, href: edDownload.getAttribute("href"), name: edDownload.download,
    ready: !edDownload.hidden, page: edCurPage,
  });
  function edPushUndo(snapshot) {
    edUndo.push(snapshot);
    edRedo = [];
    /* I File restano su disco o in memoria del browser: tetto complessivo. */
    let total = edUndo.reduce((sum, step) => sum + step.file.size, 0);
    while (edUndo.length > 1 && total > ED_HISTORY_BYTES) total -= edUndo.shift().file.size;
  }
  async function edTravel(from, to) {
    if (!from.length || edApplyBusy) return;
    to.push(edSnapshot());
    const step = from.pop();
    edPdfFile = step.file;
    edDownload.href = step.href || "#";
    edDownload.download = step.name;
    edDownload.hidden = !step.ready;
    edAppliedSig = null;
    edStatus.textContent = "";
    resetEdCleanupStatus();
    syncEdHistory();
    edCurPage = step.page;
    await loadEdPreview(edPdfFile, true);
  }
  if (btnEdUndo) btnEdUndo.addEventListener("click", () => edTravel(edUndo, edRedo));
  if (btnEdRedo) btnEdRedo.addEventListener("click", () => edTravel(edRedo, edUndo));
  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || !edPreview || !edPreview.offsetParent) return;
    if (/^(input|textarea|select)$/i.test(e.target.tagName || "")) return; /* lì annulla il testo */
    const key = e.key.toLowerCase();
    if (key === "z" && !e.shiftKey) { e.preventDefault(); edTravel(edUndo, edRedo); }
    else if (key === "y" || (key === "z" && e.shiftKey)) { e.preventDefault(); edTravel(edRedo, edUndo); }
  });

  /* Esito della censura: cosa è stato tolto e cosa resta da controllare. */
  function redactionSummary(r) {
    const pages = (list) => list.slice(0, 12).join(", ") + (list.length > 12 ? "…" : "");
    const lines = [IC.t("ed.redact_done", { zones: r.zones, pages: pages(r.pages) || "—" })];
    if (r.hidden) lines.push(IC.t("ed.redact_hidden", { n: r.hidden }));
    if (r.still_on.length) lines.push(IC.t("ed.redact_still", { pages: pages(r.still_on) }));
    if (r.unreadable.length) lines.push(IC.t("ed.redact_unread", { pages: pages(r.unreadable) }));
    if (r.attachments) lines.push(IC.t("ed.redact_attach", { n: r.attachments }));
    return lines.join("\n");
  }

  btnEdApply.addEventListener("click", async () => {
    if (!edPdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const sourceFile = edPdfFile;
    let fd;
    try { fd = buildEdForm(); } catch (e) { return showToast(e.message || String(e), "err"); }
    if (edAppliedSig !== null && edFormSignature(fd) === edAppliedSig) {
      /* Evita il doppio effetto involontario (es. secondo click su Ruota). */
      return showToast(IC.t("dyn.edit_already_applied"), "info");
    }
    const before = edSnapshot();
    edStatus.textContent = "";
    edApplyBusy = true;
    syncEdHistory();
    btnEdApply.disabled = true;
    btnEdApply.textContent = IC.t("btn.applying");
    try {
      const r = await fetch("/api/pdf-edit", { method: "POST", body: fd });
      const data = await r.json().catch(() => ({}));
      if (edPdfFile !== sourceFile) return;
      if (!r.ok) throw new Error((data && data.detail) || IC.t("dyn.generic_error"));
      const res = data.results && data.results[0];
      edPushUndo(before);
      if (edAction.value === "ink") edInkMarks = {};
      if (edAction.value === "redact") edRectMarks = {};
      if (["delete", "reorder", "insertpage", "extract"].includes(edAction.value)) clearEdMarks();
      const warn = data.redaction && (data.redaction.still_on.length || data.redaction.unreadable.length || data.redaction.attachments);
      edDownload.href = res.download;
      edDownload.download = res.name;
      edDownload.hidden = false;
      // Anteprima live: il risultato diventa il documento di lavoro, così le
      // modifiche successive si applicano in catena e l'utente vede l'effetto.
      edAppliedSig = edFormSignature(fd);
      if (edAction.value === "rotate") {
        /* La rotazione è consumata: le frecce ripartono da 0 e ogni applicazione
           è un gesto esplicito (niente guardia «già applicata»). */
        edRotPending = 0;
        edAppliedSig = null;
        edUpdateRotUI();
      }
      try {
        const blob = await (await fetch(res.download)).blob();
        if (edPdfFile !== sourceFile) return;
        edPdfFile = new File([blob], res.name, { type: "application/pdf" });
        resetEdCleanupStatus();
        await loadEdPreview(edPdfFile, true);
      } catch (e) {
        // anteprima non aggiornata: restano disponibili download e stato
      }
      if (data.redaction) edStatus.textContent = redactionSummary(data.redaction);
      showToast(IC.t(warn ? "ed.redact_check" : "dyn.pdf_modified"), warn ? "warn" : "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      edApplyBusy = false;
      syncEdHistory();
      btnEdApply.disabled = false;
      btnEdApply.textContent = IC.t("btn.apply");
      scheduleEdPreview(0);
    }
  });

  /* ---------- Pulizia scansioni (FEAT-D) ---------- */
  const scanIn = $("input#scanIn");
  const scanListEl = $("#scanList");
  const scanPage = $("#scanPage");
  const scanCanvas = $("#scanCanvas");
  const scanImg = $("#scanImg");
  const scanPoly = $("#scanPoly");
  const scanPolyShape = $("#scanPolyShape");
  const scanPageEmpty = $("#scanPageEmpty");
  const scanEmptyMsg = scanPageEmpty ? scanPageEmpty.querySelector("p") : null;
  const scanPts = [1, 2, 3, 4].map((i) => document.getElementById("scanPt" + i));
  const btnScan = $("#btnScan");
  const btnScanClearPts = $("#btnScanClearPts");
  const scanStatus = $("#scanStatus");
  const scanOut = $("#scanOut");
  const scanOutImg = $("#scanOutImg");
  const scanOutCanvas = $("#scanOutCanvas");
  const scanFmt = $("#scanFmt");
  const scanQRow = $("#scanQRow");
  const scanQ = $("#scanQ");
  const scanQVal = $("#scanQVal");
  const scanDpi = $("#scanDpi");
  const scanDeskew = $("#scanDeskew");
  const scanShadow = $("#scanShadow");
  const scanBinarize = $("#scanBinarize");
  const scanPointsInfo = $("#scanPointsInfo");
  const SCAN_EXT_RE = /\.(heic|heif|jpe?g|png|webp|bmp|tiff?|gif|pdf)$/i;
  let scanFiles = [];
  let scanCorners = [];   // [x,y] in % (TL,TR,BR,BL)
  let scanUrl = null;     // object URL dell'anteprima immagine
  let scanPreviewToken = 0;
  let scanEmptyKey = "scan.preview_empty";

  function scanPreviewReady() {
    return !!(scanPage && scanPage.classList.contains("scan-has-preview"));
  }

  function renderScanList() {
    if (!scanListEl) return;
    if (!scanFiles.length) {
      scanListEl.hidden = true;
      scanListEl.innerHTML = "";
      return;
    }
    scanListEl.hidden = false;
    scanListEl.innerHTML = scanFiles
      .map(
        (f, i) => `<li class="file" data-i="${i}"><span class="ficon">${i + 1}</span>
          <span class="fname">${esc(f.name)}</span><span class="fsize">${fmtBytes(f.size)}</span>
          <button class="rm" data-rm aria-label="${IC.t("list.remove")}">✕</button></li>`
      )
      .join("");
    scanListEl.onclick = (e) => {
      const btn = e.target.closest(".rm");
      if (!btn) return;
      const li = btn.closest("[data-i]");
      scanFiles.splice(+li.dataset.i, 1);
      renderScanList();
      refreshScanPreview();
    };
  }

  function scanSetEmpty(msgKey) {
    if (!scanPage || !scanPageEmpty) return;
    scanEmptyKey = msgKey;
    scanPage.classList.remove("scan-has-preview");
    if (scanEmptyMsg) scanEmptyMsg.textContent = IC.t(msgKey);
    scanPageEmpty.hidden = false;
  }

  async function renderPdfFirstPage(data, canvas) {
    if (!window.pdfjsLib) throw new Error(IC.t("dyn.pdfjs_missing"));
    const doc = await window.pdfjsLib.getDocument({ data, isEvalSupported: false }).promise;
    try {
      const page = await doc.getPage(1);
      const base = page.getViewport({ scale: 1 });
      const host = canvas.parentElement;
      const avail = Math.max(240, (host ? host.clientWidth : 0) || 640);
      const vp = page.getViewport({ scale: avail / base.width });
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.floor(vp.width * dpr);
      canvas.height = Math.floor(vp.height * dpr);
      canvas.style.width = "100%";
      canvas.style.height = "auto";
      await page.render({
        canvasContext: canvas.getContext("2d"),
        viewport: vp,
        transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null,
      }).promise;
    } finally {
      try { doc.destroy(); } catch (_) {}
    }
  }

  function scanDrawCorners() {
    if (!scanPage) return;
    const n = scanCorners.length;
    scanPts.forEach((el, i) => {
      if (!el) return;
      el.hidden = i >= n;
      if (i < n) {
        el.style.left = scanCorners[i][0] + "%";
        el.style.top = scanCorners[i][1] + "%";
      }
    });
    if (scanPoly && scanPolyShape) {
      scanPoly.hidden = n < 2;
      scanPolyShape.setAttribute("points", scanCorners.map((p) => p[0] + "," + p[1]).join(" "));
    }
    if (btnScanClearPts) btnScanClearPts.hidden = n === 0;
    if (scanPointsInfo) {
      scanPointsInfo.hidden = n === 0;
      scanPointsInfo.textContent = n + " / 4";
    }
  }

  function scanClearCorners() {
    scanCorners = [];
    scanDrawCorners();
  }

  function scanShowResult(entry) {
    if (!scanOut) return;
    scanOut.hidden = false;
    scanOutImg.hidden = true;
    scanOutImg.removeAttribute("src");
    scanOutCanvas.hidden = true;
    if (/\.pdf$/i.test(entry.name)) {
      fetch(entry.download)
        .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error("HTTP " + r.status))))
        .then((buf) => renderPdfFirstPage(buf, scanOutCanvas))
        .then(() => { scanOutCanvas.hidden = false; })
        .catch(() => { scanOut.hidden = true; });
    } else {
      scanOutImg.src = entry.download;
      scanOutImg.hidden = false;
    }
  }

  async function refreshScanPreview() {
    if (!scanPage || !scanCanvas || !scanImg) return;
    scanPreviewToken += 1;
    const token = scanPreviewToken;
    if (scanUrl) {
      URL.revokeObjectURL(scanUrl);
      scanUrl = null;
    }
    scanCanvas.hidden = true;
    scanImg.hidden = true;
    scanOut.hidden = true;
    scanOutImg.hidden = true;
    scanOutImg.removeAttribute("src");
    scanOutCanvas.hidden = true;
    if (!scanFiles.length) {
      scanSetEmpty("scan.preview_empty");
      return;
    }
    scanSetEmpty("dyn.preview_loading");
    const f = scanFiles[0];
    try {
      if (/\.pdf$/i.test(f.name)) {
        const buf = await f.arrayBuffer();
        if (token !== scanPreviewToken) return;
        await renderPdfFirstPage(buf, scanCanvas);
        if (token !== scanPreviewToken) return;
        scanCanvas.hidden = false;
      } else {
        const url = URL.createObjectURL(f);
        scanUrl = url;
        await new Promise((resolve, reject) => {
          scanImg.onload = resolve;
          scanImg.onerror = () => reject(new Error("decode"));
          scanImg.src = url;
        });
        if (token !== scanPreviewToken) return;
        scanImg.hidden = false;
      }
      scanPage.classList.add("scan-has-preview");
      scanPageEmpty.hidden = true;
    } catch (_) {
      if (token !== scanPreviewToken) return;
      scanImg.hidden = true;
      scanCanvas.hidden = true;
      scanSetEmpty("scan.preview_none");
    }
  }

  if (scanPage) {
    scanPage.addEventListener("click", (e) => {
      if (!scanPreviewReady()) return;
      const r = scanPage.getBoundingClientRect();
      if (!r.width || !r.height) return;
      const x = Math.max(0, Math.min(100, ((e.clientX - r.left) / r.width) * 100));
      const y = Math.max(0, Math.min(100, ((e.clientY - r.top) / r.height) * 100));
      if (scanCorners.length >= 4) scanCorners = [];   // quinto clic: ricomincia
      scanCorners.push([Math.round(x * 10) / 10, Math.round(y * 10) / 10]);
      scanDrawCorners();
    });
  }
  if (btnScanClearPts) btnScanClearPts.addEventListener("click", scanClearCorners);

  if (scanIn) {
    scanIn.addEventListener("change", function () {
      const added = [...this.files];
      this.value = "";
      let changed = false;
      for (const f of added) {
        if (!SCAN_EXT_RE.test(f.name)) {
          showToast(IC.t("dyn.fmt_unsupported", { name: f.name }), "err");
          continue;
        }
        if (scanFiles.some((x) => x.name === f.name && x.size === f.size)) continue;
        scanFiles.push(f);
        changed = true;
      }
      if (!changed) return;
      renderScanList();
      scanClearCorners();
      refreshScanPreview();
    });
  }

  function syncScanQuality() {
    if (!scanFmt || !scanQRow) return;
    scanQRow.hidden = scanFmt.value !== "jpg";
    if (scanQVal && scanQ) scanQVal.textContent = scanQ.value;
  }
  if (scanFmt) scanFmt.addEventListener("change", syncScanQuality);
  if (scanQ) scanQ.addEventListener("input", () => { if (scanQVal) scanQVal.textContent = scanQ.value; });
  syncScanQuality();

  if (btnScan) {
    btnScan.addEventListener("click", async () => {
      if (!scanFiles.length) return showToast(IC.t("dyn.scan_pick_first"), "err");
      const fd = new FormData();
      scanFiles.forEach((f) => fd.append("files", f));
      fd.append("deskew", scanDeskew.checked ? "true" : "false");
      fd.append("antishadow", scanShadow.checked ? "true" : "false");
      fd.append("binarize", scanBinarize.checked ? "true" : "false");
      fd.append("fmt", scanFmt.value);
      if (scanFmt.value === "jpg" && scanQ.value) fd.append("quality", scanQ.value);
      if (scanDpi.value) fd.append("dpi", scanDpi.value);
      if (scanCorners.length === 4) fd.append("corners", JSON.stringify(scanCorners));

      btnScan.disabled = true;
      btnScan.textContent = IC.t("btn.scanning");
      try {
        const state = await runJob("/api/jobs/scan-clean", fd);
        if (state && state.status === "done") {
          setResults("scan", state.result.results);
          const ok = state.result.results.filter((r) => !r.error);
          if (ok.length) scanShowResult(ok[0]);
          showToast(IC.t("dyn.scan_done", { n: ok.length }), "ok");
        } else if (state && state.status === "error" && state.result && state.result.results) {
          setResults("scan", state.result.results);
        }
      } catch (err) {
        showToast(err.message || String(err), "err");
      } finally {
        btnScan.disabled = false;
        btnScan.textContent = IC.t("btn.scan");
      }
    });
  }

  /* ---------- Ko-fi (supporto, URL da config globale) ---------- */
  let kofiUrl = null;
  const btnKofi = $("#btnKofi");
  if (btnKofi) {
    btnKofi.addEventListener("click", async () => {
      // 1) backend: webbrowser aperto dal sistema (funziona anche su pywebview)
      try {
        const r = await fetch("/api/support", { method: "POST" });
        if (r.ok) return;
      } catch (_) {}
      // 2) fallback: browser predefinito via JS
      if (kofiUrl) {
        window.open(kofiUrl, "_blank", "noopener,noreferrer");
        return;
      }
      showToast(IC.t("dyn.kofi_unconfigured"), "warn");
    });
  }

  /* ---------- benvenuto (primo avvio) + aggiornamenti ---------- */
  // Update-check opt-in: default OFF, nessuna connessione se non richiesto.
  const UPDATE_KEY = "versocon.updatecheck";
  const ONBOARD_KEY = "versocon.onboarded";
  const welcomeDlg = $("#welcomeDlg");
  const welcomeUpdate = $("#welcomeUpdate");
  const welcomeOk = $("#welcomeOk");
  const welcomeState = $("#welcomeUpdateState");
  const welcomeCheck = $("#welcomeCheckBtn");
  const welcomeOpenBtn = $("#welcomeOpenBtn");
  const updateNoteOpen = $("#updateNoteOpen");
  const updateNote = $("#updateNote");
  const updateNoteText = $("#updateNoteText");
  let welcomeFirstRun = true;
  let updateNotice = null;
  let welcomeFeedback = null;
  let pendingUpdateCheck = null;
  let updateActionPending = false;
  let welcomeBooted = false;
  let updateChoice = null;
  let saveDesktopPreferences = false;
  let preferenceWrites = Promise.resolve();
  const desktopPreferences = fetch("/api/preferences")
    .then((response) => response.ok ? response.json() : null)
    .catch(() => null);

  function persistPreferences(changes) {
    if (!saveDesktopPreferences) return;
    preferenceWrites = preferenceWrites.then(async () => {
      const response = await fetch("/api/preferences", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-VersoCon-Preferences": "desktop" },
        body: JSON.stringify(changes),
        keepalive: true,
      });
      if (!response.ok) throw new Error("Could not save preferences");
    }).catch(() => showToast(IC.t("preferences.save_failed"), "warn"));
  }

  function updateCheckEnabled() {
    if (updateChoice !== null) return updateChoice;
    try { return localStorage.getItem(UPDATE_KEY) === "1"; } catch (e) { return false; }
  }
  function setUpdateCheckEnabled(on) {
    updateChoice = on;
    try { localStorage.setItem(UPDATE_KEY, on ? "1" : "0"); } catch (e) {}
  }
  function setUpdateFeedback(key, params) {
    welcomeFeedback = key ? { key, params } : null;
    if (welcomeState) welcomeState.textContent = key ? IC.t(key, params) : "";
  }
  function setUpdateButton(button, action) {
    button.hidden = !action;
    button.dataset.action = action || "";
    if (!action) return;
    const key = { install: "store.update_install", store: "store.update_open", github: "update.open" }[action];
    button.dataset.i18n = key;
    button.textContent = IC.t(key);
  }
  function updateMessage(data) {
    return data.edition === "store"
      ? { key: "store.update_available", action: "install" }
      : { key: "update.available", params: { version: "v" + data.latest }, action: "github" };
  }
  function showUpdateNote(data) {
    updateNotice = updateMessage(data);
    if (!updateNote) return;
    updateNoteText.textContent = IC.t(updateNotice.key, updateNotice.params);
    setUpdateButton(updateNoteOpen, updateNotice.action);
    updateNote.hidden = false;
  }
  function hideUpdateNote() {
    if (updateNote) updateNote.hidden = true;
  }

  function runUpdateCheck() {
    if (!pendingUpdateCheck) {
      pendingUpdateCheck = fetch("/api/update-check", { method: "POST" }).then((response) => {
        if (!response.ok) throw new Error("Update check failed");
        return response.json();
      }).finally(() => { pendingUpdateCheck = null; });
    }
    return pendingUpdateCheck;
  }

  async function performUpdateAction(event) {
    if (updateActionPending) return;
    const button = event.currentTarget;
    const install = button.dataset.action === "install";
    const restoreFocus = document.activeElement === button;
    updateActionPending = true;
    welcomeOpenBtn.disabled = updateNoteOpen.disabled = true;
    welcomeCheck.disabled = true;
    if (install) updateActionFeedback("store.update_working", "install");
    try {
      if (!install) {
        const response = await fetch("/api/update-open", { method: "POST" });
        if (!response.ok) throw new Error("Cannot open update page");
        return;
      }
      const response = await fetch("/api/update-install", {
        method: "POST", headers: { "X-VersoCon-Update": "install" },
      });
      if (!response.ok) throw new Error("Cannot start Store update");
      const data = await response.json();
      const feedback = {
        completed: ["store.update_done", null],
        up_to_date: ["store.update_current", null],
        busy: ["store.update_busy", "install"],
        cancelled: ["store.update_cancelled", "install"],
      }[data.status];
      if (!feedback) throw new Error("Store update unavailable");
      updateActionFeedback(...feedback);
    } catch (_) {
      if (install) updateActionFeedback("store.update_unavailable", "store");
      else showToast(IC.t("welcome.check_fail"), "err");
    } finally {
      updateActionPending = false;
      welcomeOpenBtn.disabled = updateNoteOpen.disabled = false;
      welcomeCheck.disabled = false;
      if (restoreFocus && document.activeElement === document.body) {
        (button.hidden ? (welcomeDlg.open ? welcomeCheck : btnAboutHead) : button).focus();
      }
    }
  }

  function updateActionFeedback(key, action) {
    if (welcomeDlg.open) {
      setUpdateFeedback(key);
      setUpdateButton(welcomeOpenBtn, action);
    }
    if (!updateNote.hidden) {
      updateNotice = { key, action };
      updateNoteText.textContent = IC.t(key);
      setUpdateButton(updateNoteOpen, action);
    }
  }

  async function welcomeCheckNow() {
    const restoreFocus = document.activeElement === welcomeCheck;
    welcomeCheck.disabled = true;
    setUpdateFeedback("welcome.checking");
    setUpdateButton(welcomeOpenBtn, null);
    try {
      const data = await runUpdateCheck();
      if (data.update_available) {
        const message = updateMessage(data);
        showUpdateNote(data);
        setUpdateFeedback(message.key, message.params);
        setUpdateButton(welcomeOpenBtn, message.action);
      } else if (data.edition === "store" && data.update_available === null) {
        setUpdateFeedback("store.update_unavailable");
        setUpdateButton(welcomeOpenBtn, "store");
      } else {
        hideUpdateNote();
        setUpdateFeedback("welcome.uptodate", { version: "v" + data.current });
      }
    } catch (_) {
      setUpdateFeedback("welcome.check_fail");
    } finally {
      welcomeCheck.disabled = false;
      if (restoreFocus && welcomeDlg.open && !welcomeDlg.contains(document.activeElement)) welcomeCheck.focus();
    }
  }

  function openWelcome(firstRun) {
    if (!welcomeDlg) return;
    welcomeFirstRun = !!firstRun;
    const title = $("#welcomeTitle");
    if (title) title.textContent = IC.t(firstRun ? "welcome.title" : "about.title");
    if (welcomeOk) welcomeOk.textContent = IC.t(firstRun ? "welcome.cta_start" : "welcome.cta_close");
    const wl = $("#welcomeLang");
    if (wl) wl.value = IC.lang;
    const wt = $("#welcomeTheme");
    if (wt && window.VTheme) wt.value = VTheme.get();
    if (welcomeUpdate) welcomeUpdate.checked = updateCheckEnabled();
    setUpdateFeedback("");
    setUpdateButton(welcomeOpenBtn, null);
    if (typeof welcomeDlg.showModal === "function") welcomeDlg.showModal();
  }

  if (welcomeDlg) {
    try { welcomeFirstRun = localStorage.getItem(ONBOARD_KEY) !== "1"; } catch (e) {}
    // Chiusura (pulsante o Escape): il benvenuto non si ripete, l'opzione si salva.
    welcomeDlg.addEventListener("close", () => {
      try { localStorage.setItem(ONBOARD_KEY, "1"); } catch (e) {}
      if (welcomeFirstRun) persistPreferences({ onboarded: true });
      setUpdateCheckEnabled(updateCheckEnabled());
    });
    if (welcomeUpdate) {
      welcomeUpdate.addEventListener("change", () => {
        setUpdateCheckEnabled(welcomeUpdate.checked);
        persistPreferences({ update_check: welcomeUpdate.checked });
      });
    }
    if (welcomeOk) welcomeOk.addEventListener("click", () => welcomeDlg.close());
    if (welcomeCheck) welcomeCheck.addEventListener("click", welcomeCheckNow);
    if (welcomeOpenBtn) welcomeOpenBtn.addEventListener("click", performUpdateAction);
    const wt = $("#welcomeTheme");
    if (wt) wt.addEventListener("change", () => { if (window.VTheme) VTheme.set(wt.value); });
    document.addEventListener("vscon:theme", () => {
      const sel = $("#welcomeTheme");
      if (sel && window.VTheme) sel.value = VTheme.get();
    });
  }
  const btnAbout = $("#btnAbout");
  if (btnAbout) btnAbout.addEventListener("click", () => openWelcome(false));
  const btnAboutHead = $("#btnAboutHead");
  if (btnAboutHead) btnAboutHead.addEventListener("click", () => openWelcome(false));
  if (updateNoteOpen) updateNoteOpen.addEventListener("click", performUpdateAction);
  const updateNoteX = $("#updateNoteX");
  if (updateNoteX) updateNoteX.addEventListener("click", hideUpdateNote);

  // Dopo l'i18n di init (evento vscon:lang): benvenuto al primo avvio e,
  // solo se l'utente ha attivato l'opzione, il controllo aggiornamenti.
  document.addEventListener("vscon:lang", async function welcomeBoot() {
    if (welcomeBooted) return;
    welcomeBooted = true;
    const prefs = await desktopPreferences;
    if (prefs && typeof prefs === "object") {
      if (typeof prefs.onboarded === "boolean") welcomeFirstRun = !prefs.onboarded;
      if (typeof prefs.update_check === "boolean") setUpdateCheckEnabled(prefs.update_check);
      if (prefs.theme && window.VTheme && prefs.theme !== VTheme.get()) VTheme.set(prefs.theme);
      if (prefs.language && prefs.language !== IC.lang) await IC.setLang(prefs.language);
      saveDesktopPreferences = true;
      let theme = window.VTheme?.get();
      let language = IC.lang;
      document.addEventListener("vscon:theme", (event) => {
        const next = event.detail.theme;
        if (next === theme) return;
        theme = next;
        persistPreferences({ theme });
      });
      document.addEventListener("vscon:lang", () => {
        if (IC.lang === language) return;
        language = IC.lang;
        persistPreferences({ language });
      });
    }
    if (welcomeFirstRun) openWelcome(true);
    if (updateCheckEnabled()) {
      runUpdateCheck()
        .then((data) => { if (data.update_available) showUpdateNote(data); })
        .catch(() => { /* controllo silenzioso: nessun avviso se la rete manca */ });
    }
  });

  /* ---------- boot ---------- */
  function renderConfigStatus(cfg) {
    if (!cfg) return;
    const appVersion = $("#appVersion");
    if (appVersion && cfg.version) appVersion.textContent = "v" + cfg.version;
    const welcomeVer = $("#welcomeVer");
    if (welcomeVer && cfg.version) {
      welcomeVer.textContent = IC.t("welcome.ver", { version: "v" + cfg.version });
    }
    const updateHint = $("#welcomeUpdateHint");
    if (updateHint) {
      const key = cfg.edition === "store" ? "store.update_hint" : "welcome.update_hint";
      updateHint.dataset.i18n = key;
      updateHint.textContent = IC.t(key);
    }
    if (cfg.support && cfg.support.kofi_url) kofiUrl = cfg.support.kofi_url;
    if (videoStatus) {
      const missing = !!(cfg.video && cfg.video.ffmpeg_available === false);
      videoStatus.hidden = !missing;
      videoStatus.textContent = missing ? IC.t("dyn.ffmpeg_missing") : "";
      const btnV = document.getElementById("btnVideoRecheck");
      if (btnV) btnV.hidden = !missing;
    }
    if (txtOcrStatus) {
      const missing = !(cfg.ocr && cfg.ocr.available);
      txtOcrStatus.hidden = !missing;
      txtOcrStatus.textContent = missing ? IC.t("dyn.ocr_off") : "";
      const btnO = document.getElementById("btnOcrRecheck");
      if (btnO) btnO.hidden = !missing;
    }
    if (scanStatus) {
      const missing = !(cfg.scan && cfg.scan.available);
      scanStatus.hidden = !missing;
      scanStatus.textContent = missing ? IC.t("scan.no_engine") : "";
      if (btnScan) btnScan.disabled = missing;
    }
  }
  fetch("/api/config")
    .then((r) => r.json())
    .then((cfg) => {
      bootCfg = cfg;
      renderConfigStatus(cfg);
    })
    .catch(() => {});

  /* ---------- Ricontrolla motori esterni (ffmpeg / Tesseract) ---------- */
  async function recheckEngines(btn) {
    btn.disabled = true;
    try {
      const r = await fetch("/api/engines/recheck", { method: "POST" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const res = await r.json();
      if (bootCfg) {
        bootCfg.video = Object.assign({}, bootCfg.video, res.video || {});
        bootCfg.ocr = res.ocr || bootCfg.ocr;
        renderConfigStatus(bootCfg);
      }
      showToast(IC.t("dyn.recheck_ok"), "ok");
    } catch (_) {
      showToast(IC.t("dyn.recheck_err"), "err");
    } finally {
      btn.disabled = false;
    }
  }
  document.querySelectorAll("[data-recheck]").forEach((btn) => {
    btn.addEventListener("click", () => recheckEngines(btn));
  });

  /* ---------- i18n live refresh ---------- */
  function refreshDynamicI18n() {
    try { renderQueue(); } catch (e) {}
    try { renderImgToPdf(); } catch (e) {}
    try { renderMergeList(); } catch (e) {}
    try { renderResults(); } catch (e) {}
    try { renderEdTools(); } catch (e) {}
    try { syncEdBlock(); } catch (e) {}
    try { edRenderPreviewBadgeText(); } catch (e) {}
    try { syncNavLabels(); } catch (e) {}
    try { if (scanPageEmpty && !scanPageEmpty.hidden) scanSetEmpty(scanEmptyKey); } catch (e) {}
    renderConfigStatus(bootCfg);
    const welcomeT = $("#welcomeTitle");
    if (welcomeT) welcomeT.textContent = IC.t(welcomeFirstRun ? "welcome.title" : "about.title");
    if (welcomeOk) welcomeOk.textContent = IC.t(welcomeFirstRun ? "welcome.cta_start" : "welcome.cta_close");
    if (updateNote && !updateNote.hidden && updateNotice) {
      updateNoteText.textContent = IC.t(updateNotice.key, updateNotice.params);
    }
    if (welcomeFeedback) setUpdateFeedback(welcomeFeedback.key, welcomeFeedback.params);
    const btn = $("#btnConvert");
    if (btn && !btn.disabled) btn.textContent = IC.t("btn.convert");
    if (renameValueLabel) renameValueLabel.textContent = renameLabelFor(renameMode.value);
    document.querySelectorAll("[data-rm]").forEach((b) => {
      b.setAttribute("aria-label", IC.t("list.remove"));
    });
  }
  document.addEventListener("vscon:lang", refreshDynamicI18n);

  /* ---------- rail e strumenti: emoji fuori dal tema Pro ---------- */
  function isProTheme() {
    return document.documentElement.classList.contains("theme-pro");
  }
  function stripEmoji(s) {
    return String(s).replace(/^[^\p{L}\p{N}]+/u, "").trim();
  }
  function syncNavLabels() {
    const pro = isProTheme();
    document.querySelectorAll(".tabs .tab").forEach((b) => {
      const span = b.querySelector(".nav-label");
      if (!span) return;
      const key = span.getAttribute("data-i18n");
      const raw = key ? IC.t(key) : span.textContent;
      const txt = pro ? stripEmoji(raw) : raw;
      span.textContent = txt;
      b.setAttribute("aria-label", txt);
      b.setAttribute("title", txt);
    });
  }
  document.addEventListener("vscon:theme", () => {
    try { syncNavLabels(); } catch (e) {}
    try { renderEdTools(); } catch (e) {}
    try { syncEdBlock(); } catch (e) {}
  });
  syncNavLabels();
})();
