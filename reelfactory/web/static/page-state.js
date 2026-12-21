/* Recover position after an action returns to the same workspace page.
   Only navigation state is stored; form values and API keys are never saved. */
(function () {
  'use strict';
  var storageKey = 'reelfactory:pending-position';
  var pageKey = document.body.dataset.pageKey;
  var pending = null;
  try {
    pending = JSON.parse(sessionStorage.getItem(storageKey));
    sessionStorage.removeItem(storageKey);
  } catch (_) { /* Storage can be disabled without affecting form actions. */ }

  function roots() { return Array.from(document.querySelectorAll('form.wizard, .tabbed')); }
  function rootKey(root, index) { return root.id || root.dataset.stateKey || ('panel-' + index); }
  function detailsKey(details) {
    var summary = details.querySelector('summary');
    if (details.id) return details.id;
    if (!summary) return '';
    var label = summary.cloneNode(true);
    label.querySelectorAll('.summary-note, .chip').forEach(function (note) { note.remove(); });
    return label.textContent.replace(/\s+/g, ' ').trim();
  }
  function locate(reference) {
    if (!reference) return null;
    if (reference.id) return document.getElementById(reference.id);
    if (reference.name) return document.getElementsByName(reference.name)[reference.index] || null;
    if (reference.job) return Array.from(document.querySelectorAll('[data-job]')).find(function (card) {
      return card.dataset.job === reference.job;
    });
    return null;
  }
  function isStickyOrFixed(element) {
    if (element.closest('.workspace-rail, .topbar')) return true;
    for (var cur = element; cur && cur.nodeType === 1; cur = cur.parentElement) {
      var pos = getComputedStyle(cur).position;
      if (pos === 'sticky' || pos === 'fixed') return true;
    }
    return false;
  }
  function refFor(element) {
    if (!element) return null;
    if (element.id) return {id: element.id};
    if (element.name) return {name: element.name, index: Array.from(document.getElementsByName(element.name)).indexOf(element)};
    if (element.dataset && element.dataset.job) return {job: element.dataset.job};
    return null;
  }
  function anchor(submitter) {
    if (submitter && submitter.getClientRects().length && !isStickyOrFixed(submitter)) {
      var sRef = refFor(submitter);
      if (sRef) return Object.assign(sRef, {top: submitter.getBoundingClientRect().top});
    }
    var candidates = Array.from(document.querySelectorAll('main [id], main [name], main [data-job]'));
    var best = null;
    candidates.forEach(function (element) {
      if (!element.getClientRects().length || element.type === 'hidden') return;
      if (isStickyOrFixed(element)) return;
      var box = element.getBoundingClientRect();
      if (box.top < 0 || box.top > innerHeight || box.height > innerHeight) return;
      if (best && box.top >= best.top) return;
      var reference = refFor(element);
      if (reference) best = Object.assign(reference, {top: box.top});
    });
    return best;
  }
  function snapshot(submitter) {
    return {
      page: pageKey, at: Date.now(), x: scrollX, y: scrollY, anchor: anchor(submitter),
      panels: roots().map(function (root, index) {
        var current = root.querySelector(root.matches('form.wizard') ? '[name="_ui_step"]' : '[name="_ui_tab"]');
        return {key: rootKey(root, index), index: current ? Number(current.value) : 0};
      }),
      details: Array.from(document.querySelectorAll('details')).map(function (details) {
        return {key: detailsKey(details), open: details.open};
      })
    };
  }
  var submitted = false;
  function remember(state) {
    try { sessionStorage.setItem(storageKey, JSON.stringify(state)); } catch (_) {}
  }
  window.addEventListener('pagehide', function () {
    if (!submitted) remember(snapshot(null));
  });
  window.addEventListener('pageshow', function () { submitted = false; });

  var pendingSubmitState = null;
  document.addEventListener('submit', function (event) {
    var form = event.target;
    var submitter = event.submitter;
    var target = (submitter && submitter.formTarget) || form.target;
    if (form.method.toLowerCase() !== 'post' || (target && target !== '_self')) {
      pendingSubmitState = null;
      return;
    }
    pendingSubmitState = { event: event, state: snapshot(submitter) };
  }, true);

  window.addEventListener('submit', function (event) {
    if (!pendingSubmitState || pendingSubmitState.event !== event) return;
    var state = pendingSubmitState.state;
    pendingSubmitState = null;
    if (event.defaultPrevented || event.__reelEnhanced) return;
    submitted = true;
    remember(state);
  });

  if (!pending || pending.page !== pageKey || Date.now() - pending.at > 2 * 60 * 60 * 1000) return;
  roots().forEach(function (root, index) {
    var saved = pending.panels.find(function (panel) { return panel.key === rootKey(root, index); });
    if (saved) root.setAttribute(root.matches('form.wizard') ? 'data-start-step' : 'data-start-tab', saved.index);
  });
  document.querySelectorAll('details').forEach(function (details) {
    var saved = pending.details.find(function (entry) { return entry.key === detailsKey(details); });
    if (saved) details.open = saved.open;
  });

  if (location.hash && location.hash.length > 1) {
    try {
      var hashEl = document.getElementById(decodeURIComponent(location.hash.slice(1)));
      if (hashEl) return;
    } catch (_) {}
  }

  var interrupted = false;
  ['wheel', 'touchstart', 'pointerdown', 'keydown'].forEach(function (name) {
    window.addEventListener(name, function () { interrupted = true; }, {once: true, passive: true});
  });
  function result() {
    var actionResult = Array.from(document.querySelectorAll('[data-scroll-result]'))
      .find(function (element) { return element.textContent.trim() && element.getClientRects().length && !element.closest('[hidden]'); });
    if (actionResult) return actionResult;
    return Array.from(document.querySelectorAll('main [role="alert"]'))
      .find(function (element) { return element.textContent.trim() && element.getClientRects().length && !element.closest('[hidden]'); }) || null;
  }
  function restore() {
    if (interrupted) return;
    var message = result();
    if (message) {
      var top = scrollY + message.getBoundingClientRect().top - 96;
      window.scrollTo({left: 0, top: top < 0 ? 0 : top, behavior: 'instant'});
      return;
    }
    var element = locate(pending.anchor);
    window.__lastAnchor = pending.anchor || null;
    var y = element && element.getClientRects().length
      ? scrollY + element.getBoundingClientRect().top - pending.anchor.top : pending.y;
    window.scrollTo({left: pending.x, top: y, behavior: 'instant'});
  }
  document.addEventListener('DOMContentLoaded', function () {
    requestAnimationFrame(function () { requestAnimationFrame(restore); });
  });
  window.addEventListener('load', restore, {once: true});
  if (document.fonts) document.fonts.ready.then(restore);
})();
