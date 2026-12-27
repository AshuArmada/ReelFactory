(function () {
  'use strict';
  var form = document.getElementById('build-form');
  if (!form) return;

  var active = null, queued = false, playTimer = null, durations = [];
  function rail() { return form.querySelector('[data-rail-preview]'); }
  function q(sel) { var r = rail(); return r ? r.querySelector(sel) : null; }
  function currentList() {
    var lists = Array.from(form.querySelectorAll('.segment-rows'));
    return lists.find(function (list) { return list.offsetParent !== null; }) || lists[0] || null;
  }
  function rowsOf(list) { return list ? Array.from(list.children).filter(function (li) { return li.classList.contains('segment-row'); }) : []; }
  function seconds(row) {
    var voice = row.querySelector('textarea[name*="seg_vo_"]');
    var words = voice ? voice.value.trim().split(/\s+/).filter(Boolean).length : 0;
    return Math.max(2, Math.ceil(words / 2.5));
  }
  function clock(s) { return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); }
  function showMedia(row) {
    var mediaBox = q('[data-rail-media]');
    if (!mediaBox) return;
    var thumb = row.querySelector('.seg-thumb'), src = thumb && (thumb.currentSrc || thumb.src || thumb.getAttribute('src'));
    if (!src || (thumb && thumb.classList.contains('empty'))) { mediaBox.replaceChildren(); return; }
    var current = mediaBox.firstElementChild;
    if (current && current.getAttribute('src') === src) return;
    var node = document.createElement(thumb.tagName === 'VIDEO' ? 'video' : 'img');
    if (node.tagName === 'VIDEO') { node.muted = true; node.playsInline = true; node.preload = 'metadata'; }
    else node.alt = '';
    node.src = src; mediaBox.replaceChildren(node);
  }
  function setText(node, text) { if (node && node.textContent !== text) node.textContent = text; }

  function render() {
    queued = false;
    var r = rail();
    if (!r) return;
    var mediaBox = q('[data-rail-media]'), overlay = q('[data-rail-overlay]'), sceneNo = q('[data-rail-scene]');
    var total = q('[data-rail-total]'), strip = q('[data-rail-strip]'), timings = q('[data-scene-timings]');
    var scrubber = q('[data-stage-scrubber]'), durationLabel = q('[data-stage-duration]');
    var rows = rowsOf(currentList());
    if (!rows.length) {
      if (sceneNo) setText(sceneNo, '0');
      if (total) setText(total, '0');
      if (timings) setText(timings, 'No scenes yet.');
      if (scrubber) scrubber.max = 0;
      if (durationLabel) durationLabel.textContent = '0:00';
      if (strip) strip.replaceChildren();
      if (mediaBox) mediaBox.replaceChildren();
      if (overlay) setText(overlay, '');
      return;
    }
    if (rows.indexOf(active) < 0) active = rows[0];
    var index = rows.indexOf(active);
    form.querySelectorAll('.segment-row.is-active').forEach(function (row) { if (row !== active) row.classList.remove('is-active'); });
    active.classList.add('is-active'); showMedia(active);
    var caption = active.querySelector('input[name*="seg_overlay_"]'); setText(overlay, caption ? caption.value : '');
    setText(sceneNo, String(index + 1)); setText(total, String(rows.length));
    durations = rows.map(seconds);
    var duration = durations.reduce(function (a, b) { return a + b; }, 0);
    if (scrubber) { scrubber.max = Math.max(0, rows.length - 1); scrubber.value = index; }
    setText(durationLabel, clock(duration));
    setText(timings, rows.map(function (row, i) { return String(i + 1).padStart(2, '0') + ' · ' + clock(durations[i]); }).join('   ') + '   Total · ' + clock(duration));
    if (strip && strip.children.length !== rows.length) {
      strip.replaceChildren();
      rows.forEach(function (_, i) {
        var button = document.createElement('button');
        button.type = 'button';
        button.setAttribute('aria-label', 'Show scene ' + (i + 1));
        strip.appendChild(button);
      });
    }
    if (strip) Array.from(strip.children).forEach(function (dot, i) { dot.setAttribute('aria-current', String(i === index)); });
  }
  function schedule() { if (queued) return; queued = true; requestAnimationFrame(render); }
  function pick(row) { if (row && row !== active) { active = row; schedule(); } }
  function move(row, delta) {
    if (!row) return;
    var list = row.parentElement, rows = rowsOf(list), index = rows.indexOf(row), target = index + delta;
    if (target < 0 || target >= rows.length) return;
    if (delta < 0) list.insertBefore(row, rows[target]); else list.insertBefore(rows[target], row);
    active = row;
    if (window.ReelGuard) window.ReelGuard.markDirty(form);
    form.dispatchEvent(new Event('scene:rows-changed'));
    schedule();
    row.focus({preventScroll: true});
  }
  function play() {
    var playButton = q('[data-stage-play]'), mediaBox = q('[data-rail-media]');
    if (!playButton || !mediaBox) return;
    var rows = rowsOf(currentList()); if (!rows.length) return;
    if (playTimer) { clearTimeout(playTimer); playTimer = null; }
    var playing = playButton.getAttribute('aria-pressed') === 'true';
    if (playing) {
      playButton.setAttribute('aria-pressed', 'false');
      playButton.textContent = 'Play';
      var playingMedia = mediaBox.querySelector('video');
      if (playingMedia) playingMedia.pause();
      return;
    }
    playButton.setAttribute('aria-pressed', 'true');
    playButton.textContent = 'Pause';
    function advance() {
      var btn = q('[data-stage-play]');
      if (!btn || btn.getAttribute('aria-pressed') !== 'true') return;
      var currentRows = rowsOf(currentList()), index = currentRows.indexOf(active);
      if (index < 0 || index >= currentRows.length - 1) active = currentRows[0]; else active = currentRows[index + 1];
      render();
      var box = q('[data-rail-media]'), clip = box && box.querySelector('video');
      if (clip) { clip.currentTime = 0; clip.play().catch(function () {}); }
      playTimer = setTimeout(advance, seconds(active) * 1000);
    }
    var firstClip = mediaBox.querySelector('video');
    if (firstClip) firstClip.play().catch(function () {});
    playTimer = setTimeout(advance, seconds(active) * 1000);
  }

  form.addEventListener('focusin', function (event) { pick(event.target.closest('.segment-row')); });
  form.addEventListener('click', function (event) {
    var row = event.target.closest('.segment-row');
    if (row) pick(row);
    if (event.target.closest('[role="tab"], .step-btn, [data-wizard-next], [data-wizard-back]')) schedule();

    var dot = event.target.closest('[data-rail-strip] button');
    if (dot) {
      var strip = dot.parentElement;
      active = rowsOf(currentList())[Array.prototype.indexOf.call(strip.children, dot)];
      render();
      if (active) active.scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
      return;
    }
    if (event.target.closest('[data-stage-play]')) { play(); return; }
    var aspectBtn = event.target.closest('[data-aspect]');
    if (aspectBtn) {
      var stage = q('[data-rail-stage]');
      if (stage) {
        stage.dataset.aspect = aspectBtn.dataset.aspect;
        stage.style.aspectRatio = aspectBtn.dataset.aspect.replace(':', ' / ');
      }
      var r = rail();
      if (r) r.querySelectorAll('[data-aspect]').forEach(function (other) { other.setAttribute('aria-pressed', String(other === aspectBtn)); });
      return;
    }
    var safeBtn = event.target.closest('[data-safe-zones]');
    if (safeBtn) {
      var safeOverlay = q('[data-safe-zone-overlay]');
      var visible = safeBtn.getAttribute('aria-pressed') !== 'true';
      safeBtn.setAttribute('aria-pressed', String(visible));
      if (safeOverlay) safeOverlay.hidden = !visible;
    }
  });
  form.addEventListener('input', function (event) {
    if (event.target.matches('[data-stage-scrubber]')) {
      active = rowsOf(currentList())[Number(event.target.value)];
      render();
      return;
    }
    schedule();
  });
  form.addEventListener('change', function (event) {
    if (event.target.name === 'aspect') {
      var shape = form.querySelector('input[name="aspect"]:checked');
      if (shape) {
        var button = q('[data-aspect="' + shape.value + '"]');
        if (button) button.click();
      }
    }
    schedule();
  });
  form.addEventListener('scene:rows-changed', schedule);
  form.addEventListener('wizard:step', schedule);

  function initRows(scope) {
    (scope || form).querySelectorAll('.segment-row').forEach(function (row) {
      row.draggable = true;
      if (row.tabIndex < 0) row.tabIndex = 0;
    });
  }
  initRows();

  var dragging = null;
  form.addEventListener('dragstart', function (event) {
    var row = event.target.closest('.segment-row');
    if (!row) return;
    dragging = row;
    row.classList.add('dragging');
    event.dataTransfer.effectAllowed = 'move';
    try { event.dataTransfer.setData('text/plain', 'scene'); } catch (_) {}
  });
  form.addEventListener('dragover', function (event) {
    if (event.dataTransfer && Array.from(event.dataTransfer.types).includes('Files')) { event.preventDefault(); return; }
    if (!dragging) return;
    event.preventDefault();
    var over = event.target.closest('.segment-row');
    if (!over || over === dragging) return;
    var list = over.parentElement;
    if (!list || list !== dragging.parentElement) return;
    var rows = rowsOf(list);
    list.insertBefore(dragging, rows.indexOf(over) > rows.indexOf(dragging) ? over.nextSibling : over);
  });
  form.addEventListener('drop', async function (event) {
    var row = event.target.closest('.segment-row');
    if (event.dataTransfer && event.dataTransfer.files.length && row) {
      event.preventDefault(); event.stopPropagation();
      await uploadToRow(event.dataTransfer.files[0], row);
    } else if (dragging) {
      event.preventDefault();
      active = dragging;
      dragging.classList.remove('dragging');
      dragging = null;
      if (window.ReelGuard) window.ReelGuard.markDirty(form);
      form.dispatchEvent(new Event('scene:rows-changed'));
      schedule();
    }
  });
  form.addEventListener('dragend', function () {
    if (dragging) dragging.classList.remove('dragging');
    dragging = null;
    form.dispatchEvent(new Event('scene:rows-changed'));
    schedule();
  });

  async function uploadToRow(file, row) {
    if (!file || !/^image\/(jpeg|png|webp|gif)|^video\/(mp4|quicktime|webm)/i.test(file.type)) return;
    var status = q('[data-scene-timings]');
    setText(status, 'Uploading ' + file.name + '…');
    var data = new FormData(); data.append('media', file);
    var select = row.querySelector('.seg-photo-select'), source = select ? select.value : ''; data.append('source_photo', source);
    try { var mediaNode = document.getElementById('collection-media'); if (mediaNode && source) { var members = JSON.parse(mediaNode.textContent); var owner = Object.keys(members).find(function (key) { return (members[key].media || []).indexOf(source) >= 0; }); if (owner) data.append('member_slug', owner); } } catch (_) {}
    try {
      var csrf = document.querySelector('meta[name="csrf-token"]');
      var response = await fetch(form.dataset.sceneUploadUrl, {method: 'POST', body: data, headers: {'X-CSRF-Token': csrf ? csrf.content : ''}});
      var result = await response.json(); if (!response.ok) throw new Error(result.error || 'Upload failed.');
      var name = result.name || result.filename; if (!name) throw new Error('Upload completed without a media filename.');
      form.querySelectorAll('.seg-photo-select').forEach(function (sel) { if (!Array.from(sel.options).some(function (option) { return option.value === name; })) sel.add(new Option(name, name)); });
      if (!select) { var photo = row.querySelector('.seg-photo'), lang = row.parentElement.dataset.lang || 'en'; select = document.createElement('select'); select.className = 'seg-photo-select'; select.name = 'seg_photo_' + lang; select.setAttribute('aria-label', 'Photo for this line'); photo.appendChild(select); }
      if (!Array.from(select.options).some(function (option) { return option.value === name; })) select.add(new Option(name, name)); select.value = name;
      var photoBox = row.querySelector('.seg-photo'); var thumb = document.createElement(/\.(mp4|mov|m4v|webm)$/i.test(name) ? 'video' : 'img'); thumb.className = 'seg-thumb'; if (thumb.tagName === 'VIDEO') { thumb.muted = true; thumb.playsInline = true; thumb.preload = 'metadata'; } else { thumb.alt = 'Photo used for this line'; } thumb.src = form.dataset.photoUrl.replace('__NAME__', encodeURIComponent(name)); var old = photoBox.querySelector('.seg-thumb'); if (old) old.replaceWith(thumb); else photoBox.prepend(thumb); select.dispatchEvent(new Event('change', {bubbles: true}));
      if (window.ReelGuard) window.ReelGuard.markDirty(form);
      active = row; setText(status, 'Uploaded ' + file.name + ' and assigned it to this scene.'); schedule();
    } catch (error) { setText(status, error.message || 'Upload failed.'); }
  }

  form.addEventListener('keydown', function (event) {
    if (event.altKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      var row = event.target.closest('.segment-row');
      if (row) { event.preventDefault(); move(row, event.key === 'ArrowUp' ? -1 : 1); }
      return;
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
      event.preventDefault(); saveDraft();
      var saver = form.querySelector('#save-btn:not([hidden])');
      if (saver) saver.click();
    }
    if (event.ctrlKey && event.key === 'Enter') {
      event.preventDefault();
      var preview = form.querySelector('[data-render-preview]');
      if (preview) preview.click();
    }
    if (event.code === 'Space' && !/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(event.target.tagName)) {
      event.preventDefault(); play();
    }
  });

  /* Build draft persistence — removed ONLY on confirmed save/write/build success. */
  var slug = form.dataset.productSlug || location.pathname.split('/').filter(Boolean).pop();
  var draftKey = 'reel-factory:build-draft:' + slug, initial = Date.now(), draftTimer;
  form.dataset.draftKey = draftKey;
  if (document.querySelector('[data-draft-saved]')) {
    try { localStorage.removeItem(draftKey); } catch (_) {}
  }
  var banner = document.createElement('div');
  banner.className = 'notice';
  banner.hidden = true;
  banner.innerHTML = '<div class="notice-body"><strong>Restore unsaved draft?</strong> <button type="button" class="button small" data-restore-build-draft>Restore unsaved draft</button> <button type="button" class="button small ghost" data-dismiss-build-draft>Dismiss</button></div>';
  form.insertBefore(banner, form.firstChild);
  function snapshot() { return Array.from(form.querySelectorAll('input,select,textarea')).filter(function (field) { return field.name && field.type !== 'file' && field.name !== '_csrf_token' && !field.hasAttribute('data-guard-ignore'); }).map(function (field, index) { return {name: field.name, index: index, value: field.value, checked: field.checked}; }); }
  function saveDraft() { clearTimeout(draftTimer); draftTimer = setTimeout(function () { try { localStorage.setItem(draftKey, JSON.stringify({savedAt: Date.now(), fields: snapshot()})); } catch (_) {} }, 250); }
  try { var saved = JSON.parse(localStorage.getItem(draftKey) || 'null'); if (saved && saved.savedAt > initial - 86400000) banner.hidden = false; } catch (_) {}
  banner.querySelector('[data-restore-build-draft]').addEventListener('click', function () {
    try {
      var saved = JSON.parse(localStorage.getItem(draftKey) || '{}');
      var fields = Array.from(form.querySelectorAll('input,select,textarea'));
      (saved.fields || []).forEach(function (item) {
        var field = fields[item.index];
        if (!field || field.name !== item.name) field = fields.find(function (candidate) { return candidate.name === item.name; });
        if (!field || field.type === 'file') return;
        if (field.type === 'checkbox' || field.type === 'radio') field.checked = item.checked; else field.value = item.value;
      });
      banner.hidden = true;
      if (window.ReelGuard) window.ReelGuard.markDirty(form);
      schedule();
      form.dispatchEvent(new Event('change', {bubbles: true}));
    } catch (_) {}
  });
  banner.querySelector('[data-dismiss-build-draft]').addEventListener('click', function () {
    banner.hidden = true;
    try { localStorage.removeItem(draftKey); } catch (_) {}
  });
  form.addEventListener('input', function (event) {
    if (!event.isTrusted || event.target.hasAttribute('data-guard-ignore')) return;
    saveDraft();
  });
  form.addEventListener('change', function (event) {
    if (!event.isTrusted || event.target.hasAttribute('data-guard-ignore')) return;
    saveDraft();
  });

  form.addEventListener('click', async function (event) {
    var hooksButton = event.target.closest('[data-generate-hooks]');
    if (!hooksButton) return;
    var hookPanel = form.querySelector('[data-hook-panel]'), hookStatus = form.querySelector('[data-hook-status]');
    var list = currentList(), rows = rowsOf(list), lang = list && list.dataset.lang || 'en';
    if (!rows.length) { if (hookStatus) hookStatus.textContent = 'Write a script before generating hooks.'; return; }
    hooksButton.disabled = true;
    if (hookStatus) hookStatus.textContent = 'Generating three Scene 1 openings…';
    try {
      var segments = rows.map(function (row) { return {role: (row.querySelector('select[name*="seg_role_"]') || {}).value || 'custom', vo: (row.querySelector('textarea[name*="seg_vo_"]') || {}).value || '', overlay: (row.querySelector('input[name*="seg_overlay_"]') || {}).value || '', photo: (row.querySelector('.seg-photo-select') || {}).value || ''}; });
      var writer = (form.querySelector('input[name="script"]:checked') || {}).value || 'template';
      var csrf = document.querySelector('meta[name="csrf-token"]');
      var response = await fetch(form.dataset.hookUrl, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf ? csrf.content : ''}, body: JSON.stringify({lang: lang, count: 3, writer: writer, segments: segments})});
      var result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not generate hooks.');
      var variants = result.hooks || result.variants || [];
      hookPanel.replaceChildren();
      variants.slice(0, 3).forEach(function (hook, index) {
        var card = document.createElement('article'); card.className = 'card';
        var voice = hook.vo || hook.voice || hook.voice_says || '';
        var caption = hook.overlay || hook.caption || hook.on_screen || '';
        var title = document.createElement('h3'); title.textContent = 'Hook ' + (index + 1);
        var line = document.createElement('p'); line.textContent = voice;
        var cap = document.createElement('p'); cap.textContent = caption;
        var apply = document.createElement('button'); apply.type = 'button'; apply.className = 'button small'; apply.textContent = 'Apply to Scene 1';
        apply.addEventListener('click', function () {
          var first = rowsOf(list)[0]; if (!first) return;
          first.querySelector('textarea[name*="seg_vo_"]').value = voice;
          first.querySelector('input[name*="seg_overlay_"]').value = caption;
          if (window.ReelGuard) window.ReelGuard.markDirty(form);
          first.querySelector('textarea[name*="seg_vo_"]').dispatchEvent(new Event('input', {bubbles: true}));
          first.querySelector('input[name*="seg_overlay_"]').dispatchEvent(new Event('input', {bubbles: true}));
          if (hookStatus) hookStatus.textContent = 'Applied hook ' + (index + 1) + ' to Scene 1.';
        });
        card.append(title, line, cap, apply);
        hookPanel.appendChild(card);
      });
      hookPanel.hidden = false;
      if (hookStatus) hookStatus.textContent = variants.length ? 'Choose a Scene 1 opening. Later scenes stay as written.' : 'No hooks were returned.';
    } catch (error) {
      if (hookStatus) hookStatus.textContent = error.message || 'Could not generate hooks.';
    } finally { hooksButton.disabled = false; }
  });

  document.addEventListener('click', async function (event) {
    var button = event.target.closest('[data-copy-path]');
    if (!button) return;
    var path = button.dataset.copyPath.replaceAll('/', '\\');
    try { await navigator.clipboard.writeText(path); button.textContent = 'Path copied'; }
    catch (_) { button.textContent = path; }
  });

  function syncAspectButton() {
    var initiallyChecked = form.querySelector('input[name="aspect"]:checked');
    if (initiallyChecked) {
      var initialButton = q('[data-aspect="' + initiallyChecked.value + '"]');
      if (initialButton) initialButton.click();
    }
  }
  syncAspectButton();
  new MutationObserver(schedule).observe(form, {subtree: true, childList: true, attributes: true, attributeFilter: ['src']});
  render();

  document.addEventListener('reel:swapped', function () {
    initRows();
    syncAspectButton();
    render();
    form.dispatchEvent(new Event('scene:rows-changed'));
  });
})();

