/* VersoCon frontend */
(() => {
  "use strict";

  const $ = (s) => document.querySelector(s);
  const IC = window.IC || { t: (k) => k };
  const fileBatchEnqueue = new Map();

  const fileInput = $("#fileInput");
  const fileList = $("#fileList");
  const btnConvert = $("#btnConvert");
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

  /* ---------- what is on the desk ---------- */
  const icon = (name) => `<svg class="i" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  const plain = (key, values) => stripEmoji(IC.t(key, values));
  const deskFiles = {};   // tool -> files in use
  /** The tool has these files: the stage opens and the header names them. */
  function setFiles(key, files) {
    deskFiles[key] = [...files];
    TOOLS[key].pane.classList.toggle("filled", files.length > 0);
    if (key === activeTool()) syncDesk();
  }

  /* Eight jobs, eighteen tools: pane, file input, formats shown on the cards. */
  const GROUPS = [
    ["edit", ["pdf-edit", "pdf-print"]],
    ["small", ["image", "pdf"]],
    ["photo", ["photos", "pdf-images", "rename"]],
    ["make", ["images-pdf", "office-pdf", "cad-pdf"]],
    ["merge", ["pdf-merge", "pdf-split", "pdf-compare"]],
    ["ocr", ["pdf-text", "image-ocr", "scan"]],
    ["table", ["tables"]],
    ["film", ["video"]],
  ];
  const TOOLS = {
    "pdf-edit": { pane: "subpdf-edit", input: "edPdfIn", formats: "PDF" },
    "pdf-print": { pane: "subpdf-print", input: "printPdfInput", formats: "PDF" },
    image: { pane: "cimg", input: "cImgIn", formats: "HEIC · JPG · PNG" },
    pdf: { pane: "cpdf", input: "cPdfIn", formats: "PDF" },
    photos: { pane: "tabPhotos", input: "fileInput", formats: "HEIC · JPG · PNG · WebP" },
    "pdf-images": { pane: "subpdf-images", input: "pdfIn", formats: "PDF → JPG · PNG" },
    rename: { pane: "crename", input: "renameIn", formats: "JPG · PDF · DOCX" },
    "images-pdf": { pane: "subimages-pdf", input: "imgToPdfIn", formats: "JPG · HEIC → PDF" },
    "office-pdf": { pane: "suboffice-pdf", input: "officeInput", formats: "DOCX · XLSX · PPTX" },
    "cad-pdf": { pane: "subcad-pdf", input: "cadInput", formats: "DWG" },
    "pdf-merge": { pane: "subpdf-merge", input: "mergeIn", formats: "PDF" },
    "pdf-split": { pane: "subpdf-split", input: "splitIn", formats: "PDF" },
    "pdf-compare": { pane: "subpdf-compare", input: "compareOld", formats: "PDF" },
    "pdf-text": { pane: "subpdf-text", input: "txtPdfIn", formats: "PDF · OCR" },
    "image-ocr": { pane: "ocrImageBatch", input: "txtImgIn", formats: "JPG · PNG · OCR" },
    scan: { pane: "subscan", input: "scanIn", formats: "JPG · PDF" },
    tables: { pane: "tabTables", input: "tableInput", formats: "CSV · XLSX · PDF" },
    video: { pane: "tabVideo", input: "videoIn", formats: "MP4 · MP3 · GIF" },
  };
  for (const [group, keys] of GROUPS) {
    for (const key of keys) {
      const tool = TOOLS[key];
      tool.group = group;
      tool.pane = document.getElementById(tool.pane);
      tool.input = document.getElementById(tool.input);
      tool.opened = [];   // called each time the tool comes to the front
    }
  }
  const studioHome = $("#studioHome");
  const studioHomeButton = $("#studioHomeButton");
  const deskModes = $("#deskModes");
  const deskAdd = $("#deskAdd");
  let current = "";
  function activeTool() { return current; }
  const toolName = (key) => plain("tool." + key);
  /** The full name, where the group is not on screen: "Foto" alone would say too little. */
  const TOOL_OF_GROUP = { "pdf-edit": "edit", image: "small", pdf: "small", photos: "photo", tables: "table", video: "film" };
  const toolTitle = (key) => TOOL_OF_GROUP[key] ? IC.t(`group.${TOOL_OF_GROUP[key]}.t`) : toolName(key);

  function syncDesk() {
    const tool = TOOLS[current];
    const editing = current === "pdf-edit";
    const files = deskFiles[current] || [];
    const body = document.body;
    body.dataset.view = current || "home";
    if (!editing) body.classList.remove("focus");
    studioHomeButton.toggleAttribute("aria-current", !current);
    $("#deskTitle").textContent = !current ? "VersoCon" : editing && files.length ? edOriginalName : toolName(current);
    $("#deskFile").textContent = !files.length ? ""
      : editing ? (edPageCount ? IC.t(edUndo.length ? "desk.changed" : "desk.pages", { n: edPageCount }) : "")
        : files.length === 1 ? files[0].name : IC.t("desk.files", { n: files.length });
    deskAdd.hidden = !files.length || current === "pdf-compare";
    deskAdd.textContent = IC.t(tool?.input.multiple ? "desk.add" : "desk.change");
    $("#btnEdUndo").hidden = $("#btnEdRedo").hidden = !editing || !files.length;
    const inEditor = tool?.group === "edit";
    body.dataset.light = !tool ? "home" : inEditor ? (editing ? edModeLight() : "edit") : tool.group;
    const empty = !files.length;
    const buttons = !tool ? [] : inEditor && empty
      ? ["pdf-edit", "pdf-print"].map((key) => [key, toolName(key), key === current, "tool"])
      : inEditor
      ? [...ED_MODES.map(([mode]) => [mode, IC.t("mode." + mode), editing && edMode === mode, "mode"]),
        ["pdf-print", toolName("pdf-print"), !editing, "tool"]]
      : GROUPS.find(([group]) => group === tool.group)[1].map((key) => [key, toolName(key), key === current, "tool"]);
    deskModes.hidden = buttons.length < 2;
    const focused = deskModes.contains(document.activeElement) && document.activeElement.dataset.key;
    deskModes.replaceChildren(...buttons.map(([key, label, on, kind]) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.dataset.key = key;
      button.dataset[kind] = key;
      button.setAttribute("aria-pressed", String(on));
      return button;
    }));
    if (focused) deskModes.querySelector(`[data-key="${focused}"]`)?.focus();
  }

  function openTool(key, files = []) {
    const tool = TOOLS[key];
    const changed = key !== current;
    current = key;
    studioHome.hidden = true;
    for (const [name, other] of Object.entries(TOOLS)) other.pane.hidden = name !== key;
    syncDesk();
    renderResults();
    if (changed) {
      toast.classList.remove("show");
      tool.pane.focus({ preventScroll: true });
      window.scrollTo(0, 0);
      for (const run of tool.opened) run();
    }
    return !files.length || feed(key, files);
  }
  function showStudioHome(focus = false) {
    current = "";
    for (const tool of Object.values(TOOLS)) tool.pane.hidden = true;
    studioHome.hidden = false;
    syncDesk();
    renderResults();
    if (focus) {
      $("#studioTitle").focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }

  function studioMatches(file, input) {
    if (!input.accept) return true;
    return input.accept.split(",").some((accept) => {
      const rule = accept.trim().toLowerCase();
      if (rule.startsWith(".")) return file.name.toLowerCase().endsWith(rule);
      if (rule.endsWith("/*")) return file.type.toLowerCase().startsWith(rule.slice(0, -1));
      return !!rule && file.type.toLowerCase() === rule;
    });
  }
  function give(input, files) {
    const enqueue = fileBatchEnqueue.get(input);
    if (enqueue) return enqueue(files);
    const transfer = new DataTransfer();
    for (const file of files) transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }
  /** Files dropped, carried over or chosen at home reach the tool the same way. */
  function feed(key, files) {
    const { input } = TOOLS[key];
    const good = files.filter((file) => studioMatches(file, input));
    const wrong = files.find((file) => !studioMatches(file, input));
    if (wrong) showToast(IC.t("dyn.fmt_unsupported", { name: wrong.name }), "err");
    if (!good.length) return false;
    if (key === "pdf-compare") {
      const [first, second] = good;
      if (second) give(compareNew, [second]);
      return give(second || !compareOld.files.length ? compareOld : compareNew, [first]);
    }
    return give(input, input.multiple ? good : good.slice(0, 1));
  }

  deskModes.addEventListener("click", (event) => {
    const { mode, tool } = event.target.closest("button")?.dataset || {};
    const carried = deskFiles[current] || [];
    const next = mode ? "pdf-edit" : tool;
    if (!next) return;
    if (next !== current) {
      /* The document follows: from the editor to print it is the edited one. */
      const same = current === "pdf-edit" || current === "pdf-print";
      const files = carried.filter((file) => studioMatches(file, TOOLS[next].input));
      const take = files.length && (same ? deskFiles[next]?.[0] !== files[0] : !deskFiles[next]?.length);
      openTool(next, take ? files : []);
    }
    if (mode) edSetMode(mode);
  });
  deskAdd.addEventListener("click", () => TOOLS[current]?.input.click());
  studioHomeButton.addEventListener("click", () => showStudioHome(true));

  let dragDepth = 0;
  const dragsFiles = (event) => event.dataTransfer?.types.includes("Files");
  const endDrag = () => {
    dragDepth = 0;
    document.body.classList.remove("dragging");
    studioDrop.classList.remove("is-dragging");
  };
  document.addEventListener("dragenter", (event) => {
    if (!dragsFiles(event)) return;
    dragDepth++;
    document.body.classList.add("dragging");
    studioDrop.classList.toggle("is-dragging", !current);
  });
  document.addEventListener("dragleave", (event) => {
    if (dragsFiles(event) && --dragDepth <= 0) endDrag();
  });
  document.addEventListener("dragover", (event) => { if (dragsFiles(event)) event.preventDefault(); });
  document.addEventListener("drop", (event) => {
    if (!dragsFiles(event)) return;
    event.preventDefault();
    endDrag();
    const files = [...event.dataTransfer.files];
    if (!files.length || document.querySelector("dialog[open]")) return;
    const half = event.target.closest?.("[data-drop-into]");
    if (half) {
      const input = document.getElementById(half.dataset.dropInto);
      if (files.length === 1 && studioMatches(files[0], input)) return give(input, files);
    }
    if (current) feed(current, files);
    else selectStudioFiles(files);
  });

  /* ---------- home ---------- */
  const studioFiles = $("#studioFiles");
  const studioDrop = $("#studioDrop");
  let studioSelection = [];

  function openStudioTool(key, pending) {
    const taken = TOOLS[key].input.multiple || key === "pdf-compare" ? pending : pending.slice(0, 1);
    if (openTool(key, taken) && taken.length) {
      studioSelection = studioSelection.filter((file) => !taken.includes(file));
      renderStudioTools();
    }
  }
  function homeRow(name, image, title, details) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "act";
    button.innerHTML = `${icon(image)}<span><b></b><span></span></span>${icon("right")}`;
    button.querySelector("b").textContent = title;
    button.querySelector("span span").textContent = details;
    button.dataset.studioTool = name;
    return button;
  }
  function renderStudioTools() {
    const previous = document.activeElement?.dataset.studioTool;
    const rows = [];
    for (const [group, keys] of GROUPS) {
      if (!studioSelection.length) {
        const row = homeRow(keys[0], group, IC.t(`group.${group}.t`), IC.t(`group.${group}.p`));
        row.addEventListener("click", () => openTool(keys[0]));
        rows.push(row);
        continue;
      }
      for (const key of keys) {
        const { input } = TOOLS[key];
        const pending = studioSelection.filter((file) => studioMatches(file, input));
        if (!pending.length) continue;
        const many = input.multiple || key === "pdf-compare";
        const row = homeRow(key, group, toolTitle(key), pending.length === studioSelection.length && (many || pending.length === 1)
          ? IC.t(`x.${key}.p`)
          : IC.t(many ? "studio.files" : "studio.first_file", { name: pending[0].name, count: pending.length }));
        row.addEventListener("click", () => openStudioTool(key, pending));
        rows.push(row);
      }
    }
    /* A tool that opens anything (rename) comes last. */
    if (studioSelection.length) rows.sort((a, b) => (a.dataset.studioTool === "rename") - (b.dataset.studioTool === "rename"));
    $("#studioTools").replaceChildren(...rows);
    if (previous) rows.find((row) => row.dataset.studioTool === previous)?.focus({ preventScroll: true });
    const chosen = studioSelection.length;
    $("#studioSelection").hidden = $("#studioReset").hidden = !chosen;
    $("#studioToolsTitle").textContent = chosen === 1 ? studioSelection[0].name : IC.t("desk.files", { n: chosen });
    $("#studioFilterStatus").textContent = chosen ? IC.t("home.what") : "";
    $("#studioNoTools").hidden = !!rows.length;
  }
  function selectStudioFiles(selected) {
    studioSelection = [...selected];
    renderStudioTools();
    (studioSelection.length ? $("#studioToolsTitle") : $("#studioTitle")).focus();
  }
  $("#studioPick").addEventListener("click", () => studioFiles.click());
  studioFiles.addEventListener("change", () => {
    if (studioFiles.files.length) selectStudioFiles(studioFiles.files);
    studioFiles.value = "";
  });
  $("#studioReset").addEventListener("click", () => selectStudioFiles([]));

  /* ---------- Ctrl+K: every function by name ---------- */
  const pal = $("#pal");
  const palInput = $("#palInput");
  const palList = $("#palList");
  let palItems = [];
  let palAt = 0;
  const fold = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase();
  function palAll() {
    const items = [];
    for (const [group, keys] of GROUPS) {
      for (const key of keys) {
        items.push({ name: toolTitle(key), more: TOOLS[key].formats, image: group, run: () => openTool(key),
          words: [IC.t(`x.${key}.t`), IC.t(`x.${key}.p`), IC.t(`group.${group}.t`)].join(" ") });
      }
    }
    for (const [mode, actions] of ED_MODES) {
      for (const action of actions) {
        if (action === "select") continue;
        items.push({ name: edToolLabel(action), more: IC.t("tool.pdf-edit") + " · " + IC.t("mode." + mode),
          image: ED_ICONS[action] || action, words: edActionName(action),
          run() { openTool("pdf-edit"); edSetMode(mode, action); } });
      }
    }
    items.push({ name: IC.t("tour.name"), more: "", image: "help", words: IC.t("tour.help"), run: () => VTour.start() });
    items.push({ name: IC.t("about.title"), more: "", image: "gear", words: IC.t("theme.title") + " " + IC.t("welcome.lang"), run: () => openWelcome(false) });
    return items;
  }
  function palRender() {
    const query = fold(palInput.value.trim()).split(/\s+/).filter(Boolean);
    const score = (item) => query.every((word) => fold(item.name).includes(word)) ? 0 : 1;
    palItems = palAll()
      .filter((item) => query.every((word) => fold(`${item.name} ${item.more} ${item.words}`).includes(word)))
      .sort((a, b) => score(a) - score(b));
    palAt = 0;
    palList.innerHTML = palItems.map((item, i) => `<li role="option" id="pal-${i}" data-i="${i}">${icon(item.image)}${esc(item.name)}<span>${esc(item.more)}</span></li>`).join("");
    $("#palNone").hidden = palItems.length > 0;
    palMark();
  }
  function palMark() {
    [...palList.children].forEach((row, i) => row.setAttribute("aria-selected", String(i === palAt)));
    const row = palList.children[palAt];
    if (row) palInput.setAttribute("aria-activedescendant", row.id); else palInput.removeAttribute("aria-activedescendant");
    row?.scrollIntoView({ block: "nearest" });
  }
  function palRun() {
    const item = palItems[palAt];
    if (!item) return;
    pal.close();
    item.run();
  }
  function palOpen() {
    if (document.querySelector("dialog[open]")) return;
    palInput.value = "";
    palRender();
    pal.showModal();
  }
  $("#palOpen").addEventListener("click", palOpen);
  palInput.addEventListener("input", palRender);
  palInput.addEventListener("keydown", (event) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step && palItems.length) {
      event.preventDefault();
      palAt = (palAt + step + palItems.length) % palItems.length;
      palMark();
    } else if (event.key === "Enter") {
      event.preventDefault();
      palRun();
    }
  });
  palList.addEventListener("click", (event) => {
    const row = event.target.closest("li");
    if (!row) return;
    palAt = +row.dataset.i;
    palRun();
  });
  pal.addEventListener("click", (event) => { if (event.target === pal) pal.close(); });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (pal.open) pal.close(); else palOpen();
    }
  });

  /* ---------- choices as buttons: the <select> stays the state ---------- */
  document.querySelectorAll("select[data-seg]").forEach((select) => {
    const cards = select.dataset.seg === "pick";
    const box = document.createElement("div");
    box.className = cards ? "pick" : "seg";
    box.setAttribute("role", "radiogroup");
    select.classList.add("held");
    select.tabIndex = -1;
    select.setAttribute("aria-hidden", "true");
    select.after(box);
    function draw() {
      const at = [...box.children].indexOf(document.activeElement);
      const label = document.querySelector(`label[for="${select.id}"]`);
      if (label) box.setAttribute("aria-label", label.textContent.trim());
      box.replaceChildren(...[...select.options].map((option) => {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.value = option.value;
        button.setAttribute("role", "radio");
        button.setAttribute("aria-checked", String(option.selected));
        button.tabIndex = option.selected ? 0 : -1;
        button.disabled = select.disabled;
        const [name, ...rest] = option.text.split(" — ");
        if (cards) {
          button.innerHTML = "<b></b>" + (rest.length ? "<span></span>" : "");
          button.firstChild.textContent = name;
          if (rest.length) button.lastChild.textContent = rest.join(" — ");
        } else button.textContent = option.text;
        return button;
      }));
      if (at >= 0) box.querySelector('[aria-checked="true"]')?.focus();
    }
    function choose(value) {
      if (select.disabled || select.value === value) return;
      select.value = value;
      select.dispatchEvent(new Event("input", { bubbles: true }));
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    box.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (button) { button.focus(); choose(button.dataset.value); }
    });
    box.addEventListener("keydown", (event) => {
      const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      const next = (select.selectedIndex + step + select.options.length) % select.options.length;
      box.children[next].focus();
      choose(select.options[next].value);
    });
    select.addEventListener("change", draw);
    select.addEventListener("vscon:sync", draw);
    new MutationObserver(draw).observe(select, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["disabled"] });
    draw();
  });
  /** A value set by the program, not by a person: only the buttons follow. */
  function setSelect(select, value) {
    select.value = value;
    select.dispatchEvent(new Event("vscon:sync"));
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

  /** A file on the desk: picture, name, weight. */
  const removeButton = (attribute, label) => `<button type="button" class="rm" ${attribute} aria-label="${esc(label)}">${icon("x")}</button>`;
  function renderQueue() {
    fileList.hidden = !files.length;
    fileList.innerHTML = files.map((f, i) => `
      <li class="file" data-i="${i}"><span class="ph"></span>
        <span class="cap"><span class="fname" title="${esc(f.name)}">${esc(f.name)}</span><span class="fsize">${fmtBytes(f.size)}</span></span>
        ${removeButton("data-rm", IC.t("batch.remove", { name: f.name }))}</li>`).join("");
    window.VStage.fill(fileList, files);
    setFiles("photos", files);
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
      const noQuality = fmt === "png" || fmt === "gif";
      qualityInput.disabled = noQuality;
      $("#qualityRow").hidden = noQuality;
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
  function setResults(tool, list) {
    resultsByTool[tool] = list;
    results = list;
    renderResults();
  }
  function renderResults() {
    results = resultsByTool[activeTool()] || [];
    resultsCard.hidden = !results.length;
    if (!results.length) return;
    TOOLS[activeTool()].pane.querySelector(".go").append(resultsCard);
    resultsList.innerHTML = results.map((entry) => resultRow(entry)).join("");
    btnResultsZip.hidden = results.filter((r) => !r.error).length < 2;
  }

  function resultRow(r, index, showPreview = false) {
    if (r.error) {
      return `<li class="file"><span class="fname" title="${esc(r.name)}">${esc(r.name)}</span><span class="ferr">${esc(r.error)}</span></li>`;
    }
    return `<li class="file"><span class="fname" title="${esc(r.name)}">${esc(r.name)}</span>
      ${r.src_size ? `<span class="fsize muted">${fmtBytes(r.src_size)} → </span>` : ""}
      <span class="fsize">${fmtBytes(r.size)}</span>
      ${r.saved_pct > 0 ? `<span class="fsaved">-${r.saved_pct}%</span>` : ""}
      ${r.src_size && r.size >= r.src_size ? `<span class="fsize muted">${esc(IC.t("dyn.already_small"))}</span>` : ""}
      ${r.warning ? `<span class="ferr">${esc(r.warning)}</span>` : ""}
      ${r.reached_target === false ? `<span class="ferr">${esc(IC.t("batch.target_missed"))}</span>` : ""}
      ${showPreview ? `<button type="button" class="btn office-result-preview" data-batch-preview="${index}" aria-label="${esc(IC.t("office.preview_named", { name: r.name }))}">${esc(IC.t("table.preview"))}</button>` : ""}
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

  /** Files whose order matters: drag them, or use the arrows. `look.picture` shows them as sheets. */
  function renderOrderedList(root, files, changed, look = {}) {
    root.hidden = !files.length;
    const arrow = (file, i, step, ok) => `<button type="button" class="rm" data-move="${step}" aria-label="${esc(IC.t(step < 0 ? "list.up" : "list.down", { name: file.name }))}" ${ok ? "" : "disabled"}>${icon(look.picture ? (step < 0 ? "left" : "right") : (step < 0 ? "up" : "down"))}</button>`;
    const row = (file, i) => {
      const name = `<span class="fname" title="${esc(file.name)}">${esc(file.name)}</span>`;
      const before = arrow(file, i, -1, i > 0);
      const after = arrow(file, i, 1, i < files.length - 1);
      const remove = removeButton("data-rm", `${IC.t("list.remove")}: ${file.name}`);
      return look.picture
        ? `<li class="file" data-i="${i}" draggable="true"><span class="ph"></span><span class="mv">${before}<span class="num">${i + 1}</span>${after}${remove}</span>${name}<span class="fsize">${fmtBytes(file.size)}</span></li>`
        : `<li class="file" data-i="${i}"><span>${name}<span class="to"></span></span><span class="fsize">${fmtBytes(file.size)}</span>${before}${after}${remove}</li>`;
    };
    root.innerHTML = files.map(row).join("");
    if (look.picture) window.VStage.fill(root, files, look.ready);
    const moveTo = (from, to) => {
      const [file] = files.splice(from, 1);
      files.splice(to, 0, file);
      changed();
    };
    root.onclick = (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      const i = Number(button.closest("[data-i]").dataset.i);
      const step = Number(button.dataset.move || 0);
      if (step) moveTo(i, i + step);
      else { files.splice(i, 1); changed(); }
      const next = step
        ? root.children[i + step].querySelector(`[data-move="${step}"]:not(:disabled), [data-move]:not(:disabled)`)
        : root.children[Math.min(i, files.length - 1)]?.querySelector("[data-rm]");
      next?.focus();
    };
    if (look.picture) bindReorder(root, moveTo);
  }
  /** Drag a sheet before another one; `move(from, to)` with positions counted from 0. */
  function bindReorder(root, move) {
    let from = null;
    const clear = () => root.querySelectorAll(".dropat").forEach((row) => row.classList.remove("dropat"));
    const rowOf = (event) => [...root.children].find((row) => row.contains(event.target));
    root.ondragstart = (event) => {
      const row = rowOf(event);
      if (!row) return;
      from = [...root.children].indexOf(row);
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", String(from));
    };
    root.ondragover = (event) => {
      if (from === null) return;
      event.preventDefault();
      clear();
      rowOf(event)?.classList.add("dropat");
    };
    root.ondrop = (event) => {
      const row = rowOf(event);
      clear();
      if (from === null) return;
      event.preventDefault();
      const start = from;
      from = null;
      const at = row ? [...root.children].indexOf(row) : root.children.length;
      const to = at > start ? at - 1 : at;
      if (to !== start) move(start, to);
    };
    root.ondragend = () => { from = null; clear(); };
  }

  btnResultsZip.addEventListener("click", downloadResultsZip);

  function bindFileBatch(root, input, start, endpoint, getOptions, showText = () => {}, preview = null, resultPreview = null, queued = () => {}) {
    const key = root.dataset.key;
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

    function setStatus(key, values) {
      statusKey = key;
      statusValues = values;
      status.textContent = key ? IC.t(key, values) : "";
    }

    function renderQueue() {
      queueList.hidden = queue.length === 0;
      const rows = queueList.classList.contains("rows");
      queueList.innerHTML = queue.map((file, i) => {
        const name = `<span class="fname" title="${esc(file.name)}">${esc(file.name)}</span>`;
        const size = `<span class="fsize">${fmtBytes(file.size)}</span>`;
        const remove = removeButton(`data-batch-remove="${i}"${busy ? " disabled" : ""}`, IC.t("batch.remove", { name: file.name }));
        return rows ? `<li class="file">${name}<span class="table-route">${esc(preview.route(file))}</span>${size}${remove}</li>`
          : `<li class="file"><span class="ph"></span>${queueList.classList.contains("wall") ? `<span class="cap">${name}${size}</span>` : name + size}${remove}</li>`;
      }).join("");
      if (!rows) window.VStage.fill(queueList, queue);
      setFiles(key, queue);
      queued(queue);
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
    function stopPreview() {
      previewRequest?.abort();
      previewRequest = null;
      if (statusKey.startsWith("table.preview_")) setStatus("");
    }
    function clearPreview() {
      stopPreview();
      preview?.render(null);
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
      if (preview) requestPreview(true);
      return true;
    }
    fileBatchEnqueue.set(input, enqueue);
    input.addEventListener("change", () => {
      enqueue(input.files);
      input.value = "";
    });
    queueList.addEventListener("click", (event) => {
      const remove = event.target.closest("[data-batch-remove]");
      if (!remove || busy) return;
      const i = Number(remove.dataset.batchRemove);
      queue.splice(i, 1);
      clearPreview();
      renderQueue();
      if (preview) requestPreview(true);
      const next = queueList.querySelector(`[data-batch-remove="${Math.min(i, queue.length - 1)}"]`);
      [next, pick, start].find((button) => button?.offsetParent)?.focus();   // with one file left the list gives way to the picture
    });
    async function requestPreview(quiet = false) {
      if (busy || !previewFile || previewRequest) return;
      const file = previewFile;
      const settings = getOptions([file], quiet);
      if (!settings) return;
      stopPreview();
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
          setStatus(data.rows.length ? "" : "table.preview_empty");
        } else {
          preview.render(null);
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
    if (preview) {
      function refreshPreview() {
        stopPreview();
        renderQueue();
        requestPreview(true);
      }
      preview.select.addEventListener("change", () => {
        previewFile = queue[Number(preview.select.value)];
        refreshPreview();
      });
      for (const option of options) option.addEventListener("change", refreshPreview);
      preview.button.addEventListener("click", () => requestPreview());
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
      stopPreview();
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
  fileInput.addEventListener("change", () => {
    addFiles([...fileInput.files]);
    fileInput.value = "";
  });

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
  /** 0 -> A, 25 -> Z, 26 -> AA, as in a spreadsheet. */
  function columnName(index) {
    return (index > 25 ? columnName(Math.floor(index / 26) - 1) : "") + String.fromCharCode(65 + index % 26);
  }
  function showTableNote(key) {
    const note = document.createElement("p");
    note.className = "table-preview-note muted";
    note.dataset.i18n = key;
    note.textContent = IC.t(key);
    tablePreview.append(note);
  }
  bindFileBatch(TOOLS.tables.pane, $("#tableInput"), $("#tableConvert"), "/api/convert-table", (files, quiet) => {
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
      $("#tableActions").hidden = files.length < 2;
      $("#tableConvertActions").hidden = files.length === 0;
      for (const element of TOOLS.tables.pane.querySelectorAll("[data-table-for]")) {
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
        Array.from({ length: columns }, (_, i) => `<th scope="col">${columnName(i)}</th>`).join("")
      }</tr></thead><tbody>${data.rows.map((row, index) => `<tr>${
        Array.from({ length: columns }, (_, i) => {
          const before = protectedCells.get(`${index}:${i}`);
          if (before === undefined) return `<td${/^-?\d+([.,]\d+)*$/.test(row[i] ?? "") && !/^0\d/.test(row[i]) ? ' class="n"' : ""}>${esc(row[i] ?? "")}</td>`;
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
      const source = entry.data ? { data: entry.data } : { url: entry.download, httpHeaders: window.VStage.PREVIEW.headers };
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
    setFiles("pdf-print", file.size > 100 * 1024 * 1024 ? [] : [file]);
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
    TOOLS[tab].opened.push(async () => {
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
      ${issues ? "" : `<button type="button" class="btn office-result-preview" data-batch-preview="${index}"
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

  /* ---------- Confronto testuale PDF ---------- */
  const compareOld = $("#compareOld");
  const compareNew = $("#compareNew");
  const compareRun = $("#compareRun");
  const compareStatus = $("#compareStatus");
  const compareResult = $("#compareResult");
  const compareChanges = $("#compareChanges");
  const compareSave = $("#compareSave");
  let comparison = null;
  let comparing = false;
  let compareAt = 0;

  function showComparisonPage() {
    const change = comparison?.changes[compareAt];
    const sides = window.VStage.words(change?.before || "", change?.after || "");
    [["#compareBefore", "del"], ["#compareAfter", "ins"]].forEach(([id, tag], side) => {
      $(id).replaceChildren(...sides[side].map(({ text, changed }) => {
        if (!changed) return document.createTextNode(text);
        const mark = document.createElement(tag);
        mark.textContent = text;
        return mark;
      }));
      if (!sides[side].length) $(id).textContent = "—";
    });
    [...compareChanges.children].forEach((button, i) => button.setAttribute("aria-pressed", String(i === compareAt)));
  }
  function renderComparison() {
    const changes = comparison?.changes || [];
    compareResult.hidden = compareSave.hidden = !changes.length;
    TOOLS["pdf-compare"].pane.classList.toggle("compared", !!changes.length);
    setFiles("pdf-compare", changes.length ? [compareOld.files[0], compareNew.files[0]] : []);
    compareChanges.replaceChildren();
    if (!comparison) return;
    compareStatus.textContent = IC.t("pdf.compare.summary", {
      old: comparison.old_pages, revised: comparison.new_pages, total: changes.length,
    });
    changes.forEach((change, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.innerHTML = "<b></b><span></span>";
      button.firstChild.textContent = IC.t("pdf.compare.page_n", { n: change.new_page ?? change.old_page });
      button.lastChild.textContent = IC.t("pdf.compare." + change.status);
      button.addEventListener("click", () => { compareAt = i; showComparisonPage(); });
      compareChanges.append(button);
    });
    compareAt = Math.min(compareAt, Math.max(0, changes.length - 1));
    showComparisonPage();
  }
  for (const input of [compareOld, compareNew]) {
    input.addEventListener("change", () => {
      const file = input.files[0];
      $("#" + input.id + "Name").textContent = file?.name || "PDF";
      const holder = $("#" + input.id + "Thumb");
      holder.replaceChildren();
      if (file) window.VStage.thumb(file).promise.then((picture) => {
        if (input.files[0] !== file) return;
        const image = new Image();
        image.alt = "";
        image.src = picture.url;
        holder.replaceChildren(image);
      }).catch(() => {});
      comparison = null;
      compareAt = 0;
      compareStatus.textContent = "";
      setResults("pdf-compare", []);
      renderComparison();
      compareRun.disabled = comparing || !compareOld.files.length || !compareNew.files.length;
    });
  }
  compareSave.addEventListener("click", async () => {
    const original = compareOld.files[0];
    const revised = compareNew.files[0];
    const form = new FormData();
    form.append("original", original);
    form.append("revised", revised);
    compareSave.disabled = true;
    try {
      const response = await fetch("/api/pdf-compare-report", { method: "POST", body: form });
      const data = await response.json();
      if (original !== compareOld.files[0] || revised !== compareNew.files[0]) return;
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : IC.t("dyn.generic_error"));
      setResults("pdf-compare", data.results);
    } catch (error) {
      showToast(error.message || String(error), "err");
    } finally {
      compareSave.disabled = false;
    }
  });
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
    $("#pdfQRow").hidden = hideQ;
  }
  pdfFmt.addEventListener("change", syncPdfQuality);
  pdfQ.addEventListener("input", () => (pdfQVal.textContent = pdfQ.value));
  pdfDpi.addEventListener("input", () => (pdfDpiVal.textContent = pdfDpi.value || "150"));

  /** The document of a one-file tool: its pages fill the stage. */
  const pagesHost = (key) => TOOLS[key].pane.querySelector("[data-pages]");
  function showDocument(key, file, options) {
    setFiles(key, file ? [file] : []);
    setResults(key, []);
    return window.VStage.pages(pagesHost(key), file, options);
  }
  $("input#pdfIn").addEventListener("change", function () {
    pdfFile = this.files[0] || null;
    this.value = "";
    showDocument("pdf-images", pdfFile);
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
    renderOrderedList(imgToPdfListEl, imgToPdfFiles, renderImgToPdf, { picture: true, ready: dressSheet });
    setFiles("images-pdf", imgToPdfFiles);
  }
  /** A sheet looks like the page it will become. */
  function dressSheet(row, picture) {
    const holder = row.querySelector(".ph");
    const a4 = $("#imgToPdfPage").value === "a4";
    row.dataset.r = picture.ratio;
    const ratio = a4 ? (picture.ratio > 1 ? 1.414 : .707) : picture.ratio;
    holder.style.height = "auto";
    holder.style.aspectRatio = ratio;
    holder.toggleAttribute("data-m", $("#imgToPdfMargin").value !== "0");
  }
  for (const select of [$("#imgToPdfPage"), $("#imgToPdfMargin")]) select.addEventListener("change", renderImgToPdf);

  btnImgToPdf.addEventListener("click", async () => {
    if (!imgToPdfFiles.length) return showToast(IC.t("dyn.no_images"), "err");
    const fd = new FormData();
    imgToPdfFiles.forEach((f) => fd.append("files", f));
    const ms = (imgToPdfMaxSide.value || "").trim();
    if (ms && +ms > 0) fd.append("max_side", ms);
    fd.append("page", $("#imgToPdfPage").value);
    fd.append("margin", $("#imgToPdfMargin").value);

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
    txtResult.hidden = $("#txtSave").hidden = true;
    showDocument("pdf-text", txtFile);
  });

  btnTxtExtract.addEventListener("click", async () => {
    if (!txtFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const file = txtFile;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("ocr", txtOcrSel.value);
    fd.append("lang", txtLang.value);
    fd.append("layout", $("#txtLayout").value);

    btnTxtExtract.disabled = true;
    btnTxtExtract.textContent = IC.t("btn.extracing");
    try {
      const res = await fetch("/api/pdf-to-text", { method: "POST", body: fd });
      const data = await res.json();
      if (txtFile !== file) return;
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      lastText = data.text || "";
      txtPreview.textContent = lastText || IC.t("dyn.no_text");
      txtResult.hidden = $("#txtSave").hidden = false;
      txtDownload.href = data.results[0].download;
      txtDownload.title = data.results[0].name;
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
    setFiles("video", videoFile ? [videoFile] : []);
    setResults("video", []);
    videoGifStart.value = videoGifEnd.value = "";
    $("#trimLen").textContent = "";
    if (!videoFile) return;
    const file = videoFile;
    videoCut.open(file).then((duration) => {
      if (videoFile !== file) return;
      $("#videoPlayer").hidden = !duration;
      $("#videoNoPreview").hidden = !!duration;
      showCut();
    });
  });
  const videoCut = window.VStage.cutter(TOOLS.video.pane.querySelector(".reel"), (start, end) => {
    videoGifStart.value = start ?? "";
    videoGifEnd.value = end ?? "";
    showCut();
  });
  const clock = (seconds) => `${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(1).padStart(4, "0")}`;
  function showCut() {
    const whole = videoCut.duration;
    const from = +videoGifStart.value || 0;
    const to = +videoGifEnd.value || whole;
    $("#trimLen").textContent = whole ? IC.t("vid.cut", { from: clock(from), to: clock(to), len: clock(Math.max(0, to - from)) }) : "";
  }
  for (const input of [videoGifStart, videoGifEnd]) input.addEventListener("input", () => {
    videoCut.set(videoGifStart.value, videoGifEnd.value);
    showCut();
  });
  document.addEventListener("vscon:lang", showCut);

  videoOp.addEventListener("change", function () {
    vidTranscodeRow.hidden = this.value !== "mp4" && this.value !== "webm";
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
    } else if (op === "audio_mp3" || op === "audio_m4a") {
      url = "/api/jobs/video-audio";
      okKey = "dyn.audio_extracted";
      fd.append("fmt", op === "audio_m4a" ? "m4a" : "mp3");
    } else {
      fd.append("fmt", op);
      if (videoCrf.value) fd.append("crf", videoCrf.value);
    }
    if (videoGifStart.value) fd.append("start", videoGifStart.value);
    if (videoGifEnd.value) fd.append("end", videoGifEnd.value);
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
    renderOrderedList(mergeListEl, mergeFiles, renderMergeList, {
      picture: true,
      ready: (row, picture, file) => {
        const holder = row.querySelector(".ph");
        holder.style.height = "auto";
        holder.style.aspectRatio = picture.ratio;
        row.querySelector(".fsize").textContent = `${IC.t("desk.pages", { n: picture.pages })} · ${fmtBytes(file.size)}`;
      },
    });
    setFiles("pdf-merge", mergeFiles);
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
  let splitTotal = 0;
  splitIn.addEventListener("change", async function () {
    splitFile = this.files[0] || null;
    this.value = "";
    splitPages.value = "";
    splitTotal = 0;
    const doc = await showDocument("pdf-split", splitFile, { tag: "button" });
    splitTotal = doc?.numPages || 0;
    markSplit();
  });
  /** "1-3, 7" -> Set; empty or wrong text -> empty set. */
  function pageSet(text, total) {
    const chosen = new Set();
    for (const part of text.split(/[,;\s]+/)) {
      const range = /^(\d+)(?:[-–—](\d*))?$/.exec(part);
      if (!range) continue;
      const from = +range[1];
      const to = range[2] === undefined ? from : +range[2] || total;
      for (let n = Math.min(from, to); n <= Math.min(total, Math.max(from, to)); n++) if (n > 0) chosen.add(n);
    }
    return chosen;
  }
  function pageText(chosen) {
    const list = [...chosen].sort((a, b) => a - b);
    const parts = [];
    for (let i = 0; i < list.length; i++) {
      const from = list[i];
      while (list[i + 1] === list[i] + 1) i++;
      parts.push(from === list[i] ? from : `${from}-${list[i]}`);
    }
    return parts.join(", ");
  }
  function markSplit() {
    const chosen = pageSet(splitPages.value, splitTotal);
    const host = pagesHost("pdf-split");
    host.classList.toggle("picking", chosen.size > 0);
    for (const leaf of host.children) leaf.setAttribute("aria-pressed", String(chosen.has(+leaf.dataset.page)));
  }
  pagesHost("pdf-split").addEventListener("click", (event) => {
    const leaf = event.target.closest(".leaf");
    if (!leaf) return;
    const chosen = pageSet(splitPages.value, splitTotal);
    const page = +leaf.dataset.page;
    if (!chosen.delete(page)) chosen.add(page);
    splitPages.value = pageText(chosen);
    markSplit();
  });
  splitPages.addEventListener("input", markSplit);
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
      btnSplit.disabled = false; btnSplit.textContent = IC.t("btn.split");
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
  const btnRename = $("#btnRename");
  const renameFiles = [];
  renameIn.addEventListener("change", function () {
    addToList(renameFiles, [...this.files], 500);
    this.value = "";
    renderRenameList();
  });
  function renderRenameList() {
    renderOrderedList(renameListEl, renameFiles, renderRenameList);
    setFiles("rename", renameFiles);
    previewNames(0);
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
  let renameTimer = 0;
  let renameTurn = 0;
  function previewNames(wait = 200) {
    clearTimeout(renameTimer);
    const turn = ++renameTurn;
    if (!renameFiles.length) return;
    renameTimer = setTimeout(async () => {
      const fd = new FormData();
      renameFiles.forEach((f) => fd.append("names", f.name));
      addRenameRule(fd);
      try {
        const res = await fetch("/api/rename-preview", { method: "POST", body: fd });
        const data = await res.json();
        if (turn !== renameTurn) return;
        [...renameListEl.children].forEach((row, i) => {
          const next = res.ok && data.mapping[i];
          row.querySelector(".to").innerHTML = next && next.to !== next.from ? `→ <b>${esc(next.to)}</b>` : "";
        });
      } catch (_) { /* the names stay as they are; the button reports errors */ }
    }, wait);
  }
  TOOLS.rename.pane.querySelector(".side").addEventListener("input", () => previewNames());
  TOOLS.rename.pane.querySelector(".side").addEventListener("change", () => previewNames());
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
  const cImgTarget = $("#cImgTarget");
  const cImgQ = $("#cImgQ");
  const cImgMaxSide = $("#cImgMaxSide");
  const btnCImg = $("#btnCImg");

  const cImgCompare = $("#cImgCompare");
  const cImgFilm = TOOLS.image.pane.querySelector("[data-batch-files]");
  const CIMG_PRESETS = { light: [62, 1600], balanced: [80, ""], sharp: [92, ""] };
  let cImgShown = null;
  let cImgTimer = 0;
  let cImgCall = null;
  let cImgAfter = "";
  function syncCImgMode() {
    const preset = CIMG_PRESETS[cImgMode.value];
    cImgModeRowT.hidden = !!preset;
    $("#cImgQualityRow").hidden = !preset;
    cImgMaxSide.value = preset ? preset[1] : "";
    if (preset) cImgQ.value = preset[0];
  }
  cImgMode.addEventListener("change", syncCImgMode);
  syncCImgMode();
  function markFilm(queue) {
    [...cImgFilm.children].forEach((row, i) => row.setAttribute("aria-current", String(queue[i] === cImgShown)));
  }
  /** One real compression, thrown away: the picture under the line is the file you would get. */
  function trialCompression(wait = 350) {
    clearTimeout(cImgTimer);
    cImgCall?.abort();
    const file = cImgShown;
    if (!file) return;
    cImgTimer = setTimeout(async () => {
      const settings = cImgSettings(true);
      if (!settings) return;
      const call = cImgCall = new AbortController();
      cImgCompare.classList.add("busy");
      try {
        const form = new FormData();
        form.append("file", file);
        form.append("preview", "true");
        for (const [name, value] of Object.entries(settings)) form.append(name, value);
        const [picture, response] = await Promise.all([
          window.VStage.thumb(file).promise, fetch("/api/compress-image", { method: "POST", body: form, signal: call.signal })]);
        if (!response.ok) throw new Error((await response.json()).detail);
        const blob = await response.blob();
        if (cImgCall !== call) return;
        const original = /\.(hei[cf]|tiff?)$/i.test(file.name) ? picture.url : (cImgBefore.get(file) || URL.createObjectURL(file));
        if (original !== picture.url) cImgBefore.set(file, original);
        if (cImgAfter) URL.revokeObjectURL(cImgAfter);
        cImgAfter = URL.createObjectURL(blob);
        window.VStage.compare(cImgCompare, original, cImgAfter, [`${IC.t("before")} ${fmtBytes(file.size)}`, `${IC.t("after")} ${fmtBytes(blob.size)}`]);
        const saved = Math.round((1 - blob.size / file.size) * 100);
        $("#cImgGain").textContent = saved > 0 ? IC.t("cp.gain", { n: saved }) : IC.t("dyn.already_small");
      } catch (error) {
        if (error.name === "AbortError") return;
        cImgCompare.hidden = true;
        $("#cImgGain").textContent = typeof error.message === "string" ? error.message : "";
      } finally {
        if (cImgCall === call) cImgCompare.classList.remove("busy");
      }
    }, wait);
  }
  const cImgBefore = new WeakMap();
  let cImgQueue = [];
  cImgFilm.addEventListener("click", (event) => {
    const row = event.target.closest(".file");
    if (!row || event.target.closest("button")) return;
    cImgShown = cImgQueue[[...cImgFilm.children].indexOf(row)];
    markFilm(cImgQueue);
    trialCompression(0);
  });
  TOOLS.image.pane.querySelector(".side").addEventListener("input", () => trialCompression());
  TOOLS.image.pane.querySelector(".side").addEventListener("change", () => trialCompression());
  document.addEventListener("vscon:lang", () => trialCompression(0));
  function cImgSettings(quiet) {
    const valid = quiet ? "checkValidity" : "reportValidity";
    const settings = { fmt: $("#cImgFmt").value };
    if (cImgMode.value === "target") {
      if (!cImgTarget[valid]()) return null;
      settings.target_bytes = Number(cImgTarget.value) * 1024;
    } else {
      if (!cImgQ[valid]()) return null;
      settings.quality = cImgQ.value;
    }
    if (!cImgMaxSide[valid]()) return null;
    if (Number(cImgMaxSide.value) > 0) settings.max_side = cImgMaxSide.value;
    return settings;
  }
  bindFileBatch(TOOLS.image.pane, $("#cImgIn"), btnCImg, "/api/compress-image", () => cImgSettings(), undefined, null, null, (queue) => {
    cImgQueue = [...queue];
    const before = cImgShown;
    if (!queue.includes(cImgShown)) cImgShown = queue[0] || null;
    markFilm(queue);
    cImgFilm.classList.toggle("one", queue.length === 1);
    if (cImgShown !== before) {
      cImgCompare.hidden = true;
      $("#cImgGain").textContent = "";
      trialCompression(0);
    }
  });

  /* ---------- Comprimi: PDF ---------- */
  let cPdfFile = null;
  const cPdfLevel = $("#cPdfLevel");
  const btnCPdf = $("#btnCPdf");
  $("input#cPdfIn").addEventListener("change", function () {
    cPdfFile = this.files[0] || null;
    this.value = "";
    $("#cPdfCompare").hidden = $("#cPdfBars").hidden = true;
    showDocument("pdf", cPdfFile);
  });
  btnCPdf.addEventListener("click", async () => {
    if (!cPdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    const file = cPdfFile;
    const fd = new FormData();
    fd.append("file", file);
    fd.append("level", cPdfLevel.value);
    btnCPdf.disabled = true;
    btnCPdf.textContent = IC.t("btn.compressing");
    try {
      const res = await fetch("/api/compress-pdf", { method: "POST", body: fd });
      const data = await res.json();
      if (cPdfFile !== file) return;
      if (!res.ok) throw new Error((data && data.detail) || "Errore");
      setResults("pdf", data.results);
      showLighterPdf(file, data.results[0]);
      showToast(IC.t("dyn.pdf_compressed"), "ok");
    } catch (err) {
      showToast(err.message || String(err), "err");
    } finally {
      btnCPdf.disabled = false;
      btnCPdf.textContent = IC.t("btn.cpdf");
    }
  });

  /** First page, original against result, and the two weights. */
  async function showLighterPdf(file, entry) {
    const bars = $("#cPdfBars");
    bars.hidden = false;
    bars.innerHTML = [[IC.t("before"), file.size], [IC.t("after"), entry.size]].map(([name, size]) =>
      `<div><i style="width:${Math.max(2, Math.min(100, size / Math.max(file.size, entry.size) * 100))}%"></i><b>${esc(name)}</b><em>${fmtBytes(size)}</em></div>`).join("");
    try {
      const light = await (await fetch(entry.download, window.VStage.PREVIEW)).blob();
      const [one, two] = await Promise.all([window.VStage.firstPage(file, 1100), window.VStage.firstPage(light, 1100)]);
      if (cPdfFile !== file) return;
      window.VStage.clearPages(pagesHost("pdf"));
      window.VStage.compare($("#cPdfCompare"), one.url, two.url, [IC.t("before"), IC.t("after")]);
    } catch (_) { /* the weights are enough */ }
  }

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
  const edPgPrev = document.getElementById("edPgPrev");
  const edPgNext = document.getElementById("edPgNext");
  const edZoomIn = document.getElementById("edZoomIn");
  const edZoomOut = document.getElementById("edZoomOut");
  const edZoomFit = document.getElementById("edZoomFit");
  const edZoomLabel = document.getElementById("edZoomLabel");
  const edPageWrap = edPageEl.parentElement;
  const edStrip = $("#edStrip");
  const edGrid = $("#edGrid");
  const edText = $("#edText");
  const edBubble = $("#edBubble");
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
    "edStampText", "edStampColor", "edStampSize", "edTextBody", "edTextColor", "edTextSize",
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
        const words = act === "text" ? $("#edTextBody").value : "";
        edPlaceMark.textContent = words;
        edPlaceMark.style.color = $("#edTextColor").value;
        edPlaceMark.style.fontSize = (+$("#edTextSize").value || 12) * edLastScale + "px";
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
        edStampBox.textContent = $("#edStampText").value;
        edStampBox.style.color = edStampBox.style.borderColor = $("#edStampColor").value;
        edStampBox.style.fontSize = (+$("#edStampSize").value || 14) * edLastScale + "px";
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
    /* Only while signing: elsewhere it would look like a signature that is not in the file. */
    edSigOverlay.hidden = !edSigFile || edAction.value !== "signature";
    if (edSigOverlay.hidden) return;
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
    const box = getComputedStyle(edPageWrap);
    const avail = edPageWrap.clientWidth - parseFloat(box.paddingLeft) - parseFloat(box.paddingRight);
    return Math.min(980, Math.max(240, avail || 640));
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
    edPageEl.style.width = cssW + "px";
    syncDrawLayers();
    redrawPlacePreview();
    const ctx = edCanvas.getContext("2d");
    ctx.clearRect(0, 0, edCanvas.width, edCanvas.height);
    edCanvas.hidden = false;
    try {
      const task = page.render({ canvasContext: ctx, viewport: vp2 });
      edRenderTask = task;
      try { await task.promise; } finally { if (edRenderTask === task) edRenderTask = null; }
      await layText(page, scale, rot, token);
    } catch (e) {
      if (token === edRenderToken) {
        setEmpty(IC.t("dyn.render_err", { msg: (e && e.message ? e.message : e) }));
        edCanvas.hidden = true;
        edPageEl.style.width = "";
        showToast(IC.t("dyn.render_failed"), "err");
      }
    }
  }

  /** The words of the page, transparent, over the drawing: they can be selected. */
  let edTextTask = null;
  async function layText(page, scale, rotation, token) {
    edTextTask?.cancel();
    edTextTask = null;
    edText.replaceChildren();
    edHideBubble();
    edText.hidden = edAction.value !== "select";
    if (edText.hidden) return;
    const content = await page.getTextContent();
    if (token !== edRenderToken) return;
    edText.style.setProperty("--scale-factor", scale);
    const task = window.pdfjsLib.renderTextLayer({
      textContentSource: content, container: edText, viewport: page.getViewport({ scale, rotation }),
    });
    edTextTask = task;
    try { await task.promise; } catch (_) { /* cancelled by the next page */ }
  }
  function edHideBubble() { edBubble.hidden = true; edPicked = null; }
  let edPicked = null;   // {text, rects} of the words selected on the page
  function edReadSelection() {
    const picked = window.getSelection();
    if (edAction.value !== "select" || !picked.rangeCount || picked.isCollapsed || !edText.contains(picked.anchorNode)) return edHideBubble();
    const range = picked.getRangeAt(0);
    const page = edPageEl.getBoundingClientRect();
    const lines = [];
    for (const box of range.getClientRects()) {
      if (box.width < 1 || box.height < 2 || box.width > page.width) continue;
      const line = lines.find((known) => Math.abs((known.top + known.bottom) / 2 - (box.top + box.bottom) / 2) < box.height / 2
        && box.left < known.right + box.height && box.right > known.left - box.height);
      if (line) {
        line.left = Math.min(line.left, box.left);
        line.right = Math.max(line.right, box.right);
        line.top = Math.min(line.top, box.top);
        line.bottom = Math.max(line.bottom, box.bottom);
      } else lines.push({ left: box.left, right: box.right, top: box.top, bottom: box.bottom });
    }
    const text = picked.toString().trim();
    if (!lines.length || !text) return edHideBubble();
    const share = (value, size) => Math.round(value / size * 1e4) / 100;
    edPicked = { text, rects: lines.map((line) => [share(line.left - page.left, page.width), share(line.top - page.top, page.height),
      share(line.right - line.left, page.width), share(line.bottom - line.top, page.height)]) };
    edBubble.hidden = false;
    const first = lines[0];
    const size = edBubble.getBoundingClientRect();
    edBubble.style.left = Math.max(8, Math.min(innerWidth - size.width - 8, (first.left + first.right - size.width) / 2)) + "px";
    edBubble.style.top = Math.max(8, first.top - size.height - 10) + "px";
  }
  /* Dragging selects from the nearest letter to the nearest letter: the browser alone would take
     the rest of the page as soon as the pointer leaves a line. */
  let edLines = null;   // [{span, box}] while dragging; boxes are relative to the page
  let edAnchor = null;
  function edCaretAt(x, y) {
    const page = edText.getBoundingClientRect();
    let near = null;
    let best = Infinity;
    for (const line of edLines) {
      const { box } = line;
      const across = Math.max(box.left - (x - page.left), 0, x - page.left - box.right);
      const down = Math.max(box.top - (y - page.top), 0, y - page.top - box.bottom);
      const far = across + down * 5;
      if (far < best) { best = far; near = line; }
    }
    if (!near) return null;
    const { span, box } = near;
    const px = page.left + Math.min(Math.max(x - page.left, box.left + 1), box.right - 1);
    const py = page.top + Math.min(Math.max(y - page.top, box.top + 1), box.bottom - 1);
    const caret = document.caretRangeFromPoint?.(px, py);
    if (caret && caret.startContainer === span.firstChild) return [span.firstChild, caret.startOffset];
    const after = x - page.left > (box.left + box.right) / 2;
    return [span.firstChild, after ? span.firstChild.length : 0];
  }
  edText.addEventListener("mousedown", (event) => {
    if (event.button || event.detail > 1 || event.shiftKey) return;   // two clicks still take a word
    event.preventDefault();
    if (document.activeElement !== document.body) document.activeElement?.blur();
    const page = edText.getBoundingClientRect();
    edLines = [...edText.querySelectorAll("span")].filter((span) => span.firstChild?.nodeType === 3 && span.textContent.trim()).map((span) => {
      const box = span.getBoundingClientRect();
      return { span, box: { left: box.left - page.left, right: box.right - page.left, top: box.top - page.top, bottom: box.bottom - page.top } };
    });
    edAnchor = edCaretAt(event.clientX, event.clientY);
    window.getSelection().removeAllRanges();
  });
  document.addEventListener("mousemove", (event) => {
    if (!edAnchor) return;
    if (!event.buttons) { edAnchor = edLines = null; return; }
    const view = edPageWrap.getBoundingClientRect();
    if (event.clientY > view.bottom - 24) edPageWrap.scrollTop += 24;
    else if (event.clientY < view.top + 24) edPageWrap.scrollTop -= 24;
    const end = edAnchor[0].isConnected && edCaretAt(event.clientX, event.clientY);
    if (end) window.getSelection().setBaseAndExtent(...edAnchor, ...end);
  });
  document.addEventListener("mouseup", () => { edAnchor = edLines = null; });
  document.addEventListener("pointerup", () => setTimeout(() => { if (activeTool() === "pdf-edit") edReadSelection(); }));
  document.addEventListener("keyup", (event) => { if (event.shiftKey && activeTool() === "pdf-edit") edReadSelection(); });
  edPageWrap.addEventListener("scroll", edHideBubble);
  edBubble.addEventListener("pointerdown", (event) => event.preventDefault());
  edBubble.addEventListener("click", async (event) => {
    const what = event.target.closest("button")?.dataset.bubble;
    if (!what || !edPicked) return;
    const { text, rects } = edPicked;
    window.getSelection().removeAllRanges();
    edHideBubble();
    if (what === "copy") return copyRecognizedText(text);
    const here = JSON.stringify({ [edCurPage]: rects });
    if (what === "redact") return quickEdit("redact", { redact_rects: here, redact_fill: "#000000" });
    return quickEdit("annotate", {
      anno_kind: what, anno_rects: here,
      color: what === "highlight" ? $("#edAnnoColor").value : "", annot_opacity: what === "highlight" ? +$("#edAnnoOpacity").value / 100 : 1,
    });
  });

  let edLoadToken = 0;
  async function loadEdPreview(file, keepView = false) {
    /* Only the last file asked for may reach the desk: a slower one must not take its place. */
    const token = ++edLoadToken;
    edRenderToken++;
    const keepPage = keepView ? edCurPage : 1;
    const keepZoom = keepView ? edZoom : 1;
    const keepScroll = keepView && [edPageWrap.scrollLeft, edPageWrap.scrollTop];
    if (!keepView) clearEdPreview();
    if (!file) {
      if (edPdfDoc) { try { edPdfDoc.destroy(); } catch (e) {} edPdfDoc = null; }
      edPreview.hidden = true;
      setFiles("pdf-edit", []);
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
    setFiles("pdf-edit", [file]);
    if (edPdfDoc) { try { edPdfDoc.destroy(); } catch (e) {} edPdfDoc = null; }
    bindOverlayOnce();
    edStatus.textContent = IC.t("dyn.preview_loading");
    edPageCount = 0; edCurPage = 1;
    if (!keepView) {
      edCanvas.hidden = true;
      edText.replaceChildren();
      edHideBubble();
    }
    setEmpty(IC.t("dyn.ed_page_loading"));
    try {
      const buf = await file.arrayBuffer();
      if (token !== edLoadToken) return;
      const doc = await window.pdfjsLib.getDocument({ data: buf, password: edPdfPw || undefined, isEvalSupported: false }).promise;
      if (token !== edLoadToken) return void doc.destroy();
      edPdfDoc = doc;
      edPageCount = edPdfDoc.numPages;
      edCurPage = Math.min(Math.max(1, keepPage), edPageCount);
      syncPager();
      edZoom = keepZoom;
      syncZoomUI();
      if (!keepScroll) resetWrapScroll();
      edStatus.textContent = "";
      syncDesk();
      edShowPages();
      await renderEdPage();
      if (token !== edLoadToken) return;
      /* An edit leaves you where you were working. */
      if (keepScroll && edCurPage === keepPage) edPageWrap.scrollTo(...keepScroll);
    } catch (e) {
      if (token !== edLoadToken) return;
      const locked = e && (e.name === "PasswordException" || e.code === 1);
      edPdfDoc = null;
      edPageCount = 0;
      window.VStage.clearPages(edStrip);
      window.VStage.clearPages(edGrid);
      edStrip.hidden = true;
      syncDesk();
      if (locked) edSetMode("doc", "unprotect");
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
    for (const leaf of edStrip.children) {
      const here = +leaf.dataset.page === edCurPage;
      leaf.setAttribute("aria-current", String(here));
      if (here && !edStrip.hidden && edStrip.offsetParent) {
        const top = leaf.offsetTop - edStrip.clientHeight / 2 + leaf.offsetHeight / 2;
        if (leaf.offsetTop < edStrip.scrollTop || leaf.offsetTop + leaf.offsetHeight > edStrip.scrollTop + edStrip.clientHeight) edStrip.scrollTop = top;
      }
    }
    if (edPgPrev) edPgPrev.disabled = !edPageCount || edCurPage <= 1;
    if (edPgNext) edPgNext.disabled = !edPageCount || edCurPage >= edPageCount;
  }

  edPgPrev.addEventListener("click", () => goToEdPage(edCurPage - 1));
  edPgNext.addEventListener("click", () => goToEdPage(edCurPage + 1));

  if (edZoomIn) edZoomIn.addEventListener("click", () => stepZoom(1));
  if (edZoomOut) edZoomOut.addEventListener("click", () => stepZoom(-1));
  if (edZoomFit) edZoomFit.addEventListener("click", () => setZoom(1));
  let edEdgeSince = 0;
  let edTurned = 0;
  if (edPageWrap) edPageWrap.addEventListener("wheel", (e) => {
    if (e.ctrlKey) {
      e.preventDefault();
      stepZoom(e.deltaY < 0 ? 1 : -1);
      return;
    }
    /* At the end of a page the wheel goes on to the next one, after a short pause. */
    const down = e.deltaY > 0;
    const atEdge = down ? edPageWrap.scrollTop + edPageWrap.clientHeight >= edPageWrap.scrollHeight - 2 : edPageWrap.scrollTop <= 0;
    const now = performance.now();
    if (!atEdge) { edEdgeSince = 0; return; }
    if (!edEdgeSince) edEdgeSince = now;
    if (now - edEdgeSince < 140 || now - edTurned < 450) return;
    const next = edCurPage + (down ? 1 : -1);
    if (next < 1 || next > edPageCount) return;
    edTurned = now;
    edEdgeSince = 0;
    goToEdPage(next);
    if (!down) requestAnimationFrame(() => { edPageWrap.scrollTop = edPageWrap.scrollHeight; });
  }, { passive: false });

  let edResizeT = null;
  window.addEventListener("resize", () => {
    if (!edPdfDoc || activeTool() !== "pdf-edit") return;
    clearTimeout(edResizeT);
    edResizeT = setTimeout(() => { renderEdPage(); }, 150);
  });

  let edPan = null;
  if (edPageWrap) {
    edPageWrap.addEventListener("pointerdown", (e) => {
      if (e.button !== 0 || (edZoom <= 1 && edAction.value !== "select")) return;
      if (e.target.closest(".textlayer span") || e.target.closest(".ed-draw")) return;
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
    edRenderLog();
    edPicks.clear();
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
  /* A new signature may land below the fold: bring it on screen, ready to be dragged. */
  edSigImag.addEventListener("load", () => edSigOverlay.scrollIntoView({ block: "center", inline: "nearest" }));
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
  const ED_ACTIONS = ["select", "rotate", "delete", "reorder", "watermark", "signature",
    "annotate", "note", "ink", "stamp", "text", "redact", "replace",
    "number", "headerfooter", "insertpage", "extract", "form",
    "protect", "unprotect", "cleanup", "searchable"];
  const edBlocks = {};
  ED_ACTIONS.forEach((a) => { edBlocks[a] = document.getElementById("edBlock-" + a); });
  let inkPadOpen = false;
  let edMode = "";
  let edPageView = false;   // in "Pagine", one page instead of all of them
  const edPicks = new Set();   // pages chosen in the grid
  function syncEdBlock() {
    const act = edAction.value;
    const mode = ED_MODES.find(([, actions]) => actions.includes(act))[0];
    if (mode !== edMode) {
      edMode = mode;
      renderEdTools();
      syncDesk();
      edShowPages();
    }
    TOOLS["pdf-edit"].pane.dataset.act = act;
    $("#edTitle").textContent = edToolLabel(act);
    for (const [name, block] of Object.entries(edBlocks)) block.hidden = name !== act;
    btnEdApply.hidden = act === "select";
    const pad = document.getElementById("edSignPad");
    if (pad) pad.hidden = (act !== "signature" || !inkPadOpen);
    const sigHint = document.getElementById("edHintSig");
    if (sigHint) sigHint.hidden = (act !== "signature");
    applySigBoxToDom();
    edUpdateRotUI();
    syncDrawLayers();
    redrawPlacePreview();
    updateEdToolsActive();
    edMarkPicks();
    edText.hidden = act !== "select";
    if (act === "select") { if (edPdfDoc && !edText.childElementCount) renderEdPage(); } else edHideBubble();
    scheduleEdPreview(0, true);
  }
  /* The modes in the top bar, each with its tools on the dock; #edAction keeps the state. */
  const ED_MODES = [
    ["edit", ["select", "annotate", "text", "ink", "note", "stamp", "replace", "watermark"]],
    ["sign", ["signature", "form"]],
    ["redact", ["redact", "cleanup"]],
    ["pages", ["rotate", "delete", "reorder", "insertpage", "extract"]],
    ["doc", ["number", "headerfooter", "protect", "unprotect", "searchable"]],
  ];
  const ED_TOOL_KEY = { watermark: "wm", signature: "sig", headerfooter: "hf" };
  const ED_ICONS = { annotate: "hl", ink: "pen", signature: "sign", rotate: "rot", delete: "del" };
  function edModeLight() { return { sign: "sign", redact: "redact", pages: "pages" }[edMode] || "edit"; }
  function edToolLabel(action) { return IC.t("ed.t." + action); }
  function edActionName(action) { return action === "select" ? "" : plain("pdf.edit." + (ED_TOOL_KEY[action] || action)); }
  function edSetMode(mode, action) {
    edPageView = false;
    setEdAction(action || ED_MODES.find(([name]) => name === mode)[1][0]);
    edShowPages();
  }
  function setEdAction(action) {
    edAction.value = action;
    syncEdBlock();
  }
  function renderEdTools() {
    const box = $("#edTools");
    box.setAttribute("aria-label", IC.t("pdf.edit.action"));
    box.innerHTML = ED_MODES.find(([mode]) => mode === edMode)[1].map((action) =>
      `<button class="ed-tool" type="button" data-tool="${action}" aria-pressed="${action === edAction.value}">${icon(ED_ICONS[action] || action)}<span>${esc(edToolLabel(action))}</span></button>`).join("");
  }
  function updateEdToolsActive() {
    document.querySelectorAll("#edTools .ed-tool").forEach((b) => {
      const active = b.getAttribute("data-tool") === edAction.value;
      b.setAttribute("aria-pressed", String(active));
    });
  }
  const edToolsBox = document.getElementById("edTools");
  if (edToolsBox) edToolsBox.addEventListener("click", (e) => {
    const btn = e.target.closest(".ed-tool");
    if (!btn) return;
    setEdAction(btn.dataset.tool);
    btn.focus();
  });
  edAction.addEventListener("change", syncEdBlock);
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
    const file = edPdfFile;
    btnFormLoad.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch("/api/pdf-form-fields", { method: "POST", body: fd });
      const data = await r.json().catch(() => ({}));
      if (edPdfFile !== file) return;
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
    edMarkPicks();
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
    if (act === "select") throw new Error("");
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
    if (act === "select" || act === "cleanup" || ED_OVERLAY_ACTIONS.includes(act) || !edGrid.hidden) return true;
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
    edGrid.setAttribute("aria-busy", String(edApplyBusy));   // page numbers are about to change: no clicks meanwhile
  }
  const edSnapshot = () => ({
    file: edPdfFile, href: edDownload.getAttribute("href"), name: edDownload.download,
    ready: !edDownload.hidden, page: edCurPage, done: edDone,
  });
  /* What was done, in order: the panel shows it and the last step can be undone there. */
  let edDone = [];
  function edRenderLog() {
    if (!edUndo.length) edDone = [];
    const list = $("#edLogList");
    $("#edLogEmpty").hidden = edDone.length > 0;
    list.innerHTML = [...edDone].reverse().map(([action, page], i) => `<li><span>${esc(edToolLabel(action))}${page ? " · " + esc(IC.t("pdf.compare.page_n", { n: page })) : ""}</span>${
      i ? "" : `<button type="button" class="rm" aria-label="${esc(IC.t("ed.undo"))}" title="${esc(IC.t("ed.undo"))}">${icon("undo")}</button>`}</li>`).join("");
  }
  $("#edLogList").addEventListener("click", (event) => {
    if (event.target.closest("button")) edTravel(edUndo, edRedo);
  });
  function edPushUndo(snapshot) {
    edUndo.push(snapshot);
    edRedo = [];
    /* I File restano su disco o in memoria del browser: tetto complessivo. */
    let total = edUndo.reduce((sum, step) => sum + step.file.size, 0);
    while (edUndo.length > 1 && total > ED_HISTORY_BYTES) total -= edUndo.shift().file.size;
  }
  let edUndoNext = false;   // Ctrl+Z pressed while an edit is still being applied: it runs right after
  async function edTravel(from, to) {
    if (edApplyBusy) edUndoNext = from === edUndo;
    if (!from.length || edApplyBusy) return;
    to.push(edSnapshot());
    const step = from.pop();
    edPdfFile = step.file;
    edDownload.href = step.href || "#";
    edDownload.download = step.name;
    edDownload.hidden = !step.ready;
    edDone = step.done;
    edPicks.clear();
    edRenderLog();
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
    const key = e.key.toLowerCase();
    if (key === "s" && !edDownload.hidden) { e.preventDefault(); edDownload.click(); return; }
    if (/^(input|textarea|select)$/i.test(e.target.tagName || "")) return; /* lì annulla il testo */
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

  btnEdApply.addEventListener("click", () => {
    if (!edPdfFile) return showToast(IC.t("dyn.pick_pdf_first"), "err");
    let fd;
    try { fd = buildEdForm(); } catch (e) { return showToast(e.message || String(e), "err"); }
    if (edAppliedSig !== null && edFormSignature(fd) === edAppliedSig) {
      /* Evita il doppio effetto involontario (es. secondo click su Ruota). */
      return showToast(IC.t("dyn.edit_already_applied"), "info");
    }
    return applyEdit(fd, edAction.value);
  });

  /** A single gesture on the page: same road as «Applica», with its own values. */
  function quickEdit(action, values) {
    if (!edPdfFile || edApplyBusy) return;
    const fd = new FormData();
    fd.append("file", edPdfFile, edOriginalName || edPdfFile.name);
    fd.append("action", action);
    for (const [name, value] of Object.entries(values)) fd.append(name, value);
    return applyEdit(fd, action, true);
  }

  async function applyEdit(fd, action, quick = false) {
    const sourceFile = edPdfFile;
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
      const local = ["annotate", "note", "ink", "stamp", "text", "redact", "signature"].includes(action) && !fd.get("needle");
      edDone = [...edDone, [action, local ? edCurPage : 0]];
      edRenderLog();
      if (action === "ink") edInkMarks = {};
      /* The mark is on the page now: its outline would sit on top of it. */
      if (["text", "stamp", "note"].includes(action)) setEdAction("select");
      if (action === "redact" && !quick) edRectMarks = {};
      if (["delete", "reorder", "insertpage", "extract"].includes(action)) {
        clearEdMarks();
        edPicks.clear();
        edWritePicks();
      }
      const warn = data.redaction && (data.redaction.still_on.length || data.redaction.unreadable.length || data.redaction.attachments);
      edDownload.href = res.download;
      edDownload.download = res.name;
      edDownload.hidden = false;
      // Anteprima live: il risultato diventa il documento di lavoro, così le
      // modifiche successive si applicano in catena e l'utente vede l'effetto.
      edAppliedSig = quick ? null : edFormSignature(fd);
      if (action === "rotate") {
        /* La rotazione è consumata: le frecce ripartono da 0 e ogni applicazione
           è un gesto esplicito (niente guardia «già applicata»). */
        edRotPending = 0;
        edAppliedSig = null;
        edUpdateRotUI();
      }
      try {
        const blob = await (await fetch(res.download, window.VStage.PREVIEW)).blob();
        if (edPdfFile !== sourceFile) return;
        const edited = edPdfFile = new File([blob], res.name, { type: "application/pdf" });
        resetEdCleanupStatus();
        await loadEdPreview(edited, true);
        if (edPdfFile !== edited) return;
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
      if (edUndoNext) edTravel(edUndo, edRedo);
      edUndoNext = false;
    }
  }

  /* ---------- strip and grid of pages ---------- */
  function edShowPages() {
    const grid = edMode === "pages" && !edPageView;
    edPageWrap.hidden = grid;
    edGrid.hidden = !grid;
    if (!edPdfDoc) return;
    edStrip.hidden = grid;
    if (edStrip.shown !== edPdfDoc) {
      edStrip.shown = edPdfDoc;
      window.VStage.pages(edStrip, edPdfDoc, {
        width: 96, tag: "button",
        dress(leaf, n) { leaf.setAttribute("aria-label", IC.t("pdf.compare.page_n", { n })); },
        ready: () => syncPager(),
      });
    }
    if (grid && edGrid.shown !== edPdfDoc) {
      edGrid.shown = edPdfDoc;
      window.VStage.pages(edGrid, edPdfDoc, { width: 172, dress: dressCard, ready: edMarkPicks });
    }
    edMarkPicks();
    if (!grid) renderEdPage();
  }
  function dressCard(card, n, total) {
    card.draggable = true;
    const box = card.querySelector(".box");
    box.setAttribute("role", "button");
    box.tabIndex = 0;
    box.setAttribute("aria-label", IC.t("pdf.compare.page_n", { n }));
    const tools = document.createElement("div");
    tools.className = "tools";
    const label = (key) => `${IC.t(key)} · ${n}`;
    tools.innerHTML = [["-1", "left", "ed.earlier", n > 1], ["rotate", "rot", "pdf.edit.rot_right", true],
      ["delete", "del", "ed.t.delete", total > 1], ["1", "right", "ed.later", n < total]].map(([what, image, key, ok]) =>
      `<button type="button" class="ico" data-card="${what}" aria-label="${esc(label(key))}" title="${esc(IC.t(key))}" ${ok ? "" : "disabled"}>${icon(image)}</button>`).join("");
    card.append(tools);
  }
  function moveEdPage(from, to) {
    const order = Array.from({ length: edPageCount }, (_, i) => i + 1);
    const [page] = order.splice(from, 1);
    order.splice(to, 0, page);
    return quickEdit("reorder", { order: order.join(",") });
  }
  bindReorder(edGrid, moveEdPage);
  edGrid.addEventListener("click", (event) => {
    const card = event.target.closest(".leaf");
    if (!card) return;
    const page = +card.dataset.page;
    const what = event.target.closest("[data-card]")?.dataset.card;
    if (what === "rotate") return quickEdit("rotate", { pages: String(page), angle: "90" });
    if (what === "delete") return quickEdit("delete", { pages: String(page) });
    if (what) return moveEdPage(page - 1, page - 1 + +what);
    if (!event.target.closest(".box")) return;
    if (!edPicks.delete(page)) edPicks.add(page);
    edWritePicks();
    edMarkPicks();
  });
  edGrid.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && event.target.matches(".box")) {
      event.preventDefault();
      event.target.click();
    }
  });
  edGrid.addEventListener("dblclick", (event) => {
    const card = event.target.closest(".box")?.closest(".leaf");
    if (card) edOpenPage(+card.dataset.page);
  });
  edStrip.addEventListener("click", (event) => {
    const leaf = event.target.closest(".leaf");
    if (leaf) goToEdPage(+leaf.dataset.page);
  });
  /** From the grid to one page, without leaving "Pagine". */
  function edOpenPage(page) {
    edPageView = true;
    edShowPages();
    goToEdPage(page);
    scheduleEdPreview(0, true);
  }
  const ED_PICK_FIELDS = ["edRotPages", "edDelPages", "edExtractPages"].map((id) => $("#" + id));
  function edWritePicks() {
    for (const field of ED_PICK_FIELDS) field.value = pageText(edPicks);
  }
  for (const field of ED_PICK_FIELDS) field.addEventListener("input", () => {
    edPicks.clear();
    for (const page of pageSet(field.value, edPageCount)) edPicks.add(page);
    for (const other of ED_PICK_FIELDS) if (other !== field) other.value = field.value;
    edMarkPicks();
  });
  function edMarkPicks() {
    const turn = edAction.value === "rotate" ? edRotPending : 0;
    for (const card of edGrid.children) {
      const picked = edPicks.has(+card.dataset.page);
      card.setAttribute("aria-pressed", String(picked));
      card.querySelector(".box").setAttribute("aria-pressed", String(picked));
      const turned = turn && (picked || !edPicks.size);
      card.classList.toggle("turn", !!turned);
      card.style.setProperty("--turn", (turn > 180 ? turn - 360 : turn) + "deg");
    }
  }

  /* Only the page: F, or the button next to the zoom. */
  const edFocusBtn = $("#edFocus");
  function edSetFocus(on) {
    document.body.classList.toggle("focus", on);
    edFocusBtn.setAttribute("aria-pressed", String(on));
    if (edPdfDoc && edGrid.hidden) renderEdPage();
  }
  edFocusBtn.addEventListener("click", () => edSetFocus(!document.body.classList.contains("focus")));
  document.addEventListener("keydown", (event) => {
    if (activeTool() !== "pdf-edit" || !edPdfDoc || event.ctrlKey || event.metaKey || event.altKey) return;
    if (document.querySelector("dialog[open]") || /^(input|textarea|select)$/i.test(event.target.tagName)) return;
    if (event.key === "f" || event.key === "F") edSetFocus(!document.body.classList.contains("focus"));
    else if (event.key === "Escape") {
      if (document.body.classList.contains("focus")) edSetFocus(false);
      else if (edAction.value !== "select") edSetMode("edit");
    } else if (event.key === "PageDown") goToEdPage(edCurPage + 1);
    else if (event.key === "PageUp") goToEdPage(edCurPage - 1);
    else return;
    event.preventDefault();
  });
  TOOLS["pdf-edit"].opened.push(() => { if (edPdfDoc) edShowPages(); });
  document.addEventListener("vscon:lang", () => {
    edRenderLog();
    edStrip.shown = edGrid.shown = null;
    edShowPages();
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
  const scanEmptyMsg = scanPageEmpty;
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
    setFiles("scan", scanFiles);
    scanListEl.hidden = scanFiles.length < 2;
    scanListEl.innerHTML = scanFiles.map((f, i) => `<li class="file" data-i="${i}" aria-current="${!i}"><span class="ph"></span>
      <span class="fname" title="${esc(f.name)}">${esc(f.name)}</span>${removeButton("data-rm", IC.t("batch.remove", { name: f.name }))}</li>`).join("");
    window.VStage.fill(scanListEl, scanFiles);
    scanListEl.onclick = (e) => {
      const li = e.target.closest("[data-i]");
      if (!li) return;
      const [file] = scanFiles.splice(+li.dataset.i, 1);
      if (!e.target.closest(".rm")) scanFiles.unshift(file);   // the first one is on the desk
      scanClearCorners();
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

  /** Drawn aside and copied at the end: a slower, older file never lands on the visible page. */
  async function renderPdfFirstPage(data, canvas, wanted) {
    if (!window.pdfjsLib) throw new Error(IC.t("dyn.pdfjs_missing"));
    const doc = await window.pdfjsLib.getDocument({ data, isEvalSupported: false }).promise;
    try {
      const page = await doc.getPage(1);
      const base = page.getViewport({ scale: 1 });
      const host = canvas.parentElement;
      const avail = Math.max(240, (host ? host.clientWidth : 0) || 640);
      const vp = page.getViewport({ scale: avail / base.width });
      const dpr = window.devicePixelRatio || 1;
      const sheet = document.createElement("canvas");
      sheet.width = Math.floor(vp.width * dpr);
      sheet.height = Math.floor(vp.height * dpr);
      await page.render({
        canvasContext: sheet.getContext("2d"),
        viewport: vp,
        transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null,
      }).promise;
      if (!wanted()) return;
      canvas.width = sheet.width;
      canvas.height = sheet.height;
      canvas.style.width = "100%";
      canvas.style.height = "auto";
      canvas.getContext("2d").drawImage(sheet, 0, 0);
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
      const token = scanPreviewToken;
      const wanted = () => token === scanPreviewToken;
      fetch(entry.download, window.VStage.PREVIEW)
        .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error("HTTP " + r.status))))
        .then((buf) => renderPdfFirstPage(buf, scanOutCanvas, wanted))
        .then(() => { if (wanted()) scanOutCanvas.hidden = false; })
        .catch(() => { if (wanted()) scanOut.hidden = true; });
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
        await renderPdfFirstPage(buf, scanCanvas, () => token === scanPreviewToken);
        if (token !== scanPreviewToken) return;
        scanCanvas.hidden = false;
      } else {
        const raw = /\.(hei[cf]|tiff?)$/i.test(f.name);
        const url = raw ? (await window.VStage.pictureOf(f, 1600)).url : URL.createObjectURL(f);
        if (token !== scanPreviewToken) return URL.revokeObjectURL(url);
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
    if (welcomeOk) welcomeOk.textContent = IC.t(firstRun ? "tour.alone" : "welcome.cta_close");
    const wl = $("#welcomeLang");
    if (wl) setSelect(wl, IC.lang);
    const wt = $("#welcomeTheme");
    if (wt && window.VTheme) setSelect(wt, VTheme.get());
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
      if (sel && window.VTheme) setSelect(sel, VTheme.get());
    });
  }
  $("#welcomeTour").addEventListener("click", () => { welcomeDlg.close(); VTour.start(); });
  $("#btnHelp").addEventListener("click", () => VTour.start(activeTool()));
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
    syncDesk();
    renderStudioTools();
    try { renderQueue(); } catch (e) {}
    try { renderImgToPdf(); } catch (e) {}
    try { renderMergeList(); } catch (e) {}
    try { renderResults(); } catch (e) {}
    try { renderEdTools(); } catch (e) {}
    try { syncEdBlock(); } catch (e) {}
    try { edRenderPreviewBadgeText(); } catch (e) {}
    try { renderRenameList(); } catch (e) {}
    try { renderScanList(); } catch (e) {}
    try { if (scanPageEmpty && !scanPageEmpty.hidden) scanSetEmpty(scanEmptyKey); } catch (e) {}
    renderConfigStatus(bootCfg);
    const welcomeT = $("#welcomeTitle");
    if (welcomeT) welcomeT.textContent = IC.t(welcomeFirstRun ? "welcome.title" : "about.title");
    if (welcomeOk) welcomeOk.textContent = IC.t(welcomeFirstRun ? "tour.alone" : "welcome.cta_close");
    if (updateNote && !updateNote.hidden && updateNotice) {
      updateNoteText.textContent = IC.t(updateNotice.key, updateNotice.params);
    }
    if (welcomeFeedback) setUpdateFeedback(welcomeFeedback.key, welcomeFeedback.params);
    const btn = $("#btnConvert");
    if (btn && !btn.disabled) btn.textContent = IC.t("btn.convert");
    if (renameValueLabel) renameValueLabel.textContent = renameLabelFor(renameMode.value);
  }
  document.addEventListener("vscon:lang", refreshDynamicI18n);

  function stripEmoji(s) {
    return String(s).replace(/^[^\p{L}\p{N}]+/u, "").trim();
  }
  /* What the guided tour may do. */
  window.VDesk = {
    open: (key) => openTool(key),
    home: showStudioHome,
    current: activeTool,
    count: (key) => (deskFiles[key] || []).length,
    feed,
    pane: (key) => TOOLS[key].pane,
    tools: (group) => GROUPS.find(([name]) => name === group)[1],
    title: toolName,
    mode: (mode) => edSetMode(mode),
    pages: () => edPageCount,
    changes: () => edUndo.length,
    /** Take back the practice files. Reading the edited copy once marks it as handled, or closing would warn about it. */
    async empty(key) {
      if (key === "pdf-edit" && !edDownload.hidden) await fetch(edDownload.href).catch(() => {});
      const { input, pane } = TOOLS[key];
      give(input, []);
      for (let i = 0; i < 40 && deskFiles[key]?.length; i++) {
        const button = pane.querySelector(".file .rm:not([data-move]):not(:disabled)");
        if (!button) break;
        button.click();
      }
      setResults(key, []);
    },
  };
  showStudioHome();
  renderStudioTools();
})();
