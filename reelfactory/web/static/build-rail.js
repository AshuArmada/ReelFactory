(function () {
  'use strict';
  var form = document.getElementById('build-form');
  var rail = form && form.querySelector('[data-rail-preview]');
  if (!form || !rail) return;

  var mediaBox = rail.querySelector('[data-rail-media]');
  var overlay = rail.querySelector('[data-rail-overlay]');
  var sceneNo = rail.querySelector('[data-rail-scene]');
  var total = rail.querySelector('[data-rail-total]');
  var strip = rail.querySelector('[data-rail-strip]');
  var stage = rail.querySelector('[data-rail-stage]');
  var timings = rail.querySelector('[data-scene-timings]');
  var scrubber = rail.querySelector('[data-stage-scrubber]');
  var durationLabel = rail.querySelector('[data-stage-duration]');
  var playButton = rail.querySelector('[data-stage-play]');
  var active = null, queued = false, playTimer = null, durations = [];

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
  function clock(seconds) { return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0'); }
  function showMedia(row) {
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
    var rows = rowsOf(currentList());
    if (!rows.length) { if (sceneNo) setText(sceneNo, '0'); if (total) setText(total, '0'); if (timings) setText(timings, 'No scenes yet.'); scrubber.max = 0; durationLabel.textContent = '0:00'; return; }
    if (rows.indexOf(active) < 0) active = rows[0];
    var index = rows.indexOf(active);
    form.querySelectorAll('.segment-row.is-active').forEach(function (row) { if (row !== active) row.classList.remove('is-active'); });
    active.classList.add('is-active'); showMedia(active);
    var caption = active.querySelector('input[name*="seg_overlay_"]'); setText(overlay, caption ? caption.value : '');
    setText(sceneNo, String(index + 1)); setText(total, String(rows.length));
    durations = rows.map(seconds);
    var duration = durations.reduce(function (a, b) { return a + b; }, 0);
    scrubber.max = Math.max(0, rows.length - 1); scrubber.value = index;
    setText(durationLabel, clock(duration));
    setText(timings, rows.map(function (row, i) { return String(i + 1).padStart(2, '0') + ' · ' + clock(durations[i]); }).join('   ') + '   Total · ' + clock(duration));
    if (strip.children.length !== rows.length) {
      strip.replaceChildren(); rows.forEach(function (_, i) { var button = document.createElement('button'); button.type = 'button'; button.setAttribute('aria-label', 'Show scene ' + (i + 1)); strip.appendChild(button); });
    }
    Array.from(strip.children).forEach(function (dot, i) { dot.setAttribute('aria-current', String(i === index)); });
  }
  function schedule() { if (queued) return; queued = true; requestAnimationFrame(render); }
  function pick(row) { if (row && row !== active) { active = row; schedule(); } }
  function move(row, delta) {
    if (!row) return;
    var list = row.parentElement, rows = rowsOf(list), index = rows.indexOf(row), target = index + delta;
    if (target < 0 || target >= rows.length) return;
    if (delta < 0) list.insertBefore(row, rows[target]); else list.insertBefore(rows[target], row);
    active = row; form.dispatchEvent(new Event('scene:rows-changed')); schedule(); row.focus({preventScroll:true});
  }
  function play() {
    var rows = rowsOf(currentList()); if (!rows.length) return;
    if (playTimer) { clearTimeout(playTimer); playTimer = null; }
    var playing = playButton.getAttribute('aria-pressed') === 'true';
    if (playing) { playButton.setAttribute('aria-pressed', 'false'); playButton.textContent = 'Play'; var playingMedia = mediaBox.querySelector('video'); if (playingMedia) playingMedia.pause(); return; }
    playButton.setAttribute('aria-pressed', 'true'); playButton.textContent = 'Pause';
    function advance() {
      if (playButton.getAttribute('aria-pressed') !== 'true') return;
      var currentRows = rowsOf(currentList()), index = currentRows.indexOf(active);
      if (index < 0 || index >= currentRows.length - 1) { active = currentRows[0]; } else { active = currentRows[index + 1]; }
      render(); var clip = mediaBox.querySelector('video'); if (clip) { clip.currentTime = 0; clip.play().catch(function () {}); }
      playTimer = setTimeout(advance, seconds(active) * 1000);
    }
    var firstClip = mediaBox.querySelector('video'); if (firstClip) firstClip.play().catch(function () {});
    playTimer = setTimeout(advance, seconds(active) * 1000);
  }
  form.addEventListener('focusin', function (event) { pick(event.target.closest('.segment-row')); });
  form.addEventListener('click', function (event) { var row = event.target.closest('.segment-row'); if (row) pick(row); if (event.target.closest('[role="tab"], .step-btn, [data-wizard-next], [data-wizard-back]')) schedule(); });
  form.addEventListener('input', schedule); form.addEventListener('change', schedule); form.addEventListener('scene:rows-changed', schedule); form.addEventListener('wizard:step', schedule);
  strip.addEventListener('click', function (event) { var dot = event.target.closest('button'); if (!dot) return; active = rowsOf(currentList())[Array.prototype.indexOf.call(strip.children, dot)]; render(); active.scrollIntoView({block:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'}); });
  scrubber.addEventListener('input', function () { active = rowsOf(currentList())[Number(scrubber.value)]; render(); });
  playButton.addEventListener('click', play);
  rail.querySelectorAll('[data-aspect]').forEach(function (button) { button.addEventListener('click', function () { stage.dataset.aspect = button.dataset.aspect; stage.style.aspectRatio = button.dataset.aspect.replace(':',' / '); rail.querySelectorAll('[data-aspect]').forEach(function (other) { other.setAttribute('aria-pressed', String(other === button)); }); }); });
  var safeButton = rail.querySelector('[data-safe-zones]'), safeOverlay = rail.querySelector('[data-safe-zone-overlay]');
  safeButton.addEventListener('click', function () { var visible = safeButton.getAttribute('aria-pressed') !== 'true'; safeButton.setAttribute('aria-pressed', String(visible)); safeOverlay.hidden = !visible; });
  form.addEventListener('change', function (event) { if (event.target.name === 'aspect') { var shape = form.querySelector('input[name="aspect"]:checked'); if (shape) { var button = rail.querySelector('[data-aspect="' + shape.value + '"]'); if (button) button.click(); } } });

  var dragging = null;
  form.querySelectorAll('.segment-rows').forEach(function (list) {
    list.querySelectorAll('.segment-row').forEach(function (row) { row.draggable = true; row.tabIndex = row.tabIndex < 0 ? 0 : row.tabIndex; });
    list.addEventListener('dragstart', function (event) { var row = event.target.closest('.segment-row'); if (!row) return; dragging = row; row.classList.add('dragging'); event.dataTransfer.effectAllowed = 'move'; try { event.dataTransfer.setData('text/plain', 'scene'); } catch (_) {} });
    list.addEventListener('dragover', function (event) { if (event.dataTransfer && Array.from(event.dataTransfer.types).includes('Files')) { event.preventDefault(); return; } if (!dragging) return; event.preventDefault(); var over = event.target.closest('.segment-row'); if (!over || over === dragging) return; var rows = rowsOf(list); list.insertBefore(dragging, rows.indexOf(over) > rows.indexOf(dragging) ? over.nextSibling : over); });
    list.addEventListener('drop', async function (event) {
      var row = event.target.closest('.segment-row');
      if (event.dataTransfer && event.dataTransfer.files.length && row) { event.preventDefault(); event.stopPropagation(); await uploadToRow(event.dataTransfer.files[0], row); }
      else if (dragging) { event.preventDefault(); active = dragging; dragging.classList.remove('dragging'); dragging = null; form.dispatchEvent(new Event('scene:rows-changed')); schedule(); }
    });
    list.addEventListener('dragend', function () { if (dragging) dragging.classList.remove('dragging'); dragging = null; form.dispatchEvent(new Event('scene:rows-changed')); schedule(); });
    list.addEventListener('keydown', function (event) { if (!event.altKey || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return; event.preventDefault(); move(event.target.closest('.segment-row'), event.key === 'ArrowUp' ? -1 : 1); });
  });
  async function uploadToRow(file, row) {
    if (!file || !/^image\/(jpeg|png|webp|gif)|^video\/(mp4|quicktime|webm)/i.test(file.type)) return;
    var status = rail.querySelector('[data-scene-timings]'); setText(status, 'Uploading ' + file.name + '…');
    var data = new FormData(); data.append('media', file);
    var select = row.querySelector('.seg-photo-select'), source = select ? select.value : ''; data.append('source_photo', source);
    try { var mediaNode=document.getElementById('collection-media'); if(mediaNode && source){var members=JSON.parse(mediaNode.textContent);var owner=Object.keys(members).find(function(key){return (members[key].media||[]).indexOf(source)>=0;});if(owner)data.append('member_slug',owner);} } catch(_) {}
    try {
      var csrf = document.querySelector('meta[name="csrf-token"]');
      var response = await fetch(form.dataset.sceneUploadUrl, {method:'POST',body:data,headers:{'X-CSRF-Token':csrf ? csrf.content : ''}});
      var result = await response.json(); if (!response.ok) throw new Error(result.error || 'Upload failed.');
      var name = result.name || result.filename; if (!name) throw new Error('Upload completed without a media filename.');
      form.querySelectorAll('.seg-photo-select').forEach(function (select) { if (!Array.from(select.options).some(function (option) { return option.value === name; })) select.add(new Option(name, name)); });
      if (!select) { var photo = row.querySelector('.seg-photo'), lang = row.parentElement.dataset.lang || 'en'; select = document.createElement('select'); select.className = 'seg-photo-select'; select.name = 'seg_photo_' + lang; select.setAttribute('aria-label','Photo for this line'); photo.appendChild(select); }
      if (!Array.from(select.options).some(function (option) { return option.value === name; })) select.add(new Option(name, name)); select.value = name;
      var photoBox = row.querySelector('.seg-photo'); var thumb = document.createElement(/\.(mp4|mov|m4v|webm)$/i.test(name) ? 'video' : 'img'); thumb.className='seg-thumb'; if (thumb.tagName==='VIDEO') {thumb.muted=true;thumb.playsInline=true;thumb.preload='metadata';} else {thumb.alt='Photo used for this line';} thumb.src=form.dataset.photoUrl.replace('__NAME__',encodeURIComponent(name)); var old=photoBox.querySelector('.seg-thumb'); if(old)old.replaceWith(thumb); else photoBox.prepend(thumb); select.dispatchEvent(new Event('change',{bubbles:true}));
      active=row; setText(status, 'Uploaded ' + file.name + ' and assigned it to this scene.'); schedule();
    } catch (error) { setText(status,error.message || 'Upload failed.'); }
  }
  form.addEventListener('keydown', function (event) { if (event.altKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) { var row=event.target.closest('.segment-row'); if(row){event.preventDefault();move(row,event.key==='ArrowUp'?-1:1);} return; } if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='s') {event.preventDefault();saveDraft();var saver=form.querySelector('#save-btn:not([hidden])');if(saver)saver.click();} if (event.ctrlKey && event.key==='Enter') {event.preventDefault();var preview=form.querySelector('[data-render-preview]');if(preview)preview.click();} if (event.code==='Space' && !/^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(event.target.tagName)) {event.preventDefault();play();} });

  var slug=form.dataset.productSlug || location.pathname.split('/').filter(Boolean).pop();
  var draftKey='reel-factory:build-draft:'+slug, initial=Date.now(), dirty=false, draftTimer;
  var banner=document.createElement('div'); banner.className='notice'; banner.hidden=true; banner.innerHTML='<div class="notice-body"><strong>Restore unsaved draft?</strong> <button type="button" class="button small" data-restore-build-draft>Restore unsaved draft</button> <button type="button" class="button small ghost" data-dismiss-build-draft>Dismiss</button></div>'; form.insertBefore(banner,form.firstChild);
  function snapshot() { return Array.from(form.querySelectorAll('input,select,textarea')).filter(function(field){return field.name && field.type!=='file' && field.name!=='_csrf_token';}).map(function(field,index){return {name:field.name,index:index,value:field.value,checked:field.checked};}); }
  function saveDraft() { clearTimeout(draftTimer); draftTimer=setTimeout(function(){try{localStorage.setItem(draftKey,JSON.stringify({savedAt:Date.now(),fields:snapshot()}));}catch(_){}},250); }
  try { var saved=JSON.parse(localStorage.getItem(draftKey)||'null'); if(saved && saved.savedAt>initial-86400000) banner.hidden=false; } catch(_){}
  banner.querySelector('[data-restore-build-draft]').addEventListener('click',function(){try{var saved=JSON.parse(localStorage.getItem(draftKey)||'{}');var fields=Array.from(form.querySelectorAll('input,select,textarea'));(saved.fields||[]).forEach(function(item){var field=fields[item.index];if(!field||field.name!==item.name)field=fields.find(function(candidate){return candidate.name===item.name;});if(!field||field.type==='file')return;if(field.type==='checkbox'||field.type==='radio')field.checked=item.checked;else field.value=item.value;});dirty=true;banner.hidden=true;schedule();form.dispatchEvent(new Event('change',{bubbles:true}));}catch(_){}});
  banner.querySelector('[data-dismiss-build-draft]').addEventListener('click',function(){banner.hidden=true;try{localStorage.removeItem(draftKey);}catch(_){}});
  form.addEventListener('input',function(event){if(!event.isTrusted)return;dirty=true;saveDraft();}); form.addEventListener('change',function(event){if(!event.isTrusted)return;dirty=true;saveDraft();});
  form.addEventListener('submit',function(){dirty=false;try{localStorage.removeItem(draftKey);}catch(_){}});
  window.addEventListener('beforeunload',function(event){if(dirty){event.preventDefault();event.returnValue='';}});

  var hooksButton=form.querySelector('[data-generate-hooks]'), hookPanel=form.querySelector('[data-hook-panel]'), hookStatus=form.querySelector('[data-hook-status]');
  if(hooksButton)hooksButton.addEventListener('click',async function(){var list=currentList(),rows=rowsOf(list),lang=list && list.dataset.lang || 'en';if(!rows.length){hookStatus.textContent='Write a script before generating hooks.';return;}hooksButton.disabled=true;hookStatus.textContent='Generating three Scene 1 openings…';try{var segments=rows.map(function(row){return {role:(row.querySelector('select[name*="seg_role_"]')||{}).value||'custom',vo:(row.querySelector('textarea[name*="seg_vo_"]')||{}).value||'',overlay:(row.querySelector('input[name*="seg_overlay_"]')||{}).value||'',photo:(row.querySelector('.seg-photo-select')||{}).value||''};});var writer=(form.querySelector('input[name="script"]:checked')||{}).value||'template';var csrf=document.querySelector('meta[name="csrf-token"]');var response=await fetch(form.dataset.hookUrl,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf?csrf.content:''},body:JSON.stringify({lang:lang,count:3,writer:writer,segments:segments})});var result=await response.json();if(!response.ok)throw new Error(result.error||'Could not generate hooks.');var variants=result.hooks||result.variants||[];hookPanel.replaceChildren();variants.slice(0,3).forEach(function(hook,index){var card=document.createElement('article');card.className='card';var voice=hook.vo||hook.voice||hook.voice_says||'';var caption=hook.overlay||hook.caption||hook.on_screen||'';var title=document.createElement('h3');title.textContent='Hook '+(index+1);var line=document.createElement('p');line.textContent=voice;var cap=document.createElement('p');cap.textContent=caption;var apply=document.createElement('button');apply.type='button';apply.className='button small';apply.textContent='Apply to Scene 1';apply.addEventListener('click',function(){var first=rowsOf(list)[0];if(!first)return;first.querySelector('textarea[name*="seg_vo_"]').value=voice;first.querySelector('input[name*="seg_overlay_"]').value=caption;first.querySelector('textarea[name*="seg_vo_"]').dispatchEvent(new Event('input',{bubbles:true}));first.querySelector('input[name*="seg_overlay_"]').dispatchEvent(new Event('input',{bubbles:true}));hookStatus.textContent='Applied hook '+(index+1)+' to Scene 1.';});card.append(title,line,cap,apply);hookPanel.appendChild(card);});hookPanel.hidden=false;hookStatus.textContent=variants.length?'Choose a Scene 1 opening. Later scenes stay as written.':'No hooks were returned.';}catch(error){hookStatus.textContent=error.message||'Could not generate hooks.';}finally{hooksButton.disabled=false;}});

  document.querySelectorAll('[data-reveal-output]').forEach(function(button){button.addEventListener('click',async function(){button.disabled=true;try{var csrf=document.querySelector('meta[name="csrf-token"]');var response=await fetch('/outputs/reveal',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':csrf?csrf.content:''},body:JSON.stringify({slug:slug,filename:button.dataset.revealOutput})});var result=await response.json();if(!response.ok)throw new Error(result.error||'Could not reveal this output.');button.textContent='Revealed';}catch(error){button.textContent=error.message||'Reveal failed';}finally{button.disabled=false;}});});
  document.querySelectorAll('[data-copy-path]').forEach(function(button){button.addEventListener('click',async function(){var path=button.dataset.copyPath.replaceAll('/', '\\');try{await navigator.clipboard.writeText(path);button.textContent='Path copied';}catch(_){button.textContent=path;}});});

  var initiallyChecked=form.querySelector('input[name="aspect"]:checked');if(initiallyChecked){var initialButton=rail.querySelector('[data-aspect="'+initiallyChecked.value+'"]');if(initialButton)initialButton.click();}
  new MutationObserver(schedule).observe(form,{subtree:true,childList:true,attributes:true,attributeFilter:['src']});
  render();
})();
