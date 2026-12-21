/* Unified dirty tracking, unload guard, and in-page confirm dialog. */
(function () {
  'use strict';

  var tracked = new Map();       // form -> { baseline, explicitDirty, ignoreSelector }
  var busyKeys = new Set();
  var externalChecks = new Map();
  var allowUnload = false;
  var allowTimer = 0;

  function fingerprint(form, ignoreSelector) {
    if (!form) return '';
    var rows = [];
    Array.from(form.elements || []).forEach(function (el) {
      if (!el.name || el.disabled || el.type === 'file') return;
      if (el.name === '_csrf_token' || el.name.indexOf('_ui_') === 0) return;
      if (el.hasAttribute('data-guard-ignore')) return;
      if (ignoreSelector && el.closest(ignoreSelector)) return;
      if (el.type === 'checkbox' || el.type === 'radio') {
        rows.push([el.name, el.value, el.checked ? '1' : '0']);
      } else {
        rows.push([el.name, el.value]);
      }
    });
    return JSON.stringify(rows);
  }

  function hasFileSelection(form) {
    return Array.from(form.querySelectorAll('input[type="file"]')).some(function (input) {
      return !input.hasAttribute('data-guard-ignore') && input.files && input.files.length > 0;
    });
  }

  function isDirty(form) {
    if (!form) return false;
    var entry = tracked.get(form);
    if (!entry) return false;
    if (entry.explicitDirty) return true;
    if (hasFileSelection(form)) return true;
    return fingerprint(form, entry.ignoreSelector) !== entry.baseline;
  }

  function track(form, options) {
    if (!form) return;
    var ignoreSelector = (options && options.ignoreSelector) || '[data-guard-ignore]';
    tracked.set(form, {
      baseline: fingerprint(form, ignoreSelector),
      explicitDirty: false,
      ignoreSelector: ignoreSelector
    });
  }

  function markDirty(form) {
    var entry = tracked.get(form);
    if (entry) entry.explicitDirty = true;
  }

  function markClean(form) {
    var entry = tracked.get(form);
    if (!entry) return;
    entry.explicitDirty = false;
    entry.baseline = fingerprint(form, entry.ignoreSelector);
  }

  function setExternalDirty(key, fn) {
    if (typeof fn === 'function') externalChecks.set(key, fn);
    else externalChecks.delete(key);
  }

  function busy(key, on) {
    if (on) busyKeys.add(key);
    else busyKeys.delete(key);
  }

  function allowNextUnload() {
    allowUnload = true;
    clearTimeout(allowTimer);
    allowTimer = setTimeout(function () { allowUnload = false; }, 10000);
  }

  function anyDirty() {
    var found = false;
    tracked.forEach(function (_, form) {
      if (form.isConnected && isDirty(form)) found = true;
    });
    if (found) return true;
    externalChecks.forEach(function (fn) {
      try { if (fn()) found = true; } catch (_) {}
    });
    return found;
  }

  /* Disarm unload guard ONLY when a navigating submit actually proceeds (after all document handlers including enhance.js). */
  window.addEventListener('submit', function (event) {
    var submitter = event.submitter;
    var target = (submitter && submitter.formTarget) || event.target.target;
    if (target && target !== '_self') return;
    if (!event.defaultPrevented && !event.__reelEnhanced) {
      allowNextUnload();
    }
  });

  window.addEventListener('pageshow', function () {
    allowUnload = false;
    clearTimeout(allowTimer);
  });

  window.addEventListener('beforeunload', function (event) {
    if ((anyDirty() && !allowUnload) || busyKeys.size > 0) {
      event.preventDefault();
      event.returnValue = '';
    }
  });

  /* Accessible in-page confirmation dialog replacing native window.confirm(). */
  var dialog = null;
  function ensureDialog() {
    if (dialog) return dialog;
    if (typeof HTMLDialogElement === 'undefined' || !HTMLDialogElement.prototype.showModal) return null;
    dialog = document.createElement('dialog');
    dialog.className = 'confirm-dialog';
    dialog.setAttribute('aria-labelledby', 'reel-confirm-title');
    dialog.innerHTML =
      '<div class="confirm-dialog-body">' +
        '<h2 id="reel-confirm-title">Confirm action</h2>' +
        '<p class="confirm-dialog-message"></p>' +
        '<div class="row confirm-dialog-actions">' +
          '<button type="button" class="button" data-confirm-cancel>Cancel</button>' +
          '<button type="button" class="button primary" data-confirm-ok>Continue</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(dialog);
    return dialog;
  }

  function askConfirm(message, trigger, onConfirm) {
    var dlg = ensureDialog();
    if (!dlg) {
      if (window.confirm(message)) onConfirm();
      return;
    }
    var msgEl = dlg.querySelector('.confirm-dialog-message');
    var cancelBtn = dlg.querySelector('[data-confirm-cancel]');
    var okBtn = dlg.querySelector('[data-confirm-ok]');
    msgEl.textContent = message;
    var danger = trigger && (trigger.classList.contains('danger') || /delete|clear|discard|remove/i.test(message));
    okBtn.className = 'button ' + (danger ? 'danger' : 'primary');
    okBtn.textContent = (trigger && trigger.dataset.confirmLabel) || 'Continue';

    function cleanup() {
      cancelBtn.removeEventListener('click', onCancel);
      okBtn.removeEventListener('click', onOk);
      dlg.removeEventListener('cancel', onCancel);
    }
    function onCancel() {
      cleanup();
      dlg.close();
      if (trigger && trigger.isConnected) trigger.focus({ preventScroll: true });
    }
    function onOk() {
      cleanup();
      dlg.close();
      onConfirm();
    }
    cancelBtn.addEventListener('click', onCancel);
    okBtn.addEventListener('click', onOk);
    dlg.addEventListener('cancel', onCancel);
    dlg.showModal();
    cancelBtn.focus({ preventScroll: true });
  }

  document.addEventListener('submit', function (event) {
    var form = event.target;
    var submitter = event.submitter;
    var owner = (submitter && submitter.hasAttribute('data-confirm')) ? submitter
      : form.hasAttribute('data-confirm') ? form : null;
    if (!owner) return;
    if (owner.dataset.confirmed === '1') {
      delete owner.dataset.confirmed;
      return;
    }
    var when = owner.dataset.confirmWhen;
    if (when === 'draft') {
      var hasDraft = !!document.querySelector('#build-form [name^="seg_vo_"], #build-form [name^="ver"], #build-form .version-card');
      if (!hasDraft) return;
    }
    event.preventDefault();
    var message = owner.dataset.confirm || 'Are you sure you want to continue?';
    askConfirm(message, submitter || form, function () {
      owner.dataset.confirmed = '1';
      if (submitter && typeof form.requestSubmit === 'function') {
        form.requestSubmit(submitter);
      } else if (submitter) {
        submitter.click();
      } else if (typeof form.requestSubmit === 'function') {
        form.requestSubmit();
      } else {
        form.submit();
      }
    });
  }, true);

  window.ReelGuard = {
    track: track,
    isDirty: isDirty,
    markDirty: markDirty,
    markClean: markClean,
    setExternalDirty: setExternalDirty,
    busy: busy,
    allowNextUnload: allowNextUnload,
    askConfirm: askConfirm
  };
})();
