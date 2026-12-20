// NOVA website: platform tabs (the page works without this script: all panels are shown)
function pickPlatform(ua, touch) {
  if (/Android|iPhone|iPad|iPod|Mobile/i.test(ua)) return null;   // phones and tablets: keep the first tab
  if (/Mac/.test(ua) && touch) return null;                       // iPadOS Safari desktop mode reports a Mac UA
  return /Windows/.test(ua) ? 'win' : /Mac/.test(ua) ? 'mac' : /Linux/.test(ua) ? 'linux' : null;
}
document.documentElement.classList.remove('js-off');
document.querySelectorAll('.tabs').forEach(function (box) {
  var tabs = box.querySelectorAll('[role="tab"]');
  function show(tab) {
    tabs.forEach(function (t) {
      var on = t === tab;
      t.setAttribute('aria-selected', on ? 'true' : 'false');
      t.tabIndex = on ? 0 : -1;
      var panel = document.getElementById(t.getAttribute('aria-controls'));
      if (panel) panel.hidden = !on;
    });
  }
  tabs.forEach(function (t, i) {
    t.addEventListener('click', function () { show(t); });
    t.addEventListener('keydown', function (e) {
      var n = null;
      if (e.key === 'ArrowRight') n = tabs[(i + 1) % tabs.length];
      else if (e.key === 'ArrowLeft') n = tabs[(i - 1 + tabs.length) % tabs.length];
      else if (e.key === 'Home') n = tabs[0];
      else if (e.key === 'End') n = tabs[tabs.length - 1];
      if (!n) return;
      e.preventDefault();
      n.focus(); show(n);
    });
  });
  // pre-select the visitor's platform
  var pick = pickPlatform(navigator.userAgent, (navigator.maxTouchPoints || 0) > 1);
  var start = pick && box.querySelector('[data-os="' + pick + '"]');
  show(start || tabs[0]);
});
