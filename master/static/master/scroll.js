/* Scrolling tables: the scroll bar starts below the header row, not beside it.
   The header's height is measured (one line on the Tracker, two on Portfolio coverage) and given to the scroll bar's
   track as a top margin through --head-h (see .scroll::-webkit-scrollbar-track in app.css). */
(function () {
  function fit(box) {
    const head = box.querySelector('thead');
    const h = head ? Math.round(head.getBoundingClientRect().height) : 0;
    if (box.style.getPropertyValue('--head-h') === h + 'px') return;
    box.style.setProperty('--head-h', h + 'px');
    // the browser only redraws a scroll bar's track when the box's overflow changes
    box.style.overflow = 'hidden';
    void box.offsetHeight;
    box.style.overflow = '';
  }
  function fitAll() { document.querySelectorAll('.scroll').forEach(fit); }
  document.addEventListener('DOMContentLoaded', fitAll);
  window.addEventListener('load', fitAll);           // after web fonts, which can change the header's height
  window.addEventListener('resize', fitAll);
  // tables put on the page later (e.g. the Tracker row pop-up)
  new MutationObserver(() => fitAll()).observe(document.documentElement, { childList: true, subtree: true });
})();
