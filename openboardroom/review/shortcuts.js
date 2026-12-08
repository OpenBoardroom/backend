// Keyboard shortcuts for the review dashboard (BR-71). Every action is also a
// plain form, so the page works without this script. Targets are found by
// the data-key attributes the server renders.
(() => {
  "use strict";
  let focused = null; // the text article the a/e/r keys act on

  const texts = () => Array.from(document.querySelectorAll("article.text"));
  const within = (root, key) => root && root.querySelector(`[data-key="${key}"]`);
  const typing = (el) => el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);

  const focusText = (article) => {
    if (!article) return;
    focused = article;
    article.focus();
  };

  const submit = (form) => {
    if (form && form.tagName === "FORM") form.requestSubmit();
  };

  const follow = (link) => {
    if (link && link.href) window.location.assign(link.href);
  };

  document.addEventListener("DOMContentLoaded", () => {
    // Start on the first text that still needs a decision.
    focusText(document.querySelector("article.text.pending, article.text.needs_manual"));
  });

  document.addEventListener("keydown", (event) => {
    const target = event.target;
    if (typing(target)) {
      if (event.key === "Escape") target.blur();
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) submit(target.form);
      return;
    }
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    let handled = true;
    switch (event.key) {
      case "j": follow(document.querySelector('[data-key="skip"]')); break;
      case "k": follow(document.querySelector('[data-key="prev"]')); break;
      case "1": case "2": case "3": focusText(texts()[Number(event.key) - 1]); break;
      case "a": submit(within(focused, "approve")); break;
      case "A": submit(document.querySelector('[data-key="approve-item"]')); break;
      case "e": {
        const edit = within(focused, "edit");
        if (edit) { edit.open = true; edit.querySelector("textarea")?.focus(); }
        break;
      }
      case "r": within(focused, "reason")?.focus(); break;
      case "f": {
        const fix = document.querySelector('[data-key="fix"]');
        if (fix) { fix.open = true; fix.querySelector("select")?.focus(); }
        break;
      }
      case "?": {
        const keys = document.getElementById("keys");
        if (keys) keys.hidden = !keys.hidden;
        break;
      }
      default: handled = false;
    }
    if (handled) event.preventDefault();
  });

  document.addEventListener("focusin", (event) => {
    const article = event.target.closest?.("article.text");
    if (article) focused = article;
  });
})();
