/* Progressive in-place form submission: keeps scroll position, step, tabs,
   and client state intact without full-page restarts. Forms without JS fall
   back to standard POST/render/redirect routes. */
(function () {
  'use strict';
  if (!window.fetch || !window.DOMParser) return;

  function buildFormData(form, submitter) {
    try {
      if (submitter) return new FormData(form, submitter);
    } catch (_) { /* Safari < 16 fallback */ }
    var data = new FormData(form);
    if (submitter && submitter.name) {
      data.append(submitter.name, submitter.value || '');
    }
    return data;
  }

  function swapSpec(form, submitter) {
    if (submitter && submitter.hasAttribute('data-no-enhance')) return null;
    if (submitter && submitter.dataset.swap) {
      return {
        swap: submitter.dataset.swap,
        focus: submitter.dataset.focus || '',
        land: submitter.dataset.land || '',
        markClean: submitter.hasAttribute('data-mark-clean') || form.hasAttribute('data-mark-clean'),
        clearDraft: submitter.dataset.clearDraft || '',
        busyKey: submitter.dataset.busyGuard || ''
      };
    }
    if (form.hasAttribute('data-enhance') && form.dataset.swap) {
      return {
        swap: form.dataset.swap,
        focus: (submitter && submitter.dataset.focus) || form.dataset.focus || '',
        land: (submitter && submitter.dataset.land) || form.dataset.land || '',
        markClean: form.hasAttribute('data-mark-clean') || (submitter && submitter.hasAttribute('data-mark-clean')),
        clearDraft: (submitter && submitter.dataset.clearDraft) || form.dataset.clearDraft || '',
        busyKey: (submitter && submitter.dataset.busyGuard) || form.dataset.busyGuard || ''
      };
    }
    return null;
  }

  function showInlineError(form, submitter, message) {
    var slot = (submitter && submitter.dataset.result && document.querySelector(submitter.dataset.result))
      || (form.dataset.result && document.querySelector(form.dataset.result))
      || form.querySelector('[data-enhance-error]');
    if (!slot) {
      slot = document.createElement('div');
      slot.className = 'notice warn mt-3';
      slot.setAttribute('role', 'alert');
      slot.setAttribute('data-enhance-error', '');
      var host = (submitter && submitter.closest('.section-body, .card, .step, form')) || form;
      host.appendChild(slot);
    }
    slot.hidden = false;
    slot.className = 'notice warn mt-3';
    slot.setAttribute('role', 'alert');
    slot.textContent = message;
  }

  function captureDetails(root) {
    var openIds = [];
    if (!root) return openIds;
    root.querySelectorAll('details[id][open]').forEach(function (d) {
      openIds.push(d.id);
    });
    return openIds;
  }

  function restoreDetails(root, openIds) {
    if (!root || !openIds.length) return;
    openIds.forEach(function (id) {
      var d = root.querySelector('#' + CSS.escape(id));
      if (d && d.tagName === 'DETAILS') d.open = true;
    });
  }

  function sameOriginPath(url) {
    try {
      return new URL(url, location.href).pathname;
    } catch (_) {
      return location.pathname;
    }
  }

  document.addEventListener('submit', async function (event) {
    if (event.defaultPrevented) return;
    var form = event.target;
    if (!form || form.tagName !== 'FORM') return;
    if ((form.method || 'get').toLowerCase() !== 'post') return;
    var submitter = event.submitter;
    var target = (submitter && submitter.formTarget) || form.target;
    if (target && target !== '_self') return;

    var spec = swapSpec(form, submitter);
    if (!spec) return;

    event.__reelEnhanced = true;
    event.preventDefault();

    var selectors = spec.swap.split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    var anchorEl = (submitter && submitter.closest('[data-job], .section, .card')) || submitter || form;
    var oldTop = anchorEl && anchorEl.getBoundingClientRect ? anchorEl.getBoundingClientRect().top : 0;
    var oldSubmitterTop = submitter && submitter.getBoundingClientRect ? submitter.getBoundingClientRect().top : oldTop;
    var submitterId = submitter && submitter.id ? submitter.id : '';
    var anchorId = anchorEl && anchorEl.id ? anchorEl.id : '';
    var action = (submitter && submitter.getAttribute('formaction')) ? submitter.formAction : form.action;
    var csrfMeta = document.querySelector('meta[name="csrf-token"]');
    var data = buildFormData(form, submitter);

    var activeTabInput = form.querySelector('[name="_ui_tab"]');
    var savedTab = activeTabInput ? activeTabInput.value : null;

    var openDetailsBySel = {};
    selectors.forEach(function (sel) {
      var el = document.querySelector(sel);
      if (el) openDetailsBySel[sel] = captureDetails(el);
    });

    var busyKey = spec.busyKey || ('enhance-' + action);
    if (window.ReelGuard && spec.busyKey) window.ReelGuard.busy(busyKey, true);

    var disabled = [];
    if (submitter && !submitter.disabled) {
      submitter.disabled = true;
      submitter.setAttribute('aria-busy', 'true');
      disabled.push(submitter);
    }

    try {
      var response = await fetch(action, {
        method: 'POST',
        body: data,
        headers: {
          'X-CSRF-Token': csrfMeta ? csrfMeta.content : '',
          'Accept': 'text/html',
          'X-Reel-Enhanced': '1'
        }
      });

      var contentType = (response.headers.get('content-type') || '').toLowerCase();
      if (contentType.indexOf('application/json') >= 0) {
        var payload = await response.json();
        throw new Error(payload.error || 'The request failed. Reload the page and try again.');
      }

      /* If the server redirected to a genuinely different page (e.g. Create -> Edit),
         navigate cleanly instead of forcing a partial swap. */
      if (response.redirected && sameOriginPath(response.url) !== location.pathname) {
        if (window.ReelGuard) {
          window.ReelGuard.busy(busyKey, false);
          window.ReelGuard.allowNextUnload();
        }
        window.location.assign(response.url);
        return;
      }

      var html = await response.text();
      var doc = new DOMParser().parseFromString(html, 'text/html');

      var missing = selectors.some(function (sel) {
        return !document.querySelector(sel) || !doc.querySelector(sel);
      });
      if (missing) {
        /* Safe fallback to full navigation if response layout changed unexpectedly. */
        if (window.ReelGuard) {
          window.ReelGuard.busy(busyKey, false);
          window.ReelGuard.allowNextUnload();
        }
        if (response.redirected) {
          window.location.assign(response.url);
        } else {
          if (submitter && submitter.name) {
            var h = document.createElement('input');
            h.type = 'hidden'; h.name = submitter.name; h.value = submitter.value || '';
            form.appendChild(h);
          }
          if (action && action !== form.action) form.action = action;
          form.submit();
        }
        return;
      }

      var swappedRoots = [];
      selectors.forEach(function (sel) {
        var cur = document.querySelector(sel);
        var next = doc.querySelector(sel);
        if (!cur || !next) return;
        if (savedTab !== null) {
          var nextTabbed = next.matches('.tabbed') ? next : next.querySelector('.tabbed');
          if (nextTabbed) nextTabbed.setAttribute('data-start-tab', savedTab);
        }
        cur.replaceWith(next);
        restoreDetails(next, openDetailsBySel[sel] || []);
        swappedRoots.push(next);
      });

      if (doc.title) document.title = doc.title;

      /* Keep current wizard step & tab active without jumping. */
      document.dispatchEvent(new CustomEvent('reel:swapped', {
        detail: {
          form: form,
          submitter: submitter,
          selectors: selectors,
          roots: swappedRoots,
          ok: response.ok,
          status: response.status,
          doc: doc
        }
      }));

      if (response.ok) {
        if (window.ReelGuard && spec.markClean) window.ReelGuard.markClean(form);
        if (spec.clearDraft) {
          try { localStorage.removeItem(spec.clearDraft); } catch (_) {}
        }
        if (doc.querySelector('[data-draft-saved]') && form.dataset.draftKey) {
          try { localStorage.removeItem(form.dataset.draftKey); } catch (_) {}
        }
      }

      /* Viewport calibration: land on category B target, or pin clicked control/card. */
      var landEl = spec.land && document.querySelector(spec.land);
      var newSubmitter = (submitter && submitter.isConnected) ? submitter
        : (submitterId ? document.getElementById(submitterId) : null);
      var newAnchor = (anchorEl && anchorEl.isConnected) ? anchorEl
        : (anchorId ? document.getElementById(anchorId) : null);
      if (landEl && response.ok && window.ReelNav) {
        window.ReelNav.land(landEl, { focusSelector: spec.focus });
      } else if (newSubmitter && newSubmitter.getBoundingClientRect) {
        var sTop = newSubmitter.getBoundingClientRect().top;
        if (Math.abs(sTop - oldSubmitterTop) > 1) {
          window.scrollBy(0, sTop - oldSubmitterTop);
        }
      } else if (newAnchor && newAnchor.getBoundingClientRect) {
        var newTop = newAnchor.getBoundingClientRect().top;
        if (Math.abs(newTop - oldTop) > 1) {
          window.scrollBy(0, newTop - oldTop);
        }
      }

      var focusTarget = (spec.focus && document.querySelector(spec.focus))
        || (submitterId && document.getElementById(submitterId))
        || (submitter && submitter.isConnected ? submitter : null);
      if (focusTarget && typeof focusTarget.focus === 'function') {
        if (!focusTarget.hasAttribute('tabindex') && !/^(A|BUTTON|INPUT|SELECT|TEXTAREA)$/.test(focusTarget.tagName)) {
          focusTarget.setAttribute('tabindex', '-1');
        }
        focusTarget.focus({ preventScroll: true });
      }
    } catch (error) {
      showInlineError(
        form,
        submitter,
        error instanceof TypeError
          ? 'Could not reach Reel Factory. Make sure the app is running, then try again.'
          : (error.message || 'Could not complete that action. Please try again.')
      );
    } finally {
      if (window.ReelGuard && spec.busyKey) window.ReelGuard.busy(busyKey, false);
      disabled.forEach(function (el) {
        if (el.isConnected) {
          el.disabled = false;
          el.removeAttribute('aria-busy');
        }
      });
      document.dispatchEvent(new CustomEvent('reel:enhance-settled', { detail: { form: form, submitter: submitter } }));
    }
  });
})();
