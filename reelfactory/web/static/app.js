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

  /* ------------------------------------------------------------- wizard -- */

  function wizard(form) {
    var steps = Array.prototype.filter.call(form.children, function (el) {
      return el.classList.contains("step");
    });
    if (steps.length < 2) return;

    var stepper = form.querySelector(".stepper");
    var items = stepper ? Array.prototype.slice.call(stepper.children) : [];
    var buttons = items.map(function (li) { return li.querySelector(".step-btn"); });

    // When editing something that already exists, every step is reachable at
    // once (it behaves like tabs). When creating, you unlock as you go.
    var freeNav = form.hasAttribute("data-free-nav");
    // A page that comes back from the server mid-flow (a freshly written
    // script, say) says which step to open, so you land on the result rather
    // than at the top being asked the same questions again.
    var start = parseInt(form.getAttribute("data-start-step"), 10) || 0;
    var current = Math.min(Math.max(start, 0), steps.length - 1);
    var furthest = freeNav ? steps.length - 1 : current;

    form.classList.add("is-wizard");
    var stepInput = document.createElement('input');
    stepInput.type = 'hidden'; stepInput.name = '_ui_step'; form.appendChild(stepInput);

    function paint() {
      stepInput.value = current;
      steps.forEach(function (step, i) { step.hidden = i !== current; });
      items.forEach(function (li, i) {
        // "done" means behind you, not merely reachable -- so free navigation
        // doesn't tick steps you have never actually looked at.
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
        if (heading) {
          heading.setAttribute("tabindex", "-1");
          heading.focus({ preventScroll: true });
        }
        var top = form.getBoundingClientRect().top + window.scrollY - 90;
        window.scrollTo({ top: top < 0 ? 0 : top, behavior: "smooth" });
      }
    }

    /* Validate only what is on screen. Hidden fields can't be focused, so
       reporting on them would throw and trap the user with no visible error. */
    function stepIsValid(index) {
      var fields = steps[index].querySelectorAll("input, select, textarea");
      for (var i = 0; i < fields.length; i++) {
        if (!fields[i].checkValidity()) {
          if (index !== current) go(index, true);
          for (var parent = fields[i].parentElement; parent; parent = parent.parentElement) { if (parent.tagName === "DETAILS") parent.open = true; }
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

    // The form is novalidate so hidden steps never block the submit; instead
    // we check each step ourselves and jump to the first one with a problem.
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
    var list = root.querySelector(".tabs");
    var panels = Array.prototype.slice.call(root.querySelectorAll(".tab-panel"));
    if (!list || panels.length < 2) return;
    var btns = Array.prototype.slice.call(list.querySelectorAll("button"));

    root.classList.add("is-tabbed");
    var tabInput = document.createElement('input');
    tabInput.type = 'hidden'; tabInput.name = '_ui_tab'; root.appendChild(tabInput);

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
      var next = ev.key === 'ArrowRight' ? (index + 1) % btns.length
        : ev.key === 'ArrowLeft' ? (index + btns.length - 1) % btns.length
        : ev.key === 'Home' ? 0 : ev.key === 'End' ? btns.length - 1 : -1;
      if (next < 0) return;
      ev.preventDefault(); select(next); btns[next].focus();
    });

    // A field flagged invalid on submit may be sitting on a hidden panel.
    root.addEventListener("invalid", function (ev) {
      for (var parent = ev.target.parentElement; parent; parent = parent.parentElement) { if (parent.tagName === "DETAILS") parent.open = true; }
      var panel = ev.target.closest(".tab-panel");
      if (panel) select(panels.indexOf(panel));
    }, true);

    select(Math.min(Math.max(parseInt(root.getAttribute('data-start-tab'), 10) || 0, 0), panels.length - 1));
  }

  /* ------------------------------------------------------- photo order -- */

  /* Photos are used in order -- line 1 gets photo 1 -- so the order is a real
     editing decision, not presentation. The position <input> on each tile is
     the actual mechanism and is submitted as-is; dragging and the arrow
     buttons only write those numbers for you. That is why this can be a pure
     enhancement: with JS off you type 1, 2, 3 and press Save. */

  function photoOrder(grid) {
    var tiles = function () {
      return Array.prototype.slice.call(grid.querySelectorAll("[data-photo-tile]"));
    };

    // The numbers always describe the tiles' current on-screen order, so a
    // set of positions the user half-edited by hand can never survive a drag
    // and leave the two disagreeing.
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

    // Typing a number by hand still works with JS on: reorder to match it,
    // rather than letting the tiles and their numbers drift apart on screen.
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
      // Firefox ignores a drag that carries no data at all.
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = "move";
        try { ev.dataTransfer.setData("text/plain", ""); } catch (e) { /* IE-ism */ }
      }
    });
    grid.addEventListener("dragover", function (ev) {
      if (!dragging) return;
      ev.preventDefault();
      var over = ev.target.closest("[data-photo-tile]");
      if (!over || over === dragging) return;
      var list = tiles();
      // Insert before or after depending on which way we're travelling, so a
      // tile dragged rightwards lands past the tile it was dropped on.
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

  function pendingForms() {
    var editor = document.querySelector("form.wizard");
    var editorDirty = false;

    if (editor) {
      var slugField = editor.querySelector('[name="slug"]');
      // The build page owns a separate script draft with a restore control in
      // build-rail.js. Do not layer the product editor's banner or storage on it.
      if (editor.id !== 'build-form') {
        var productKey = (slugField && slugField.value || location.pathname.split('/').filter(Boolean).pop() || 'new-product');
        var draftKey = 'reel-factory:product-draft:' + productKey;
        var draftBanner = document.createElement('div'); draftBanner.className = 'notice'; draftBanner.hidden = true; draftBanner.setAttribute('role', 'status');
        draftBanner.innerHTML = '<div class="notice-body"><strong>Unsaved local draft found.</strong> <button type="button" class="button small" data-restore-product-draft>Restore draft</button> <button type="button" class="button small ghost" data-dismiss-product-draft>Dismiss</button></div>';
        editor.insertBefore(draftBanner, editor.firstChild);
        try { if (localStorage.getItem(draftKey)) draftBanner.hidden = false; } catch (_) {}
        draftBanner.querySelector('[data-restore-product-draft]').addEventListener('click', function () {
          try { var saved = JSON.parse(localStorage.getItem(draftKey) || '[]'); saved.forEach(function (entry) { var field = editor.querySelector('[name="' + CSS.escape(entry.name) + '"]'); if (!field || field.type === 'file') return; if (field.type === 'checkbox' || field.type === 'radio') field.checked = entry.checked; else field.value = entry.value; }); draftBanner.hidden = true; editor.dispatchEvent(new Event('input', {bubbles:true})); } catch (_) {}
        });
        draftBanner.querySelector('[data-dismiss-product-draft]').addEventListener('click', function () { draftBanner.hidden = true; try { localStorage.removeItem(draftKey); } catch (_) {} });
        var draftTimer = 0;
        function saveDraft(event) {
          if (!event.isTrusted) return;
          clearTimeout(draftTimer);
          draftTimer = setTimeout(function () { try { var data = Array.from(editor.querySelectorAll('input,select,textarea')).filter(function (field) { return field.name && field.type !== 'file' && field.name !== '_csrf_token'; }).map(function (field) { return {name:field.name,value:field.value,checked:field.checked}; }); localStorage.setItem(draftKey, JSON.stringify(data)); } catch (_) {} }, 350);
        }
        editor.addEventListener('input', saveDraft); editor.addEventListener('change', saveDraft);
        editor.addEventListener('submit', function () { try { localStorage.removeItem(draftKey); } catch (_) {} });
      }
      window.addEventListener('beforeunload', function (event) { if (editorDirty) { event.preventDefault(); event.returnValue = ''; } });
      var nameField = editor.querySelector('[name="name_en"]');
      if (slugField && nameField && slugField.value === '') nameField.addEventListener('input', function () { if (slugField.dataset.userEdited !== 'true') slugField.value = nameField.value.toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g,'').replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,''); });
      if (slugField) slugField.addEventListener('input', function () { slugField.dataset.userEdited = 'true'; });
      var photoGrid = editor.querySelector('#photo-grid'), photoInput = editor.querySelector('input[type="file"][name="photos"]');
      if (photoGrid && photoInput) { photoGrid.addEventListener('dragover', function (event) { if (event.dataTransfer && Array.from(event.dataTransfer.types).includes('Files')) { event.preventDefault(); photoGrid.classList.add('dropzone-active'); } }); photoGrid.addEventListener('dragleave', function () { photoGrid.classList.remove('dropzone-active'); }); photoGrid.addEventListener('drop', function (event) { if (!event.dataTransfer || !event.dataTransfer.files.length) return; event.preventDefault(); photoGrid.classList.remove('dropzone-active'); photoInput.files = event.dataTransfer.files; photoInput.dispatchEvent(new Event('change', {bubbles:true})); }); }

      function markDirty(ev) {
        // The editable Gemini summary sits visually inside the wizard but is
        // explicitly owned by another form. It must not count as an unsaved
        // product edit or its own Save button would block itself.
        if (!ev.target.form || ev.target.form === editor) editorDirty = true;
      }
      editor.addEventListener("input", markDirty);
      editor.addEventListener("change", markDirty);
      editor.addEventListener("dragend", function (ev) {
        if (ev.target.closest("[data-photo-tile]")) editorDirty = true;
      });
      editor.addEventListener("click", function (ev) {
        if (ev.target.closest("[data-move]")) editorDirty = true;
      });
    }

    document.addEventListener("submit", function (ev) {
      var button = ev.submitter;
      if (!button || !button.hasAttribute("data-pending-label")) return;

      var panel = button.closest(".photo-analysis-panel");
      var guard = panel ? panel.querySelector(".analysis-guard") : null;
      if (editorDirty) {
        ev.preventDefault();
        if (guard) {
          guard.hidden = false;
          guard.focus();
        }
        return;
      }

      // Let the submit event finish before disabling its submitter. This
      // keeps the helper safe for forms whose button value matters.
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

  // Native dialogs keep focus inside the popup and support Escape. The
  // original details element remains usable when JavaScript is unavailable.
  function photoIssues() {
    if (typeof HTMLDialogElement === 'undefined' || !HTMLDialogElement.prototype.showModal) return;
    document.querySelectorAll('[data-photo-issues]').forEach(function (details) {
      var content = details.querySelector('[data-photo-issues-content]');
      var dialog = document.createElement('dialog');
      dialog.className = 'photo-issues-dialog';
      dialog.setAttribute('aria-labelledby', content.querySelector('h3').id);
      var open = document.createElement('button');
      open.type = 'button';
      open.className = 'button small photo-issues-trigger';
      open.innerHTML = details.querySelector('summary').innerHTML;
      open.setAttribute('aria-haspopup', 'dialog');
      var close = document.createElement('button');
      close.type = 'button';
      close.className = 'button photo-issues-close';
      close.textContent = 'Close';
      close.autofocus = true;
      dialog.append(close, content);
      document.body.appendChild(dialog);
      details.replaceWith(open);
      open.addEventListener('click', function () {
        dialog.showModal();
        document.documentElement.classList.add('photo-issues-open');
      });
      close.addEventListener('click', function () { dialog.close(); });
      var outside = function (event) {
        var bounds = dialog.getBoundingClientRect();
        return event.clientX < bounds.left || event.clientX > bounds.right ||
          event.clientY < bounds.top || event.clientY > bounds.bottom;
      };
      var startedOutside = false;
      dialog.addEventListener('pointerdown', function (event) { startedOutside = outside(event); });
      dialog.addEventListener('click', function (event) {
        if (startedOutside && outside(event)) dialog.close();
      });
      dialog.addEventListener('close', function () {
        document.documentElement.classList.remove('photo-issues-open');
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
    var select = document.getElementById("rewrite-writer");
    if (!select) return;
    var form = select.form;
    var radios = Array.from(form.querySelectorAll('input[name="script"]'));
    select.addEventListener("change", function () {
      radios.forEach(function (radio) { radio.checked = radio.value === select.value; });
    });
    radios.forEach(function (radio) {
      radio.addEventListener("change", function () {
        if (radio.checked) select.value = radio.value;
        select.setCustomValidity("");
      });
    });
    form.addEventListener("submit", function (event) {
      var button = event.submitter;
      var action = button && button.getAttribute("formaction");
      var instructions = form.querySelector('[name="steer"]');
      if (action && /\/script(?:\/variants)?$/.test(action) && select.value === "template"
          && instructions && instructions.value.trim()) {
        event.preventDefault();
        select.setCustomValidity("Choose Gemini, Inception or Local model to follow your rewrite instructions.");
        select.reportValidity();
        select.focus();
        // This message applies to this rewrite attempt only; it must not
        // invalidate Save/Build or a retry after instructions are cleared.
        select.setCustomValidity("");
      }
    });
    select.addEventListener("change", function () { select.setCustomValidity(""); });
  }

  rewriteWriter();
  collectionPicker();
  photoIssues();
  pendingForms();
  document.querySelectorAll("form.wizard").forEach(wizard);
  document.querySelectorAll(".tabbed").forEach(tabs);
  document.querySelectorAll("#photo-grid").forEach(photoOrder);
})();
