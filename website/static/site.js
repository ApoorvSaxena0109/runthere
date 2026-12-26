// Theme toggle, copy buttons, and collapsed menus on small screens. The site works without it.
(function () {
  "use strict";

  var root = document.documentElement;
  var status = document.getElementById("status");
  var prefersDark = window.matchMedia("(prefers-color-scheme: dark)");

  function announce(message) {
    status.textContent = "";
    window.setTimeout(function () { status.textContent = message; }, 50);
  }

  // Theme: follow the system until the visitor chooses the other one.
  document.querySelector("button.theme").addEventListener("click", function () {
    var system = prefersDark.matches ? "dark" : "light";
    var next = (root.getAttribute("data-theme") || system) === "dark" ? "light" : "dark";
    if (next === system) root.removeAttribute("data-theme");
    else root.setAttribute("data-theme", next);
    try {
      if (next === system) localStorage.removeItem("runthere-theme");
      else localStorage.setItem("runthere-theme", next);
    } catch (e) {}
    announce(next === "dark" ? "Dark theme" : "Light theme");
  });

  function copyByHand(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var done = document.execCommand("copy");
    document.body.removeChild(area);
    return done ? Promise.resolve() : Promise.reject(new Error("copy refused"));
  }

  function copy(text) {
    if (!navigator.clipboard) return copyByHand(text);
    return navigator.clipboard.writeText(text).catch(function () { return copyByHand(text); });
  }

  document.querySelectorAll("[data-copy]").forEach(function (block) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "copy";
    button.textContent = "Copy";
    button.setAttribute("aria-label", block.dataset.copy === "prompt" ? "Copy the prompt" : "Copy the commands");
    button.addEventListener("click", function () {
      var text = block.getAttribute("data-copy-text") || block.querySelector("pre").textContent;
      copy(text.replace(/\n+$/, "")).then(function () {
        button.textContent = "Copied";
        announce("Copied");
      }, function () {
        button.textContent = "Failed";
        announce("Copying failed. Select the text instead.");
      });
      window.setTimeout(function () { button.textContent = "Copy"; }, 2000);
    });
    (block.querySelector("figcaption") || block).appendChild(button);
  });

  // Long menus start closed where there is no room beside the text.
  function close(selector, query) {
    if (!window.matchMedia(query).matches) return;
    document.querySelectorAll(selector).forEach(function (details) { details.open = false; });
  }
  close(".toc details", "(max-width: 1099px)");
  close(".sidebar details", "(max-width: 799px)");
})();
