/* Right-click menu for the Reference data lists.
 *
 * Right-click a row: Edit, View history, Delete (this row, or every ticked row if you right-clicked a ticked one),
 * Add new. It reads everything from the page – the row's own link, the Add link and the Delete button – so it works
 * on every list without extra set-up. Escape, scrolling or clicking elsewhere closes it.
 */
(function () {
  const table = document.getElementById('result_list');
  if (!table) return;

  const addLink = document.querySelector('.rh-actions .rh-add');
  const deleteBtn = document.querySelector('.rh-actions .rh-delete');   // hidden; only the menu uses it
  const menu = document.createElement('div');
  menu.className = 'rh-menu';
  menu.setAttribute('role', 'menu');
  menu.hidden = true;
  document.body.appendChild(menu);

  function close() { menu.hidden = true; table.querySelectorAll('tr.rh-menu-row').forEach(r => r.classList.remove('rh-menu-row')); }

  function item(label, onClick, cls) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'rh-menu-item' + (cls ? ' ' + cls : '');
    b.setAttribute('role', 'menuitem');
    b.textContent = label;
    b.addEventListener('click', () => { close(); onClick(); });
    return b;
  }

  function sep() { const d = document.createElement('div'); d.className = 'rh-menu-sep'; return d; }

  function setTicks(boxes) {
    // tick exactly these rows, then let Django's own script update its counter
    table.querySelectorAll('tbody input.action-select').forEach(c => {
      const want = boxes.includes(c);
      if (c.checked !== want) c.click();
    });
  }

  table.addEventListener('contextmenu', e => {
    const row = e.target.closest('tbody tr');
    if (!row) return;
    const link = row.querySelector('th a, td a');
    const box = row.querySelector('input.action-select');
    if (!link) return;
    e.preventDefault();

    const ticked = [...table.querySelectorAll('tbody input.action-select:checked')];
    const many = box && box.checked && ticked.length > 1;
    const name = link.textContent.trim();

    menu.replaceChildren();
    const head = document.createElement('div');
    head.className = 'rh-menu-head';
    head.textContent = many ? ticked.length + ' rows ticked' : name;
    menu.appendChild(head);
    if (!many) {
      menu.appendChild(item('Edit', () => { window.location = link.href; }));
      menu.appendChild(item('View history', () => {
        const u = new URL(link.href, window.location.href);
        u.pathname = u.pathname.replace(/\/change\/?$/, '/history/');
        window.location = u.toString();
      }));
    }
    if (deleteBtn && box) {
      menu.appendChild(item(many ? 'Delete ' + ticked.length + ' ticked rows…' : 'Delete…', () => {
        setTicks(many ? ticked : [box]);
        deleteBtn.click();   // goes to the usual "Are you sure?" page
      }, 'danger'));
    }
    if (addLink) {
      menu.appendChild(sep());
      menu.appendChild(item('Add new', () => { window.location = addLink.href; }));
    }

    row.classList.add('rh-menu-row');
    menu.hidden = false;
    const w = menu.offsetWidth, h = menu.offsetHeight;
    menu.style.left = Math.min(e.clientX, window.innerWidth - w - 8) + 'px';
    menu.style.top = Math.min(e.clientY, window.innerHeight - h - 8) + 'px';
    menu.querySelector('.rh-menu-item').focus();
  });

  document.addEventListener('click', e => { if (!menu.contains(e.target)) close(); });
  document.addEventListener('keydown', e => {
    if (menu.hidden) return;
    if (e.key === 'Escape') close();
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const items = [...menu.querySelectorAll('.rh-menu-item')];
      const i = items.indexOf(document.activeElement);
      items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
    }
  });
  window.addEventListener('scroll', close, true);
  window.addEventListener('resize', close);
})();
