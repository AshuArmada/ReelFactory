/* ===========================================================================
   Reel Factory — the two bits of interaction the UI needs.

   1. wizard()  turns a long <form> into one-question-per-screen steps.
   2. tabs()    turns a settings form's sections into tabs.

   Both are progressive enhancements: with JS off, every step / panel is
   simply visible and the form posts exactly the same fields. Nothing here
   stores state on the server — a wizard is still ONE form and ONE submit,
   so a half-finished product can never be written to disk.
   ======================================================================== */
(function () {
  "use strict";

  window.ReelNav = {
    land: function (target, options) {
      if (!target) return;
      var opts = options || {};
      var focusTarget = opts.focusTarget || (opts.focusSelector && target.querySelector(opts.focusSelector)) || target;
      if (focusTarget && typeof focusTarget.focus === "function") {
        if (!focusTarget.hasAttribute("tabindex") && !/^(A|BUTTON|INPUT|SELECT|TEXTAREA)$/.test(focusTarget.tagName)) {
          focusTarget.setAttribute("tabindex", "-1");
        }
        focusTarget.focus({ preventScroll: true });
      }
      var anchorEl = opts.anchor || target;
      var top = anchorEl.getBoundingClientRect().top + window.scrollY - 90;
      var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      window.scrollTo({ top: top < 0 ? 0 : top, behavior: reduced ? "auto" : "smooth" });
    }
  };

  /* ------------------------------------------------------------- wizard -- */

  function wizard(form) {
    var steps = Array.prototype.filter.call(form.children, function (el) {
      return el.classList.contains("step");
    });
    if (steps.length < 2) return;

    var stepper = form.querySelector(".stepper");
    var items = stepper ? Array.prototype.slice.call(stepper.children) : [];
    var buttons = items.map(function (li) { return li.querySelector(".step-btn"); });

    var freeNav = form.hasAttribute("data-free-nav");
    var start = parseInt(form.getAttribute("data-start-step"), 10) || 0;
    var current = Math.min(Math.max(start, 0), steps.length - 1);
    var furthest = freeNav ? steps.length - 1 : current;

    form.classList.add("is-wizard");
    var stepInput = form.querySelector('input[name="_ui_step"]');
    if (!stepInput) {
      stepInput = document.createElement("input");
      stepInput.type = "hidden";
      stepInput.name = "_ui_step";
      form.appendChild(stepInput);
    }

    function paint() {
      stepInput.value = current;
      steps.forEach(function (step, i) { step.hidden = i !== current; });
      items.forEach(function (li, i) {
        li.dataset.state = i === current ? "current" : i < current ? "done" : "todo";
        var btn = buttons[i];
        if (!btn) return;
        btn.disabled = i > furthest;
        if (i === current) btn.setAttribute("aria-current", "step");
        else btn.removeAttribute("aria-current");
      });
      form.dispatchEvent(new CustomEvent("wizard:step", { detail: { index: current, last: current === steps.length - 1 } }));
    }

    function go(next, viaUser) {
      if (next < 0 || next >= steps.length) return;
      current = next;
      if (current > furthest) furthest = current;
      paint();
      if (viaUser) {
        var heading = steps[current].querySelector("h2, h3");
        window.ReelNav.land(steps[current], { focusTarget: heading, anchor: form });
      }
    }

    function stepIsValid(index) {
      var fields = steps[index].querySelectorAll("input, select, textarea");
      for (var i = 0; i < fields.length; i++) {
        if (!fields[i].checkValidity()) {
          if (index !== current) go(index, true);
          for (var parent = fields[i].parentElement; parent; parent = parent.parentElement) {
            if (parent.tagName === "DETAILS") parent.open = true;
          }
          fields[i].reportValidity();
          return false;
        }
      }
      return true;
    }

    form.addEventListener("click", function (ev) {
      var next = ev.target.closest("[data-wizard-next]");
      var back = ev.target.closest("[data-wizard-back]");
      var jump = ev.target.closest(".step-btn");
      if (next) { ev.preventDefault(); if (stepIsValid(current)) go(current + 1, true); }
      else if (back) { ev.preventDefault(); go(current - 1, true); }
      else if (jump) { ev.preventDefault(); go(items.indexOf(jump.parentNode), true); }
    });

    form.addEventListener("submit", function (ev) {
      if (ev.submitter && ev.submitter.formNoValidate) return;
      for (var i = 0; i < steps.length; i++) {
        if (!stepIsValid(i)) { ev.preventDefault(); return; }
      }
    });

    paint();
  }

  /* --------------------------------------------------------------- tabs -- */

  function tabs(root) {
    if (root.classList.contains("is-tabbed")) return;
    var list = root.querySelector(".tabs");
    var panels = Array.prototype.slice.call(root.querySelectorAll(".tab-panel"));
    if (!list || panels.length < 2) return;
    var btns = Array.prototype.slice.call(list.querySelectorAll("button"));

    root.classList.add("is-tabbed");
    var tabInput = root.querySelector('input[name="_ui_tab"]');
    if (!tabInput) {
      tabInput = document.createElement("input");
      tabInput.type = "hidden";
      tabInput.name = "_ui_tab";
      root.appendChild(tabInput);
    }

    function select(index) {
      tabInput.value = index;
      panels.forEach(function (p, i) { p.hidden = i !== index; });
      btns.forEach(function (b, i) {
        b.setAttribute("aria-selected", String(i === index));
        b.tabIndex = i === index ? 0 : -1;
      });
    }

    list.addEventListener("click", function (ev) {
      var btn = ev.target.closest("button");
      if (btn) { ev.preventDefault(); select(btns.indexOf(btn)); }
    });
    list.addEventListener("keydown", function (ev) {
      var index = btns.indexOf(ev.target);
      if (index < 0) return;
      var next = ev.key === "ArrowRight" ? (index + 1) % btns.length
        : ev.key === "ArrowLeft" ? (index + btns.length - 1) % btns.length
        : ev.key === "Home" ? 0 : ev.key === "End" ? btns.length - 1 : -1;
      if (next < 0) return;
      ev.preventDefault(); select(next); btns[next].focus();
    });

    root.addEventListener("invalid", function (ev) {
      for (var parent = ev.target.parentElement; parent; parent = parent.parentElement) {
        if (parent.tagName === "DETAILS") parent.open = true;
      }
      var panel = ev.target.closest(".tab-panel");
      if (panel) select(panels.indexOf(panel));
    }, true);

    select(Math.min(Math.max(parseInt(root.getAttribute("data-start-tab"), 10) || 0, 0), panels.length - 1));
  }

  /* ------------------------------------------------------- photo order -- */

  function photoOrder(grid) {
    if (grid.classList.contains("is-sortable")) return;
    var tiles = function () {
      return Array.prototype.slice.call(grid.querySelectorAll("[data-photo-tile]"));
    };

    function renumber() {
      tiles().forEach(function (tile, i) {
        var input = tile.querySelector(".pos-input");
        if (input) input.value = i + 1;
      });
    }

    function move(tile, delta) {
      var list = tiles();
      var at = list.indexOf(tile);
      var to = at + delta;
      if (at < 0 || to < 0 || to >= list.length) return;
      if (delta < 0) grid.insertBefore(tile, list[to]);
      else grid.insertBefore(list[to], tile);
      renumber();
    }

    grid.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-move]");
      if (!btn) return;
      ev.preventDefault();
      move(btn.closest("[data-photo-tile]"), btn.getAttribute("data-move") === "up" ? -1 : 1);
      btn.focus();
    });

    grid.addEventListener("change", function (ev) {
      if (!ev.target.classList.contains("pos-input")) return;
      var moved = ev.target.closest("[data-photo-tile]");
      var wanted = parseInt(ev.target.value, 10);
      var list = tiles();
      if (!moved || isNaN(wanted)) { renumber(); return; }
      var index = Math.min(Math.max(wanted, 1), list.length) - 1;
      var others = list.filter(function (t) { return t !== moved; });
      grid.insertBefore(moved, others[index] || null);
      renumber();
    });

    var dragging = null;
    grid.addEventListener("dragstart", function (ev) {
      dragging = ev.target.closest("[data-photo-tile]");
      if (!dragging) return;
      dragging.classList.add("dragging");
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = "move";
        try { ev.dataTransfer.setData("text/plain", ""); } catch (e) {}
      }
    });
    grid.addEventListener("dragover", function (ev) {
      if (!dragging) return;
      ev.preventDefault();
      var over = ev.target.closest("[data-photo-tile]");
      if (!over || over === dragging) return;
      var list = tiles();
      var after = list.indexOf(over) > list.indexOf(dragging);
      grid.insertBefore(dragging, after ? over.nextSibling : over);
    });
    grid.addEventListener("drop", function (ev) { ev.preventDefault(); });
    grid.addEventListener("dragend", function () {
      if (!dragging) return;
      dragging.classList.remove("dragging");
      dragging = null;
      renumber();
    });

    grid.classList.add("is-sortable");
    renumber();
  }

  /* ------------------------------------------------------ pending forms -- */

  function bindProductPhotoDrop(editor) {
    var photoGrid = editor.querySelector("#photo-grid");
    var photoInput = editor.querySelector('input[type="file"][name="photos"]');
    if (!photoGrid || !photoInput || photoGrid.dataset.dropBound === "1") return;
    photoGrid.dataset.dropBound = "1";
    photoGrid.addEventListener("dragover", function (event) {
      if (event.dataTransfer && Array.from(event.dataTransfer.types).includes("Files")) {
        event.preventDefault();
        photoGrid.classList.add("dropzone-active");
      }
    });
    photoGrid.addEventListener("dragleave", function () { photoGrid.classList.remove("dropzone-active"); });
    photoGrid.addEventListener("drop", function (event) {
      if (!event.dataTransfer || !event.dataTransfer.files.length) return;
      event.preventDefault();
      photoGrid.classList.remove("dropzone-active");
      photoInput.files = event.dataTransfer.files;
      photoInput.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  function pendingForms() {
    var editor = document.querySelector("form.wizard");

    if (editor) {
      if (window.ReelGuard) window.ReelGuard.track(editor);
      var slugField = editor.querySelector('[name="slug"]');
      if (editor.id !== "build-form") {
        var productKey = (slugField && slugField.value) || location.pathname.split("/").filter(Boolean).pop() || "new-product";
        var draftKey = "reel-factory:product-draft:" + productKey;
        editor.dataset.draftKey = draftKey;
        if (document.querySelector("[data-draft-saved]")) {
          try { localStorage.removeItem(draftKey); } catch (_) {}
        }
        var draftBanner = document.createElement("div");
        draftBanner.className = "notice";
        draftBanner.hidden = true;
        draftBanner.setAttribute("role", "status");
        draftBanner.innerHTML = '<div class="notice-body"><strong>Unsaved local draft found.</strong> <button type="button" class="button small" data-restore-product-draft>Restore draft</button> <button type="button" class="button small ghost" data-dismiss-product-draft>Dismiss</button></div>';
        editor.insertBefore(draftBanner, editor.firstChild);
        try { if (localStorage.getItem(draftKey)) draftBanner.hidden = false; } catch (_) {}
        draftBanner.querySelector("[data-restore-product-draft]").addEventListener("click", function () {
          try {
            var saved = JSON.parse(localStorage.getItem(draftKey) || "[]");
            saved.forEach(function (entry) {
              var field = editor.querySelector('[name="' + CSS.escape(entry.name) + '"]');
              if (!field || field.type === "file") return;
              if (field.type === "checkbox" || field.type === "radio") field.checked = entry.checked;
              else field.value = entry.value;
            });
            draftBanner.hidden = true;
            if (window.ReelGuard) window.ReelGuard.markDirty(editor);
            editor.dispatchEvent(new Event("input", { bubbles: true }));
          } catch (_) {}
        });
        draftBanner.querySelector("[data-dismiss-product-draft]").addEventListener("click", function () {
          draftBanner.hidden = true;
          try { localStorage.removeItem(draftKey); } catch (_) {}
        });
        var draftTimer = 0;
        function saveDraft(event) {
          if (!event.isTrusted) return;
          clearTimeout(draftTimer);
          draftTimer = setTimeout(function () {
            try {
              var data = Array.from(editor.querySelectorAll("input,select,textarea"))
                .filter(function (field) { return field.name && field.type !== "file" && field.name !== "_csrf_token"; })
                .map(function (field) { return { name: field.name, value: field.value, checked: field.checked }; });
              localStorage.setItem(draftKey, JSON.stringify(data));
            } catch (_) {}
          }, 350);
        }
        editor.addEventListener("input", saveDraft);
        editor.addEventListener("change", saveDraft);
      }

      var nameField = editor.querySelector('[name="name_en"]');
      if (slugField && nameField && slugField.value === "") {
        nameField.addEventListener("input", function () {
          if (slugField.dataset.userEdited !== "true") {
            slugField.value = nameField.value.toLowerCase().normalize("NFKD")
              .replace(/[\u0300-\u036f]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
          }
        });
      }
      if (slugField) slugField.addEventListener("input", function () { slugField.dataset.userEdited = "true"; });
      bindProductPhotoDrop(editor);
    }

    if (window.ReelGuard) {
      var brandForm = document.querySelector("form.settings-layout");
      if (brandForm) window.ReelGuard.track(brandForm);
      var stockForm = document.getElementById("stock-results-form");
      if (stockForm) window.ReelGuard.track(stockForm);
      var growthCompose = document.querySelector("#publish form.growth-compose");
      if (growthCompose) window.ReelGuard.track(growthCompose);
      var importConfirm = document.getElementById("import-confirm-form");
      if (importConfirm) window.ReelGuard.track(importConfirm);
    }

    document.addEventListener("submit", function (ev) {
      if (ev.defaultPrevented) return;
      var button = ev.submitter;
      if (!button || !button.hasAttribute("data-pending-label")) return;

      var panel = button.closest(".photo-analysis-panel");
      var guard = panel ? panel.querySelector(".analysis-guard") : null;
      var dirty = editor && window.ReelGuard && window.ReelGuard.isDirty(editor);
      if (dirty) {
        ev.preventDefault();
        if (guard) {
          guard.hidden = false;
          guard.focus();
        }
        return;
      }

      window.setTimeout(function () {
        var label = button.querySelector(".btn-label");
        var status = panel ? panel.querySelector(".analysis-pending") : null;
        var statusCopy = status ? status.querySelector(".pending-copy") : null;
        button.disabled = true;
        button.setAttribute("aria-busy", "true");
        if (label) label.textContent = button.getAttribute("data-pending-label");
        if (statusCopy) {
          statusCopy.textContent = button.getAttribute("data-pending-message") || "Working…";
        }
        if (status) status.hidden = false;
      }, 0);
    });
  }

  /* -------------------------------------------------------------- boot --- */

  function photoIssues() {
    if (typeof HTMLDialogElement === "undefined" || !HTMLDialogElement.prototype.showModal) return;
    document.querySelectorAll("[data-photo-issues]").forEach(function (details) {
      var content = details.querySelector("[data-photo-issues-content]");
      if (!content) return;
      var dialog = document.createElement("dialog");
      dialog.className = "photo-issues-dialog";
      dialog.setAttribute("aria-labelledby", content.querySelector("h3").id);
      var open = document.createElement("button");
      open.type = "button";
      open.className = "button small photo-issues-trigger";
      open.innerHTML = details.querySelector("summary").innerHTML;
      open.setAttribute("aria-haspopup", "dialog");
      var close = document.createElement("button");
      close.type = "button";
      close.className = "button photo-issues-close";
      close.textContent = "Close";
      close.autofocus = true;
      dialog.append(close, content);
      document.body.appendChild(dialog);
      details.replaceWith(open);
      open.addEventListener("click", function () {
        dialog.showModal();
        document.documentElement.classList.add("photo-issues-open");
      });
      close.addEventListener("click", function () { dialog.close(); });
      var outside = function (event) {
        var bounds = dialog.getBoundingClientRect();
        return event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom;
      };
      var startedOutside = false;
      dialog.addEventListener("pointerdown", function (event) { startedOutside = outside(event); });
      dialog.addEventListener("click", function (event) {
        if (startedOutside && outside(event)) dialog.close();
      });
      dialog.addEventListener("close", function () {
        document.documentElement.classList.remove("photo-issues-open");
        open.focus();
      });
    });
  }

  function collectionPicker() {
    var form = document.getElementById("collection-form");
    if (!form) return;
    var choices = Array.from(document.querySelectorAll('input[form="collection-form"][name="products"]:not(:disabled)'));
    var selectAll = document.getElementById("collection-select-all");
    var count = document.getElementById("collection-count");
    var submit = form.querySelector('button[type="submit"]');
    document.getElementById("collection-select-all-label").hidden = false;
    function update() {
      var selected = choices.filter(function (choice) { return choice.checked; }).length;
      count.textContent = selected === 0 ? "Select 2 or more products below."
        : selected === 1 ? "1 selected. Pick one more."
        : selected + " products selected";
      submit.disabled = selected < 2;
      selectAll.disabled = choices.length === 0;
      selectAll.checked = choices.length > 0 && selected === choices.length;
      selectAll.indeterminate = selected > 0 && selected < choices.length;
    }
    choices.forEach(function (choice) { choice.addEventListener("change", update); });
    selectAll.addEventListener("change", function () {
      choices.forEach(function (choice) { choice.checked = selectAll.checked; });
      update();
    });
    window.addEventListener("pageshow", update);
    update();
  }

  function rewriteWriter() {
    var form = document.getElementById("build-form");
    if (!form) return;
    form.addEventListener("change", function (event) {
      var target = event.target;
      if (target && target.id === "rewrite-writer") {
        form.querySelectorAll('input[name="script"]').forEach(function (radio) {
          radio.checked = radio.value === target.value;
        });
        target.setCustomValidity("");
      } else if (target && target.name === "script" && target.checked) {
        var select = document.getElementById("rewrite-writer");
        if (select) {
          select.value = target.value;
          select.setCustomValidity("");
        }
      }
    });
    form.addEventListener("submit", function (event) {
      var select = document.getElementById("rewrite-writer");
      if (!select) return;
      var button = event.submitter;
      var action = button && button.getAttribute("formaction");
      var instructions = form.querySelector('[name="steer"]');
      if (action && /\/script(?:\/variants)?$/.test(action) && select.value === "template"
          && instructions && instructions.value.trim()) {
        event.preventDefault();
        select.setCustomValidity("Choose Gemini, Inception or Local model to follow your rewrite instructions.");
        select.reportValidity();
        select.focus();
        select.setCustomValidity("");
      }
    });
  }

  rewriteWriter();
  collectionPicker();
  photoIssues();
  pendingForms();
  document.querySelectorAll("form.wizard").forEach(wizard);
  document.querySelectorAll(".tabbed").forEach(tabs);
  document.querySelectorAll("#photo-grid").forEach(photoOrder);

  document.addEventListener("reel:swapped", function () {
    document.querySelectorAll(".tabbed").forEach(tabs);
    document.querySelectorAll("#photo-grid").forEach(photoOrder);
    photoIssues();
    var editor = document.querySelector("form.wizard");
    if (editor) bindProductPhotoDrop(editor);
    if (window.ReelGuard) {
      var stockForm = document.getElementById("stock-results-form");
      if (stockForm && !window.ReelGuard.isDirty(stockForm)) window.ReelGuard.track(stockForm);
      var growthCompose = document.querySelector("#publish form.growth-compose");
      if (growthCompose && !window.ReelGuard.isDirty(growthCompose)) window.ReelGuard.track(growthCompose);
    }
  });
})();
