// Guard accidental double-clicks while keeping every workflow usable without JS.
document.querySelectorAll('.growth-workspace button[data-fill-angle]').forEach(function (button) {
  button.hidden = false;
  button.addEventListener('click', function () {
    var box = document.querySelector('.growth-brief-entry textarea[name="angle"]');
    if (!box) return;
    box.value = button.getAttribute('data-fill-angle') || '';
    box.focus();
  });
});
document.querySelectorAll('.growth-workspace form').forEach(function (form) {
  form.addEventListener('submit', function (event) {
    if (event.defaultPrevented) return;
    if (form.dataset.submitting) { event.preventDefault(); return; }
    if (event.__reelEnhanced) return;
    form.dataset.submitting = 'true';
    var button = event.submitter;
    if (button) {
      button.dataset.prevLabel = button.textContent;
      button.disabled = true;
      button.textContent = 'Working…';
    }
  });
});
window.addEventListener('pageshow', function (event) {
  if (!event.persisted) return;
  document.querySelectorAll('.growth-workspace button[data-fill-angle]').forEach(function (button) {
  button.hidden = false;
  button.addEventListener('click', function () {
    var box = document.querySelector('.growth-brief-entry textarea[name="angle"]');
    if (!box) return;
    box.value = button.getAttribute('data-fill-angle') || '';
    box.focus();
  });
});
document.querySelectorAll('.growth-workspace form').forEach(function (form) {
    delete form.dataset.submitting;
    form.querySelectorAll('button[data-prev-label]').forEach(function (btn) {
      btn.disabled = false;
      btn.textContent = btn.dataset.prevLabel;
      delete btn.dataset.prevLabel;
    });
  });
});
