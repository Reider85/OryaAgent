(function () {
  "use strict";

  const REPO = "Reider85/OryaAgent";
  const CACHE_KEY = "orya-star-count";
  const CACHE_TTL_MS = 10 * 60 * 1000;

  function formatCount(value) {
    if (value >= 1000) {
      return (value / 1000).toFixed(value >= 10000 ? 0 : 1).replace(/\.0$/, "") + "k";
    }
    return String(value);
  }

  function renderStarCount(count) {
    if (typeof count !== "number" || !isFinite(count) || count < 0) return;
    document.querySelectorAll("[data-star-count]").forEach(function (node) {
      node.textContent = formatCount(count) + " stars";
      node.hidden = false;
    });
  }

  function readCache() {
    try {
      const raw = localStorage.getItem(CACHE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed.count !== "number") return null;
      if (Date.now() - parsed.at > CACHE_TTL_MS) return null;
      return parsed.count;
    } catch (_err) {
      return null;
    }
  }

  function writeCache(count) {
    try {
      localStorage.setItem(CACHE_KEY, JSON.stringify({ count: count, at: Date.now() }));
    } catch (_err) {
      /* storage disabled — ignore */
    }
  }

  function loadStarCount() {
    const cached = readCache();
    if (cached !== null) {
      renderStarCount(cached);
      return;
    }

    if (typeof fetch !== "function") return;
    fetch("https://api.github.com/repos/" + REPO, {
      headers: { Accept: "application/vnd.github+json" },
    })
      .then(function (response) {
        if (!response.ok) throw new Error("GitHub API " + response.status);
        return response.json();
      })
      .then(function (data) {
        if (data && typeof data.stargazers_count === "number") {
          renderStarCount(data.stargazers_count);
          writeCache(data.stargazers_count);
        }
      })
      .catch(function () {
        /* rate limited or offline — the shields.io badge stays as fallback */
      });
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function (resolve, reject) {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand("copy") ? resolve() : reject(new Error("copy failed"));
      } catch (err) {
        reject(err);
      } finally {
        document.body.removeChild(area);
      }
    });
  }

  function setupCopyButtons() {
    document.querySelectorAll("[data-copy-target]").forEach(function (button) {
      button.addEventListener("click", function () {
        const target = document.getElementById(button.getAttribute("data-copy-target"));
        if (!target) return;
        copyText(target.textContent || "")
          .then(function () {
            const original = button.textContent;
            button.textContent = "Copied";
            button.classList.add("copied");
            window.setTimeout(function () {
              button.textContent = original;
              button.classList.remove("copied");
            }, 1600);
          })
          .catch(function () {
            button.textContent = "Copy failed";
            window.setTimeout(function () {
              button.textContent = "Copy";
            }, 1600);
          });
      });
    });
  }

  loadStarCount();
  setupCopyButtons();
})();
