/* The guided tour: real tools, practice files, one thing at a time.
   The page darkens except for the part being explained, which stays usable. */
window.VTour = (() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const t = (key, params) => IC.t(key, params);

  /* ---------- practice files ---------- */
  const files = {};
  async function practicePdf() {
    const response = await fetch("/api/practice-pdf");
    if (!response.ok) throw new Error(String(response.status));
    return new File([await response.blob()], t("practice.file") + ".pdf", { type: "application/pdf" });
  }
  function practicePhoto() {
    const canvas = Object.assign(document.createElement("canvas"), { width: 1800, height: 1200 });
    const c = canvas.getContext("2d");
    const sky = c.createLinearGradient(0, 0, 0, 1200);
    [[0, "#2b1430"], [.35, "#a3303f"], [.6, "#f08a4b"], [.75, "#fbd9a0"]].forEach(([at, colour]) => sky.addColorStop(at, colour));
    c.fillStyle = sky;
    c.fillRect(0, 0, 1800, 1200);
    c.fillStyle = "#fff1cf";
    c.beginPath();
    c.arc(1180, 700, 120, 0, 7);
    c.fill();
    ["#8c3547", "#5b2439", "#35172b", "#1a0d18"].forEach((colour, row) => {
      c.fillStyle = colour;
      c.beginPath();
      c.moveTo(0, 1200);
      for (let x = 0; x <= 1800; x += 6) {
        const wave = Math.sin(x / (210 - row * 28) + row * 1.7) * 60 + Math.sin(x / 71 + row * 3) * 22 + Math.sin(x / 13 + row) * 4;
        c.lineTo(x, 770 + row * 105 - wave);
      }
      c.lineTo(1800, 1200);
      c.fill();
    });
    return new Promise((done) => canvas.toBlob((blob) => done(new File([blob], t("practice.photo") + ".jpg", { type: "image/jpeg" })), "image/jpeg", .97));
  }
  function practiceTable() {
    const rows = [["", "€"], [t("practice.item1"), "850,00"], [t("practice.item2"), "420,00"], [t("practice.item3"), "310,00"], [t("practice.total"), "1580,00"]];
    return new File(["\ufeff" + rows.map((row) => row.join(";")).join("\r\n")], t("practice.table") + ".csv", { type: "text/csv" });
  }
  const MAKERS = { pdf: practicePdf, photo: practicePhoto, table: practiceTable };
  const file = (kind) => (files[kind] ||= Promise.resolve(MAKERS[kind]()));

  /* ---------- the stops ---------- */
  const desk = () => window.VDesk;
  let lent = [];   // tools that received a practice file from the tour
  async function open(key, kind) {
    desk().open(key);
    if (!kind || desk().count(key)) return;
    lent.push(key);
    desk().feed(key, [await file(kind)]);
  }
  const editor = (mode) => async () => {
    await open("pdf-edit", "pdf");
    await until(() => desk().pages() > 0);
    desk().mode(mode);
  };
  const jobs = (group) => desk().tools(group).map((key) => [desk().title(key), t("how." + key)]);
  const STOPS = [
    { id: "start", at: ".paper", go: () => desk().home() },
    { id: "jobs", at: "#studioTools", go: () => desk().home() },
    { id: "find", at: "#palOpen", go: () => desk().home() },
    { id: "select", tool: "pdf-edit", at: ".ed-page-wrap", go: editor("edit"), watch: () => desk().changes() },
    { id: "tools", tool: "pdf-edit", at: "#edTools", go: editor("edit") },
    { id: "modes", tool: "pdf-edit", at: "#deskModes", go: editor("edit"),
      list: () => [...["sign", "redact", "pages", "doc"].map((mode) => [t("mode." + mode), t("how.mode." + mode)]), [t("tool.pdf-print"), t("how.pdf-print")]] },
    { id: "pages", tool: "pdf-edit", at: "#edGrid", go: editor("pages"), watch: () => desk().changes() },
    { id: "undo", tool: "pdf-edit", at: () => [$("#edLog"), $("#btnEdUndo")].find((element) => element.offsetParent), go: editor("edit") },
    { id: "save", tool: "pdf-edit", at: ".masthead-right", go: editor("edit") },
    ...[["small", "image", "photo"], ["photo", "photos", "photo"], ["make", "images-pdf", "photo"], ["merge", "pdf-split", "pdf"],
      ["ocr", "pdf-text", "pdf"], ["table", "tables", "table"], ["film", "video", null]].map(([group, key, kind]) => ({
      title: () => t(`group.${group}.t`), list: () => jobs(group), go: () => open(key, kind),
      at: () => desk().pane(key).querySelector(kind ? ".side" : ".stage"),
    })),
    { id: "last", at: "#btnAboutHead", go: () => desk().home() },
  ];
  /** Three steps for the tool on screen; the editor has its own. */
  function stopsFor(key) {
    if (key === "pdf-edit") return STOPS.filter((stop) => stop.tool === key);
    const pane = desk().pane(key);
    const stay = () => desk().open(key);
    return [
      ...(desk().count(key) ? [] : [{ id: "file", at: () => pane.querySelector(".empty") || pane.querySelector(".stage"), go: stay }]),
      { id: "pick", text: () => t("how." + key), at: () => pane.querySelector(".side"), go: stay },
      ...(pane.querySelector(".go .btn.main") ? [{ id: "run", at: () => pane.querySelector(".go .btn.main"), go: stay }] : []),
    ];
  }

  /* ---------- the stage ---------- */
  let shade, ring, card, stops = [], at = 0, timer = 0, turn = 0, busy = false, back = null, seen = 0;
  const until = async (ready, tries = 80) => {
    for (let i = 0; i < tries && !ready(); i++) await new Promise((next) => setTimeout(next, 50));
  };
  function build() {
    shade = document.createElement("div");
    shade.className = "tour-shade";
    ring = document.createElement("div");
    ring.className = "tour-ring";
    card = document.createElement("section");
    card.className = "tour-card";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-labelledby", "tourTitle");
    card.setAttribute("aria-describedby", "tourText");
    card.innerHTML = `<p class="tour-count"><span></span><progress></progress></p><h2 id="tourTitle" tabindex="-1"></h2><div id="tourText"></div>
      <p class="tour-done" role="status"></p>
      <div class="tour-foot"><button type="button" class="tour-skip"></button><button type="button" class="btn tour-back"></button><button type="button" class="btn main tour-next"></button></div>`;
    card.querySelector(".tour-skip").addEventListener("click", stop);
    card.querySelector(".tour-back").addEventListener("click", () => show(at - 1));
    card.querySelector(".tour-next").addEventListener("click", () => (at + 1 < stops.length ? show(at + 1) : stop()));
  }
  const target = () => {
    const where = stops[at].at;
    const element = typeof where === "function" ? where() : $(where);
    return element?.offsetParent || element?.getClientRects().length ? element : null;
  };
  function place() {
    const element = target();
    const w = innerWidth;
    const h = innerHeight;
    const box = element?.getBoundingClientRect() || new DOMRect(w / 2, h / 2, 0, 0);
    const gap = 6;
    const left = Math.max(4, box.left - gap);
    const top = Math.max(4, box.top - gap);
    const right = Math.min(w - 4, box.right + gap);
    const bottom = Math.min(h - 4, box.bottom + gap);
    shade.style.clipPath = `polygon(evenodd, 0 0, ${w}px 0, ${w}px ${h}px, 0 ${h}px, 0 0, ${left}px ${top}px, ${right}px ${top}px, ${right}px ${bottom}px, ${left}px ${bottom}px, ${left}px ${top}px)`;
    Object.assign(ring.style, { left: left + "px", top: top + "px", width: right - left + "px", height: bottom - top + "px" });
    ring.hidden = !element;
    /* Beside the target where there is room; over its emptiest corner when it fills the window. */
    const size = card.getBoundingClientRect();
    const space = { right: w - right, left, below: h - bottom, above: top };
    const m = 16;
    let x = Math.min(Math.max(m, (left + right - size.width) / 2), w - size.width - m);
    let y = Math.min(Math.max(m, (top + bottom - size.height) / 2), h - size.height - m);
    if (space.right >= size.width + 2 * m) x = right + m;
    else if (space.left >= size.width + 2 * m) x = left - size.width - m;
    else if (space.below >= size.height + 2 * m) y = bottom + m;
    else if (space.above >= size.height + 2 * m) y = top - size.height - m;
    else { x = w - size.width - m; y = h - size.height - m; }
    card.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
  }
  function fill() {
    const stop = stops[at];
    card.querySelector(".tour-done").textContent = "";
    card.querySelector(".tour-count span").textContent = t("tour.count", { n: at + 1, total: stops.length });
    Object.assign(card.querySelector("progress"), { max: stops.length, value: at + 1 });
    card.querySelector("h2").textContent = stop.title ? stop.title() : t(`tour.${stop.id}.t`);
    const text = card.querySelector("#tourText");
    text.replaceChildren();
    if (stop.list) {
      for (const [name, words] of stop.list()) {
        const line = document.createElement("p");
        const strong = document.createElement("b");
        strong.textContent = name;
        line.append(strong, " " + words);
        text.append(line);
      }
    } else text.append(Object.assign(document.createElement("p"), { textContent: stop.text ? stop.text() : t(`tour.${stop.id}.p`) }));
    card.querySelector(".tour-skip").textContent = t("tour.skip");
    card.querySelector(".tour-back").textContent = t("tour.back");
    card.querySelector(".tour-back").hidden = at === 0;
    card.querySelector(".tour-next").textContent = t(at + 1 < stops.length ? "tour.next" : "tour.end");
  }
  async function show(index) {
    if (!stops[index]) return;
    const mine = ++turn;   // a second press of "next" overtakes the first
    busy = true;
    at = index;
    fill();
    try { await stops[at].go(); } catch (_) { /* without the practice file the explanation still holds */ }
    if (mine === turn) await until(target, 20);
    if (mine !== turn) return;
    busy = false;
    if (!card?.isConnected) return;
    seen = stops[at].watch?.() || 0;
    place();
    card.querySelector(".tour-next").focus({ preventScroll: true });
  }
  function tick() {
    if (busy) return;
    place();
    const { watch } = stops[at];
    if (watch && watch() > seen) card.querySelector(".tour-done").textContent = t("tour.done");
  }
  function keys(event) {
    if (document.querySelector("dialog[open]")) return;
    const typing = /^(input|textarea|select)$/i.test(event.target.tagName);
    if (event.key === "Escape") stop();
    else if (event.key === "ArrowRight" && !typing) card.querySelector(".tour-next").click();
    else if (event.key === "ArrowLeft" && !typing) show(at - 1);
    else return;
    event.preventDefault();
    event.stopPropagation();
  }
  function start(key = "") {
    if (card?.isConnected) return;
    if (!card) build();
    back = { focus: document.activeElement, view: desk().current(), full: !key };
    stops = key ? stopsFor(key) : STOPS;
    document.body.append(shade, ring, card);
    document.addEventListener("keydown", keys, true);
    timer = setInterval(tick, 150);
    if (!key) file("pdf").catch(() => { delete files.pdf; });   // ready before it is needed
    show(0);
  }
  async function stop() {
    if (!card?.isConnected) return;
    clearInterval(timer);
    document.removeEventListener("keydown", keys, true);
    [shade, ring, card].forEach((element) => element.remove());
    const borrowed = lent;
    lent = [];
    for (const key of borrowed) await desk().empty(key);
    if (back.full) desk().home(true);
    else back.focus?.focus?.();
    for (const kind of Object.keys(files)) delete files[kind];
  }
  document.addEventListener("vscon:lang", () => { if (card?.isConnected) fill(); });
  addEventListener("resize", () => { if (card?.isConnected) place(); });
  return { start, stop, get running() { return !!card?.isConnected; } };
})();
