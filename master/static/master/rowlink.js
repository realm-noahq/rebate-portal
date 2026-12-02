/* Table rows with data-href open that page when clicked anywhere (or Enter when the row has focus).
   Links and buttons inside the row still do their own thing. */
document.addEventListener('click', e => {
  const tr = e.target.closest('tr[data-href]');
  if (!tr || e.target.closest('a, button, input, select, textarea, label')) return;
  if (e.ctrlKey || e.metaKey) window.open(tr.dataset.href, '_blank'); else location.href = tr.dataset.href;
});
document.addEventListener('keydown', e => {
  const tr = e.target.closest && e.target.closest('tr[data-href]');
  if (tr && e.key === 'Enter' && e.target === tr) location.href = tr.dataset.href;
});
