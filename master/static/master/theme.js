/* Light / dark mode. Loaded in <head> on every page (app tabs and Reference data) so the theme is set before the page
   is drawn. The choice is kept in this browser; until someone picks one, the computer's own setting is used. */
(function () {
  const KEY = 'rh-theme';
  const root = document.documentElement;
  function saved() { try { return localStorage.getItem(KEY); } catch (e) { return null; } }
  function system() { return window.matchMedia && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'; }
  function apply(theme) {
    root.dataset.theme = theme;
    document.querySelectorAll('.theme-toggle').forEach(b => {
      const dark = theme === 'dark';
      b.setAttribute('aria-pressed', dark);
      b.title = dark ? 'Switch to light mode' : 'Switch to dark mode';
      b.setAttribute('aria-label', b.title);
    });
  }
  apply(saved() || system());

  // follow the computer's setting while nobody has picked a mode here
  if (window.matchMedia) {
    matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => { if (!saved()) apply(system()); });
  }
  document.addEventListener('DOMContentLoaded', () => {
    apply(root.dataset.theme);
    document.addEventListener('click', e => {
      if (!e.target.closest('.theme-toggle')) return;
      const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(KEY, next); } catch (err) { /* private window: still switches for this page */ }
      apply(next);
    });
  });
})();
