/* Rate boxes in bps (inputs with data-rate-check): warn when the number looks like a percentage typed into a bps
   box (under 0.5 bps, e.g. 0.03 meant as 0.03% = 3 bps) or is unusually high (over 100 bps = 1% p.a.).
   The warning shows under the box while typing; on Save the person is asked to confirm. It never blocks. */
(function () {
  const LOW = 0.5, HIGH = 100;
  const pct = v => (v / 100).toLocaleString('en-AU', { minimumFractionDigits: 2, maximumFractionDigits: 6 });

  function problem(input) {
    const v = parseFloat(input.value);
    if (isNaN(v) || v === 0) return '';
    if (v < LOW) {
      const meant = +(v * 100).toFixed(4);
      return `${v} bps is only ${pct(v)}% p.a. – if you meant ${v}%, type ${meant} bps.`;
    }
    if (v > HIGH) return `${v} bps is ${pct(v)}% p.a. – much higher than usual. Check it's in bps.`;
    return '';
  }

  function show(input) {
    let warn = input.parentNode.querySelector('.rate-warn');
    const text = problem(input);
    if (!text) { if (warn) warn.remove(); return ''; }
    if (!warn) {
      warn = document.createElement('span');
      warn.className = 'rate-warn';
      warn.setAttribute('role', 'alert');
      input.insertAdjacentElement('afterend', warn);
    }
    warn.textContent = '⚠ ' + text;
    return text;
  }

  document.addEventListener('input', e => { if (e.target.matches('[data-rate-check]')) show(e.target); });
  // values filled in by a script (opening a saved change) don't fire "input"
  document.addEventListener('focusout', e => { if (e.target.matches('[data-rate-check]')) show(e.target); });
  window.checkRates = root => (root || document).querySelectorAll('[data-rate-check]').forEach(show);

  document.addEventListener('submit', e => {
    const form = e.target;
    if (e.submitter && e.submitter.value === 'delete') return;
    for (const input of form.querySelectorAll('[data-rate-check]')) {
      const text = show(input);
      if (text && !confirm(text + '\n\nSave it as ' + input.value + ' bps anyway?')) {
        e.preventDefault();
        e.stopImmediatePropagation();
        input.focus(); input.select();
        return;
      }
    }
  }, true);
})();
