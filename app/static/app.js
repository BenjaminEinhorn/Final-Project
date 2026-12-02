/* Visit Ready — client JS (no inline scripts: CSP stays strict) */
(function () {
  "use strict";

  var csrf = document.querySelector('meta[name="csrf-token"]');
  var CSRF = csrf ? csrf.getAttribute("content") : "";

  function jsonHeaders() {
    return { "Content-Type": "application/json", "X-CSRF-Token": CSRF };
  }

  var patientSelect = document.getElementById("patient-select");
  if (patientSelect) {
    patientSelect.addEventListener("change", function () {
      patientSelect.form.requestSubmit();
    });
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
      dzName.textContent = f ? f.name + " (" + (f.size / 1024).toFixed(1) + " KB)" : "PDF · JPG · PNG · CSV";
    });
  }

  /* ---------------- chat ---------------- */
  document.querySelectorAll("form[data-endpoint]").forEach(function (chatForm) {
    var input = chatForm.querySelector("input[type=text]");
    var log = chatForm.parentElement.querySelector("[data-answer-log]");
    var send = chatForm.querySelector("button[type=submit]");
    var sendLabel = send.textContent;

    function bubble(role, text, citations) {
      var wrap = el("div", role === "user" ? "flex justify-end" : "flex justify-start");
      var inner = el("div", role === "user"
        ? "max-w-[80%] bg-teal-600 text-white rounded-2xl rounded-br-sm px-4 py-3 text-sm shadow-sm"
        : "max-w-[90%] bg-white border border-slate-200 rounded-2xl rounded-bl-sm px-4 py-3 text-sm text-slate-700 shadow-sm");
      inner.innerHTML = mdLight(text);
      if (citations && citations.length) {
        var row = el("div", "flex flex-wrap gap-2 mt-2.5");
        citations.forEach(function (c, index) {
          var label = "[" + (index + 1) + "] " + c.title + (c.source ? " · " + c.source : "");
          var a = el("a", "rounded-full bg-teal-50 text-teal-700 text-xs font-medium px-2.5 py-1 hover:bg-teal-100", c.excerpt ? "Open record" : label);
          a.href = "/records/" + c.id + "/review";
          a.target = "_blank";
          a.rel = "noopener";
          if (c.excerpt) {
            var details = el("details", "w-full rounded-lg border border-slate-200 px-3 py-2 text-xs");
            details.appendChild(el("summary", "cursor-pointer text-teal-700 font-medium", label));
            details.appendChild(el("p", "whitespace-pre-wrap my-2", c.excerpt));
            details.appendChild(a);
            row.appendChild(details);
          } else {
            row.appendChild(a);
          }
        });
        inner.appendChild(row);
      }
      wrap.appendChild(inner);
      return wrap;
    }

    chatForm.addEventListener("submit", function (e) {
      e.preventDefault();
      var msg = input.value.trim();
      if (!msg || send.disabled) return;
      log.appendChild(bubble("user", msg));
      input.value = "";
      send.disabled = true;
      send.textContent = send.dataset.pendingLabel || "Asking…";
      var wait = bubble("assistant", "Thinking… (grounded in your records)");
      log.appendChild(wait);
      log.scrollTop = log.scrollHeight;

      fetch(chatForm.dataset.endpoint, {
        method: "POST",
        headers: jsonHeaders(),
        body: JSON.stringify({ message: msg, patient_id: chatForm.dataset.patient }),
      })
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, d: d }; }); })
        .then(function (res) {
          wait.remove();
          if (!res.ok) {
            if (!input.value) input.value = msg;
            log.appendChild(bubble("assistant", "Something went wrong: " + (res.d.detail || res.d.message || "error")));
            return;
          }
          log.appendChild(bubble("assistant", res.d.answer, res.d.citations));
          log.scrollTop = log.scrollHeight;
        })
        .catch(function () {
          wait.remove();
          if (!input.value) input.value = msg;
          log.appendChild(bubble("assistant", "The request failed. Your question is ready to retry."));
        })
        .finally(function () {
          send.disabled = false;
          send.textContent = sendLabel;
        });
    });
  });

  /* ---------------- explain (timeline + explain page) ---------------- */
  function runExplain(recordId, targetEl, loadingEl) {
    if (loadingEl) loadingEl.classList.remove("hidden");
    return fetch("/records/" + recordId + "/explain", {
      method: "POST",
      headers: jsonHeaders(),
    })
      .then(function (r) {
        if (!r.ok) throw new Error("Explanation request failed");
        return r.json();
      })
      .then(function (d) {
        if (loadingEl) loadingEl.classList.add("hidden");
        targetEl.innerHTML = mdLight(d.explanation || "No explanation returned.");
        if (d.coverage) {
          targetEl.appendChild(el("p", "mt-4 text-xs text-slate-500", d.coverage));
          var source = el("a", "text-xs font-medium text-teal-700 underline", "Preview source record");
          source.href = "/records/" + recordId + "/preview";
          targetEl.appendChild(source);
        }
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
      explainBtn.disabled = true;
      select.disabled = true;
      result.classList.remove("hidden");
      body.textContent = "";
      loading.classList.remove("hidden");
      runExplain(id, body, loading).finally(function () {
        select.disabled = false;
        explainBtn.disabled = false;
      });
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

  /* forms that ask before submitting (e.g. delete). The CSP blocks inline onsubmit handlers. */
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      if (!window.confirm(form.dataset.confirm)) e.preventDefault();
    });
  });

  /* emergency card: print button */
  document.querySelectorAll("#print-card").forEach(function (btn) {
    btn.addEventListener("click", function () { window.print(); });
  });

  var shareQr = document.getElementById("share-emergency-qr");
  if (shareQr && navigator.share && navigator.canShare) {
    var downloadQr = document.getElementById("download-emergency-qr");
    var shareStatus = document.getElementById("emergency-share-status");
    fetch(downloadQr.href)
      .then(function (response) {
        if (!response.ok) throw new Error("QR image unavailable");
        return response.blob();
      })
      .then(function (blob) {
        var file = new File([blob], downloadQr.download, { type: "image/png" });
        var shareData = { files: [file], title: "Emergency card QR" };
        if (!navigator.canShare(shareData)) return;
        shareQr.hidden = false;
        shareQr.addEventListener("click", function () {
          shareStatus.textContent = "";
          navigator.share(shareData).catch(function (error) {
            if (error.name !== "AbortError") {
              shareStatus.textContent = "Download the QR image and attach it to your email.";
            }
          });
        });
      })
      .catch(function () { shareQr.hidden = true; });
  }
})();
