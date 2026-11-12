/* Visit Ready — client JS (no inline scripts: CSP stays strict) */
(function () {
  "use strict";

  var csrf = document.querySelector('meta[name="csrf-token"]');
  var CSRF = csrf ? csrf.getAttribute("content") : "";

  function jsonHeaders() {
    return { "Content-Type": "application/json", "X-CSRF-Token": CSRF };
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  /* safe light markdown: escape HTML first, then format **bold** and *italic* */
  function mdLight(text) {
    var s = String(text)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\*([^*]+)\*/g, "<em>$1</em>")
      .replace(/\n/g, "<br>");
    return s;
  }

  /* ---------------- upload dropzone ---------------- */
  var dz = document.getElementById("dropzone");
  if (dz) {
    var input = dz.querySelector("input[type=file]");
    var dzName = document.getElementById("dz-name");
    ["dragenter", "dragover"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.add("bg-teal-100"); });
    });
    ["dragleave", "drop"].forEach(function (ev) {
      dz.addEventListener(ev, function (e) { e.preventDefault(); dz.classList.remove("bg-teal-100"); });
    });
    input.addEventListener("change", function () {
      var f = input.files[0];
      dzName.textContent = f ? f.name + " (" + (f.size / 1024).toFixed(1) + " KB)" : "PDF · JPG · PNG";
    });
  }

  /* ---------------- chat ---------------- */
  var chatForm = document.getElementById("chat-form");
  if (chatForm) {
    var input = document.getElementById("chat-input");
    var log = document.getElementById("chat-log");
    var empty = document.getElementById("chat-empty");
    var send = document.getElementById("chat-send");

    function bubble(role, text, citations) {
      var wrap = el("div", role === "user" ? "flex justify-end" : "flex justify-start");
      var inner = el("div", role === "user"
        ? "max-w-[80%] bg-teal-600 text-white rounded-2xl rounded-br-sm px-4 py-3 text-sm shadow-sm"
        : "max-w-[90%] bg-white border border-slate-200 rounded-2xl rounded-bl-sm px-4 py-3 text-sm text-slate-700 shadow-sm");
      inner.innerHTML = mdLight(text);
      if (citations && citations.length) {
        var row = el("div", "flex flex-wrap gap-2 mt-2.5");
        citations.forEach(function (c) {
          var a = el("a", "rounded-full bg-teal-50 text-teal-700 text-xs font-medium px-2.5 py-1 hover:bg-teal-100", c.title);
          a.href = "/records/" + c.id + "/review";
          a.target = "_blank";
          row.appendChild(a);
        });
        inner.appendChild(row);
      }
      wrap.appendChild(inner);
      return wrap;
    }

    chatForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var msg = input.value.trim();
      if (!msg) return;
      if (empty) empty.remove();
      log.appendChild(bubble("user", msg));
      input.value = "";
      send.disabled = true;
      var wait = bubble("assistant", "Thinking… (grounded in your records)");
      log.appendChild(wait);
      log.scrollTop = log.scrollHeight;

      fetch("/api/chat", {
        method: "POST",
        headers: jsonHeaders(),
        body: JSON.stringify({ message: msg }),
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          wait.remove();
          if (!res.ok) {
            log.appendChild(bubble("assistant", "Something went wrong: " + (res.d.detail || res.d.message || "error")));
            return;
          }
          log.appendChild(bubble("assistant", res.d.answer, res.d.citations));
          log.scrollTop = log.scrollHeight;
        })
        .catch(function () {
          wait.remove();
          log.appendChild(bubble("assistant", "Network error — is the server reachable?"));
        })
        .finally(function () { send.disabled = false; });
    });
  }

  /* ---------------- explain (timeline + explain page) ---------------- */
  function runExplain(recordId, targetEl, loadingEl) {
    if (loadingEl) loadingEl.classList.remove("hidden");
    fetch("/records/" + recordId + "/explain", {
      method: "POST",
      headers: jsonHeaders(),
    })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (loadingEl) loadingEl.classList.add("hidden");
        targetEl.innerHTML = mdLight(d.explanation || "No explanation returned.");
        targetEl.classList.remove("hidden");
      })
      .catch(function () {
        if (loadingEl) loadingEl.classList.add("hidden");
        targetEl.textContent = "Could not explain this record right now.";
        targetEl.classList.remove("hidden");
      });
  }

  document.querySelectorAll(".explain-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      var id = btn.getAttribute("data-id");
      var box = document.getElementById("explain-" + id);
      if (!box) return;
      if (box.classList.contains("hidden")) {
        box.textContent = "Reading the document…";
        box.classList.remove("hidden");
        runExplain(id, box, null);
      } else {
        box.classList.add("hidden");
      }
    });
  });

  var explainBtn = document.getElementById("explain-btn");
  if (explainBtn) {
    var select = document.getElementById("explain-record");
    var result = document.getElementById("explain-result");
    var body = document.getElementById("explain-body");
    var loading = document.getElementById("explain-loading");

    select.addEventListener("change", function () {
      explainBtn.disabled = !select.value;
    });
    explainBtn.addEventListener("click", function () {
      var id = select.value;
      if (!id) return;
      result.classList.remove("hidden");
      body.textContent = "";
      loading.classList.remove("hidden");
      runExplain(id, body, loading);
    });
  }

  /* ---------------- visit-prep brief ---------------- */
  var prepForm = document.getElementById("prep-form");
  if (prepForm) {
    var prepBtn = document.getElementById("prep-btn");
    var prepErr = document.getElementById("prep-error");
    var prepResult = document.getElementById("prep-result");
    var prepLoading = document.getElementById("prep-loading");
    var prepSheet = document.getElementById("prep-sheet");

    prepForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var provider = document.getElementById("prep-provider").value;
      var reason = document.getElementById("prep-reason").value.trim();
      prepErr.classList.add("hidden");
      if (!provider || !reason) {
        prepErr.textContent = "Pick a provider type and add a reason for the visit.";
        prepErr.classList.remove("hidden");
        return;
      }
      prepBtn.disabled = true;
      prepResult.classList.remove("hidden");
      prepLoading.classList.remove("hidden");
      prepSheet.classList.add("hidden");

      fetch("/api/visit-prep", {
        method: "POST",
        headers: jsonHeaders(),
        body: JSON.stringify({ provider_type: provider, reason: reason }),
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          prepLoading.classList.add("hidden");
          if (!res.ok) {
            prepErr.textContent = res.d.detail || "Could not generate the brief.";
            prepErr.classList.remove("hidden");
            prepResult.classList.add("hidden");
            return;
          }
          document.getElementById("prep-title").textContent = provider + " — " + reason;
          document.getElementById("prep-date").textContent = "Prepared " + new Date().toLocaleDateString();
          document.getElementById("prep-body").innerHTML = mdLight(res.d.brief);
          document.getElementById("prep-disclaimer").textContent = res.d.disclaimer;
          var list = document.getElementById("prep-sources");
          list.innerHTML = "";
          (res.d.sources || []).forEach(function (s) {
            var li = el("li", s.cited ? "" : "text-slate-400");
            li.appendChild(el("span", "font-semibold text-slate-700", "[" + s.n + "] "));
            var a = el("a", "hover:text-teal-700 underline-offset-2 hover:underline", s.title);
            a.href = "/records/" + s.id + "/file";
            a.target = "_blank";
            li.appendChild(a);
            li.appendChild(document.createTextNode(
              " · " + (s.type || "record") + " · " + (s.date || "date unknown") + (s.cited ? "" : " (not cited)")));
            list.appendChild(li);
          });
          prepSheet.classList.remove("hidden");
        })
        .catch(function () {
          prepLoading.classList.add("hidden");
          prepErr.textContent = "Network error — is the server reachable?";
          prepErr.classList.remove("hidden");
        })
        .finally(function () { prepBtn.disabled = false; });
    });

    var prepPrint = document.getElementById("prep-print");
    if (prepPrint) prepPrint.addEventListener("click", function () { window.print(); });
  }

  /* emergency card: print button */
  document.querySelectorAll("#print-card").forEach(function (btn) {
    btn.addEventListener("click", function () { window.print(); });
  });
})();
