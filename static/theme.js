/* Themes of the interface: "pro" (Notte, the default), "light" (Giorno), "manga".
 *
 * - `data-theme` on <html> picks the list of tokens in style.css;
 * - the choice is remembered in localStorage (`versocon.theme`);
 * - it is applied at once (script in <head>), so the page never flashes;
 * - #themeToggle walks through the three themes and says which one is on.
 */
(function () {
  "use strict";
  var KEY = "versocon.theme";
  var THEMES = ["pro", "light", "manga"];
  var NAMES = { pro: "Notte", light: "Giorno", manga: "Manga" };
  var root = document.documentElement;

  function known(name) {
    return THEMES.indexOf(name) === -1 ? "pro" : name;
  }

  function currentTheme() {
    var saved = null;
    try {
      saved = localStorage.getItem(KEY);
    } catch (e) {
      /* private mode: the choice lives in the page only */
    }
    return known(saved || root.dataset.theme);
  }

  function text(key, fallback) {
    var value = window.IC && typeof IC.t === "function" ? IC.t(key) : key;
    return value === key ? fallback : value;
  }

  function applyTheme(name) {
    root.dataset.theme = name;
    root.classList.toggle("theme-pro", name !== "manga");
    var btn = document.getElementById("themeToggle");
    if (!btn) return;
    var label = text("theme." + name, NAMES[name]);
    document.getElementById("themeLabel").textContent = label;
    btn.setAttribute("aria-label", text("theme.title", "Tema") + ": " + label);
    document.dispatchEvent(new CustomEvent("vscon:theme", { detail: { theme: name } }));
  }

  function setTheme(name) {
    var theme = known(name);
    try {
      localStorage.setItem(KEY, theme);
    } catch (e) {
      /* private mode: the choice lives in the page only */
    }
    applyTheme(theme);
  }

  window.VTheme = { get: currentTheme, set: setTheme, all: THEMES };
  applyTheme(currentTheme());

  document.addEventListener("DOMContentLoaded", function () {
    applyTheme(currentTheme());
    document.getElementById("themeToggle").addEventListener("click", function () {
      setTheme(THEMES[(THEMES.indexOf(root.dataset.theme) + 1) % THEMES.length]);
    });
    document.addEventListener("vscon:lang", function () {
      applyTheme(currentTheme());
    });
  });
})();
