/* Kestrel: dark / light switch in the top bar (the choice is remembered on this device). */
(function () {
  var root = document.documentElement;
  function sync() {
    var dark = root.dataset.theme === "dark";
    document.querySelectorAll(".theme-tog").forEach(function (b) {
      b.setAttribute("aria-pressed", dark ? "true" : "false");
      b.setAttribute("aria-label", dark ? "Switch to light mode" : "Switch to dark mode");
      b.title = dark ? "Light mode" : "Dark mode";
    });
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest(".theme-tog");
    if (!b) return;
    var n = root.dataset.theme === "dark" ? "light" : "dark";
    root.dataset.theme = n;
    try { localStorage.setItem("kestrel-theme", n); } catch (er) { /* ignore */ }
    sync();
  });
  sync();
})();
