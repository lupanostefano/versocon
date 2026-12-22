/* What the desk shows: thumbnails, PDF pages, before/after, video cut, text differences.
 * No network besides this PC: HEIC and TIFF go to /api/thumb, everything else is drawn here.
 */
window.VStage = (() => {
  "use strict";
  const PDF = /\.pdf$/i;
  const IMAGE = /\.(jpe?g|png|webp|bmp|gif)$/i;
  const RAW = /\.(heic|heif|tiff?)$/i;
  const PREVIEW = { headers: { "X-VersoCon-Preview": "1" } };
  const t = (key, values) => window.IC.t(key, values);

  /* at most three slow jobs at a time, newest view first */
  const waiting = [];
  let running = 0;
  function queue(job) {
    return new Promise((resolve, reject) => {
      waiting.push({ job, resolve, reject });
      pump();
    });
  }
  function pump() {
    while (running < 3 && waiting.length) {
      const { job, resolve, reject } = waiting.shift();
      running++;
      job().then(resolve, reject).finally(() => { running--; pump(); });
    }
  }

  const canvasUrl = (canvas) => new Promise((resolve, reject) => canvas.toBlob(
    (blob) => (blob ? resolve(URL.createObjectURL(blob)) : reject(new Error("canvas"))), "image/jpeg", .86));

  async function openPdf(source) {
    if (source.getPage) return source;
    return window.pdfjsLib.getDocument({ data: await source.arrayBuffer(), isEvalSupported: false }).promise;
  }
  async function drawPage(doc, number, width) {
    const page = await doc.getPage(number);
    const base = page.getViewport({ scale: 1 });
    const viewport = page.getViewport({ scale: width / base.width });
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(viewport.width));
    canvas.height = Math.max(1, Math.round(viewport.height));
    await page.render({ canvasContext: canvas.getContext("2d", { alpha: false }), viewport }).promise;
    const url = await canvasUrl(canvas);
    canvas.width = canvas.height = 0;
    return { url, ratio: base.width / base.height };
  }

  async function pictureOf(file, side) {
    let blob = file;
    if (RAW.test(file.name)) {
      const form = new FormData();
      form.append("file", file);
      form.append("side", side);
      const response = await fetch("/api/thumb", { method: "POST", body: form });
      if (!response.ok) throw new Error("thumb");
      blob = await response.blob();
    }
    const bitmap = await createImageBitmap(blob);
    const ratio = bitmap.width / bitmap.height;
    const scale = Math.min(1, side / Math.max(bitmap.width, bitmap.height));
    if (scale === 1) {
      bitmap.close();
      return { url: URL.createObjectURL(blob), ratio };
    }
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    bitmap.close();
    return { url: await canvasUrl(canvas), ratio };
  }
  async function firstPage(file, width) {
    const doc = await openPdf(file);
    try {
      return { ...await drawPage(doc, 1, width), pages: doc.numPages };
    } finally {
      doc.destroy();
    }
  }

  const thumbs = new WeakMap();   // File -> {done, promise}
  function thumb(file) {
    let entry = thumbs.get(file);
    if (!entry) {
      entry = { done: null };
      entry.promise = queue(() => (PDF.test(file.name) ? firstPage(file, 360) : pictureOf(file, 640)))
        .then((value) => (entry.done = value));
      thumbs.set(file, entry);
    }
    return entry;
  }
  const extension = (name) => (/\.([^.]{1,5})$/.exec(name)?.[1] || "").toUpperCase();
  const seen = new IntersectionObserver((entries) => {
    for (const { isIntersecting, target } of entries) {
      if (!isIntersecting) continue;
      seen.unobserve(target);
      target.show?.();
    }
  }, { rootMargin: "300px" });

  /** Fill every `.ph` of a list: the i-th row belongs to the i-th file. */
  function fill(root, files, ready) {
    [...root.children].forEach((row, i) => {
      const holder = row.querySelector(".ph");
      const file = files[i];
      if (!holder || !file) return;
      const put = (picture) => {
        const image = new Image();
        image.alt = "";
        image.draggable = false;
        image.src = picture.url;
        holder.replaceChildren(image);
        ready?.(row, picture, file);
      };
      if (!PDF.test(file.name) && !IMAGE.test(file.name) && !RAW.test(file.name)) {
        holder.textContent = extension(file.name);
        return;
      }
      const known = thumbs.get(file)?.done;
      if (known) return put(known);
      holder.textContent = extension(file.name);
      holder.show = () => thumb(file).promise.then((picture) => holder.isConnected && put(picture)).catch(() => {});
      seen.observe(holder);
    });
  }

  /** The pages of a PDF, drawn only when they come into view. */
  function pages(host, source, { width = 142, tag = "div", dress = () => {}, ready = () => {} } = {}) {
    clearPages(host);
    if (!source || !window.pdfjsLib) return Promise.resolve(null);
    const ticket = {};
    host.ticket = ticket;
    host.urls = [];
    return openPdf(source).then(async (doc) => {
      if (host.ticket !== ticket) {
        if (doc !== source) doc.destroy();
        return null;
      }
      host.doc = doc === source ? null : doc;
      const first = (await doc.getPage(1)).getViewport({ scale: 1 });
      if (host.ticket !== ticket) return null;
      const leaves = Array.from({ length: doc.numPages }, (_, i) => {
        const leaf = document.createElement(tag);
        if (tag === "button") leaf.type = "button";
        leaf.className = "leaf";
        leaf.dataset.page = i + 1;
        const box = document.createElement("span");
        box.className = "box";
        box.style.setProperty("--r", (first.width / first.height).toFixed(4));
        const label = document.createElement("span");
        label.textContent = i + 1;
        leaf.append(box, label);
        dress(leaf, i + 1, doc.numPages);
        box.show = () => queue(async () => {
          if (host.ticket !== ticket) return;
          const picture = await drawPage(doc, i + 1, width * Math.min(2, window.devicePixelRatio || 1));
          if (host.ticket !== ticket) return URL.revokeObjectURL(picture.url);
          host.urls.push(picture.url);
          const image = new Image();
          image.alt = "";
          image.draggable = false;
          image.src = picture.url;
          box.style.setProperty("--r", picture.ratio.toFixed(4));
          box.replaceChildren(image);
        }).catch(() => {});
        seen.observe(box);
        return leaf;
      });
      host.replaceChildren(...leaves);
      ready(doc);
      return doc;
    }).catch(() => null);
  }
  function clearPages(host) {
    host.ticket = null;
    host.querySelectorAll(".box").forEach((box) => seen.unobserve(box));
    host.urls?.forEach((url) => URL.revokeObjectURL(url));
    host.urls = [];
    host.doc?.destroy();
    host.doc = null;
    host.replaceChildren();
  }

  /** Before and after under one movable line. */
  function compare(host, before, after, labels) {
    host.hidden = false;
    let [last, first] = host.querySelectorAll("img");
    if (!first) {
      host.innerHTML = '<img alt=""><img alt=""><u><svg class="i" aria-hidden="true"><use href="#i-reorder" transform="rotate(90 10 10)"/></svg></u><input type="range" min="0" max="100" value="50"><span></span><span></span>';
      [last, first] = host.querySelectorAll("img");
      const line = host.querySelector("input");
      line.addEventListener("input", () => host.style.setProperty("--c", line.value + "%"));
      first.addEventListener("load", () => host.style.setProperty("--r", (first.naturalWidth / first.naturalHeight || 1.5).toFixed(4)));
    }
    host.querySelector("input").setAttribute("aria-label", t("cmp.aria"));
    if (first.getAttribute("src") !== before) first.src = before;
    last.src = after || before;
    const [one, two] = host.querySelectorAll("span");
    one.textContent = labels[0];
    two.textContent = labels[1];
  }

  /** Two sliders on a strip of frames; `changed(start, end, duration)` in seconds. */
  function cutter(root, changed) {
    const [video] = root.getElementsByTagName("video");
    const [from, to] = root.querySelectorAll('.trim input[type="range"]');
    const trim = root.querySelector(".trim");
    const frames = root.querySelector(".frames");
    let duration = 0;
    let url = "";
    let ticket = 0;
    const paint = () => {
      trim.style.setProperty("--a", from.value / 10 + "%");
      trim.style.setProperty("--b", to.value / 10 + "%");
    };
    const moved = (input) => {
      const gap = Math.max(1, Math.ceil(100 / Math.max(duration, .1)));   // never less than a tenth of a second
      if (input === from) from.value = Math.min(+from.value, +to.value - gap);
      else to.value = Math.max(+to.value, +from.value + gap);
      paint();
      const seconds = (value) => Math.round(value / 1000 * duration * 10) / 10;
      video.currentTime = seconds(+input.value);
      changed(+from.value ? seconds(+from.value) : null, +to.value < 1000 ? seconds(+to.value) : null, duration);
    };
    from.addEventListener("input", () => moved(from));
    to.addEventListener("input", () => moved(to));
    video.addEventListener("timeupdate", () => {
      if (!video.paused && +to.value < 1000 && video.currentTime >= to.value / 1000 * duration) video.pause();
    });
    async function film(mine) {
      const reader = document.createElement("video");
      reader.muted = true;
      reader.preload = "auto";
      reader.src = url;
      await new Promise((ok, no) => { reader.onloadeddata = ok; reader.onerror = no; });
      const count = 10;
      const height = 74;
      const width = Math.round(height * (reader.videoWidth / reader.videoHeight || 1.78));
      for (let i = 0; i < count && mine === ticket; i++) {
        reader.currentTime = duration * (i + .5) / count;
        await new Promise((ok) => { reader.onseeked = ok; setTimeout(ok, 1500); });
        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        canvas.getContext("2d").drawImage(reader, 0, 0, width, height);
        if (mine === ticket) frames.append(canvas);
      }
      reader.removeAttribute("src");
      reader.load();
    }
    return {
      open(file) {
        const mine = ++ticket;
        if (url) URL.revokeObjectURL(url);
        url = URL.createObjectURL(file);
        frames.replaceChildren();
        trim.hidden = true;
        duration = 0;
        from.value = 0;
        to.value = 1000;
        paint();
        return new Promise((resolve) => {
          video.onloadedmetadata = () => {
            const playable = Number.isFinite(video.duration) && video.duration > 0 && video.videoWidth > 0;
            duration = playable ? video.duration : 0;
            trim.hidden = !playable;
            if (playable) film(mine).catch(() => {});
            resolve(duration);
          };
          video.onerror = () => resolve(0);
          video.src = url;
        });
      },
      set(start, end) {
        if (!duration) return;
        const place = (value, fallback) => (value === "" ? fallback : Math.max(0, Math.min(1000, +value / duration * 1000)));
        from.value = place(start, 0);
        to.value = place(end, 1000);
        paint();
      },
      get duration() { return duration; },
    };
  }

  /** Word by word: [before, after] as lists of {text, changed}. */
  function words(before, after) {
    const cut = (text) => text.match(/\s+|[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]|[^\s\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]+/gu) || [];
    const a = cut(before);
    const b = cut(after);
    const wide = b.length + 1;
    const table = new Uint16Array((a.length + 1) * wide);
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        table[i * wide + j] = a[i] === b[j] ? table[(i + 1) * wide + j + 1] + 1
          : Math.max(table[(i + 1) * wide + j], table[i * wide + j + 1]);
      }
    }
    const left = [];
    const right = [];
    const push = (list, text, changed) => {
      const last = list[list.length - 1];
      if (last && last.changed === changed) last.text += text;
      else list.push({ text, changed });
    };
    let i = 0;
    let j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) {
        push(left, a[i++], false);
        push(right, b[j++], false);
      } else if (j >= b.length || (i < a.length && table[(i + 1) * wide + j] >= table[i * wide + j + 1])) {
        push(left, a[i], !!a[i].trim());
        i++;
      } else {
        push(right, b[j], !!b[j].trim());
        j++;
      }
    }
    return [left, right];
  }

  return { PREVIEW, fill, thumb, pages, clearPages, compare, cutter, words, pictureOf, firstPage };
})();
