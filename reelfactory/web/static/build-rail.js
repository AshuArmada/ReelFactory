/* Build page rail: keeps the small 9:16 preview in step with the scene row
   being edited. Purely a mirror — it reads the row's own thumbnail and
   "On screen" field and never writes to the form, so nothing it does can
   change what gets built. Without JS the rail shows the first scene. */
(function () {
  var form = document.getElementById('build-form');
  var rail = form && form.querySelector('[data-rail-preview]');
  if (!rail) return;

  var mediaBox = rail.querySelector('[data-rail-media]');
  var overlay = rail.querySelector('[data-rail-overlay]');
  var sceneNo = rail.querySelector('[data-rail-scene]');
  var total = rail.querySelector('[data-rail-total]');
  var strip = rail.querySelector('[data-rail-strip]');
  var active = null;
  var queued = false;

  /* The list currently on screen: the visible language tab of the editor. */
  function currentList() {
    var lists = Array.from(form.querySelectorAll('.segment-rows'));
    return lists.find(function (list) { return list.offsetParent !== null; }) || lists[0] || null;
  }

  function rowsOf(list) {
    return list ? Array.from(list.children).filter(function (li) { return li.classList.contains('segment-row'); }) : [];
  }

  function showMedia(row) {
    var thumb = row.querySelector('.seg-thumb');
    var src = thumb && (thumb.currentSrc || thumb.src || thumb.getAttribute('src'));
    var current = mediaBox.firstElementChild;
    if (!src) { mediaBox.replaceChildren(); return; }
    if (current && current.getAttribute('src') === src) return;
    var node = document.createElement(thumb.tagName === 'VIDEO' ? 'video' : 'img');
    if (node.tagName === 'VIDEO') { node.muted = true; node.playsInline = true; node.preload = 'metadata'; }
    else node.alt = '';
    node.src = src;
    mediaBox.replaceChildren(node);
  }

  /* Only touch the DOM on a real change: the observer below watches this
     form, so an unconditional write would wake it again every frame. */
  function setText(node, text) { if (node.textContent !== text) node.textContent = text; }

  function render() {
    queued = false;
    var rows = rowsOf(currentList());
    if (!rows.length) return;
    if (rows.indexOf(active) < 0) active = rows[0];
    var index = rows.indexOf(active);

    form.querySelectorAll('.segment-row.is-active').forEach(function (row) {
      if (row !== active) row.classList.remove('is-active');
    });
    active.classList.add('is-active');

    showMedia(active);
    var text = active.querySelector('input[name*="seg_overlay_"]');
    setText(overlay, text ? text.value : '');
    setText(sceneNo, String(index + 1));
    setText(total, String(rows.length));

    if (strip.children.length !== rows.length) {
      strip.replaceChildren();
      rows.forEach(function (_, i) {
        var dot = document.createElement('button');
        dot.type = 'button';
        dot.setAttribute('aria-label', 'Show scene ' + (i + 1));
        strip.appendChild(dot);
      });
    }
    Array.from(strip.children).forEach(function (dot, i) {
      var state = String(i === index);
      if (dot.getAttribute('aria-current') !== state) dot.setAttribute('aria-current', state);
    });
  }

  /* Several events can land in one frame (a photo select fires change, the
     thumbnail swap follows); draw once, after the page's own handlers ran. */
  function schedule() {
    if (queued) return;
    queued = true;
    requestAnimationFrame(render);
  }

  function pick(row) {
    if (!row || row === active) return;
    active = row;
    schedule();
  }

  form.addEventListener('focusin', function (event) { pick(event.target.closest('.segment-row')); });
  form.addEventListener('click', function (event) {
    var row = event.target.closest('.segment-row');
    if (row) pick(row);
    if (event.target.closest('[role="tab"], .step-btn, [data-wizard-next], [data-wizard-back]')) schedule();
  });
  form.addEventListener('input', schedule);
  form.addEventListener('change', schedule);
  form.addEventListener('scene:rows-changed', schedule);
  form.addEventListener('wizard:step', schedule);

  strip.addEventListener('click', function (event) {
    var dot = event.target.closest('button');
    if (!dot) return;
    var row = rowsOf(currentList())[Array.prototype.indexOf.call(strip.children, dot)];
    if (!row) return;
    active = row;
    render();
    row.scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  });

  /* Rows can also change without a form event (scene editor applying new
     media, reorder buttons moving nodes). */
  new MutationObserver(function (records) {
    if (records.some(function (r) { return !rail.contains(r.target); })) schedule();
  }).observe(form, { subtree: true, childList: true, attributes: true, attributeFilter: ['src'] });

  render();
})();
