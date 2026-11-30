/* Filters apply straight away: picking from a dropdown reloads the page with the new filter.
 * The search box applies when you press Enter, click away from it, or clear it with its ×. */
(function () {
  document.querySelectorAll('form.filters').forEach(form => {
    if ((form.method || 'get').toLowerCase() !== 'get') return;
    let sent = false;
    const send = () => {
      if (sent) return;
      sent = true;
      form.classList.add('busy');
      form.requestSubmit ? form.requestSubmit() : form.submit();
    };
    form.querySelectorAll('select').forEach(s => s.addEventListener('change', send));
    form.querySelectorAll('input[type=search], input[type=text]').forEach(i => {
      const start = i.value;
      i.addEventListener('change', () => { if (i.value !== start) send(); });   // Enter or clicking away
      i.addEventListener('search', () => { if (i.value === '' && start !== '') send(); });   // the × in the box
    });
  });
})();