/* Voice audition and live claim notes. */
(function () {
  'use strict';
  var form = document.getElementById('build-form');
  if (!form) return;
  var sampleUrl = form.getAttribute('data-tts-sample-url');
  var checkUrl = form.getAttribute('data-fact-check-url');
  var rewriteUrl = form.getAttribute('data-rewrite-line-url');
  function token() { var field = form.querySelector('input[name="_csrf_token"]'); return field ? field.value : ''; }
  function value(name) { var field = form.querySelector('[name="' + name + '"]'); return field ? field.value : ''; }
  function langOf(field) { var match = field && /seg_vo_([a-z]+)$/.exec(field.name); return match ? match[1] : ''; }

  var current = null;
  function reveal(scope) {
    if (rewriteUrl) {
      // In-place from here on: no longer a submit button, so Enter in a
      // caption field cannot press it and no navigation can start from it.
      (scope || form).querySelectorAll('[data-rewrite-line]').forEach(function (button) { button.type = 'button'; });
    }
    if (!sampleUrl) return;
    (scope || form).querySelectorAll('[data-listen-scene]').forEach(function (button) { button.hidden = false; });
  }
  function playerFor(row) {
    var player = row.querySelector('.listen-player');
    if (!player) {
      player = document.createElement('div');
      player.className = 'listen-player';
      player.setAttribute('role', 'status');
      player.setAttribute('aria-live', 'polite');
      row.appendChild(player);
    }
    return player;
  }
  form.addEventListener('click', function (event) {
    var button = event.target.closest('[data-listen-scene]');
    if (!button || !form.contains(button)) return;
    event.preventDefault();
    var row = button.closest('.segment-row');
    var voice = row && row.querySelector('textarea[name*="seg_vo_"]');
    var player = playerFor(row);
    var text = voice ? voice.value.trim() : '';
    player.hidden = false;
    if (!text) { player.setAttribute('data-state', 'error'); player.textContent = 'Write what the voice says first.'; return; }
    if (current) current.pause();
    button.disabled = true;
    player.removeAttribute('data-state');
    player.textContent = 'Generating a sample…';
    fetch(sampleUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token() },
      body: JSON.stringify({ text: text, lang: langOf(voice), tts: value('tts'),
                             voice_rate: value('voice_rate'), voice_delivery: value('voice_delivery') })
    }).then(function (response) {
      if (response.ok) return response.blob();
      return response.json().catch(function () { return {}; }).then(function (data) {
        throw new Error(data.error || 'The voice sample could not be made.');
      });
    }).then(function (blob) {
      var audio = document.createElement('audio');
      audio.controls = true;
      audio.src = URL.createObjectURL(blob);
      audio.addEventListener('ended', function () { URL.revokeObjectURL(audio.src); }, { once: true });
      player.replaceChildren(audio);
      current = audio;
      audio.play().catch(function () {});
    }).catch(function (error) {
      player.setAttribute('data-state', 'error');
      player.textContent = error.message;
    }).finally(function () { button.disabled = false; });
  });

  /* Rewrite one line. Only that row's words are ever written to. */
  function part(row, name) { return row.querySelector('[name*="seg_' + name + '_"]'); }
  function lineStatus(row, text, failed) {
    var box = row.querySelector('.line-status');
    if (!box) {
      box = document.createElement('div');
      box.className = 'line-status';
      box.setAttribute('role', 'status');
      row.appendChild(box);
    }
    if (failed) box.setAttribute('data-state', 'error'); else box.removeAttribute('data-state');
    box.textContent = text;
  }
  form.addEventListener('click', function (event) {
    var button = event.target.closest('[data-rewrite-line]');
    if (!button || !rewriteUrl) return;
    event.preventDefault();
    var row = button.closest('.segment-row');
    var voice = part(row, 'vo'), caption = part(row, 'overlay');
    var note = row.querySelector('[name^="rewrite_note_"]');
    var rows = Array.from(row.parentElement.querySelectorAll('.segment-row'));
    var before = { vo: voice.value, overlay: caption.value };
    var writer = form.querySelector('#rewrite-writer') || form.querySelector('input[name="script"]:checked');
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    lineStatus(row, 'Rewriting this line…');
    fetch(rewriteUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token() },
      body: JSON.stringify({
        lang: langOf(voice), scene_index: rows.indexOf(row), writer: writer ? writer.value : 'template',
        steer: note ? note.value.trim() : '',
        segments: rows.map(function (item) {
          var data = {};
          ['role', 'vo', 'overlay', 'photo'].forEach(function (name) { var field = part(item, name); data[name] = field ? field.value : ''; });
          return data;
        })
      })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok || !data.ok) throw new Error(data.error || 'The line could not be rewritten. Your words are unchanged.');
        return data;
      });
    }).then(function (data) {
      if (!row.isConnected) return;
      if (voice.value !== before.vo || caption.value !== before.overlay) {
        lineStatus(row, 'You edited this line while it was being rewritten, so your words were kept.');
        return;
      }
      voice.value = data.voice;
      caption.value = data.on_screen;
      if (window.ReelGuard) window.ReelGuard.markDirty(form);
      lineStatus(row, 'Line rewritten. The other scenes are unchanged.');
      // The normal edit path: refreshes the preview rail and the claim notes.
      voice.dispatchEvent(new Event('input', { bubbles: true }));
      caption.dispatchEvent(new Event('input', { bubbles: true }));
    }).catch(function (error) {
      if (row.isConnected) lineStatus(row, error instanceof TypeError ? 'Could not reach Reel Factory. Your words are unchanged.' : error.message, true);
    }).finally(function () {
      button.disabled = false;
      button.removeAttribute('aria-busy');
    });
  });

  reveal();
  new MutationObserver(function (changes) {
    changes.forEach(function (change) {
      change.addedNodes.forEach(function (node) { if (node.nodeType === 1) reveal(node); });
    });
  }).observe(form, { subtree: true, childList: true });

  document.addEventListener('reel:swapped', function () { reveal(); });

  if (!checkUrl) return;
  var timers = {};
  function refresh(lang) {
    var notes = form.querySelector('[data-fact-notes][data-lang="' + lang + '"]');
    var list = form.querySelector('.segment-rows[data-lang="' + lang + '"]');
    if (!notes || !list) return;
    var body = new FormData();
    body.append('_csrf_token', token());
    body.append('lang', lang);
    list.querySelectorAll('.segment-row').forEach(function (row) {
      ['role', 'vo', 'overlay', 'photo'].forEach(function (part) {
        var field = row.querySelector('[name="seg_' + part + '_' + lang + '"]');
        body.append('seg_' + part + '_' + lang, field ? field.value : '');
      });
    });
    fetch(checkUrl, { method: 'POST', body: body, credentials: 'same-origin', headers: { 'X-CSRF-Token': token() } })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (!data || !Array.isArray(data.issues)) return;
        var target = notes.querySelector('[data-fact-list]');
        target.replaceChildren();
        data.issues.forEach(function (issue) {
          var item = document.createElement('li');
          item.setAttribute('data-kind', issue.kind);
          var where = '';
          if (issue.scene) where = 'Scene ' + String(issue.scene).padStart(2, '0') + ' · ' + (issue.field === 'vo' ? 'Voice' : 'On screen') + ': ';
          item.textContent = where + issue.message;
          target.appendChild(item);
        });
        notes.hidden = data.issues.length === 0;
      })
      .catch(function () {});
  }
  form.addEventListener('click', function (event) {
    var control = event.target.closest('[data-remove-row], [data-move-scene]');
    var list = control && control.closest('.segment-rows');
    var lang = list && list.getAttribute('data-lang');
    if (lang && /^[a-z]+$/.test(lang)) setTimeout(function () { refresh(lang); }, 0);
  });
  form.addEventListener('input', function (event) {
    var match = event.target.name && /^seg_(?:vo|overlay)_([a-z]+)$/.exec(event.target.name);
    if (!match) return;
    clearTimeout(timers[match[1]]);
    timers[match[1]] = setTimeout(function () { refresh(match[1]); }, 700);
  });
})();
