/* SmartTrack UI helpers — progressive enhancement only. Every form also works without JavaScript. */
(function () {
  'use strict';
  var store = {
    get: function (k) { try { return JSON.parse(sessionStorage.getItem(k) || 'null'); } catch (e) { return null; } },
    set: function (k, v) { try { sessionStorage.setItem(k, JSON.stringify(v)); } catch (e) {} },
    del: function (k) { try { sessionStorage.removeItem(k); } catch (e) {} }
  };

  function openDialog(d) { if (d && !d.open) { if (d.showModal) d.showModal(); else d.setAttribute('open', ''); var f = d.querySelector('input:not([type=hidden]),select,textarea'); if (f) f.focus(); } }
  function closeDialog(d) { if (d && d.open) { if (d.close) d.close(); else d.removeAttribute('open'); } }

  function applyDialogValues(dialog, trigger) {
    Array.prototype.forEach.call(trigger.attributes, function (attr) {
      if (attr.name.indexOf('data-set-') !== 0) return;
      var key = attr.name.slice(9);
      var field = dialog.querySelector('[name="' + key + '"]');
      var label = dialog.querySelector('[data-text="' + key + '"]');
      if (field && 'value' in field) field.value = attr.value;
      else if (label) label.textContent = attr.value;
    });
  }

  /* Sidebar on small screens */
  document.addEventListener('click', function (e) {
    var t = e.target.closest('[data-nav-toggle]');
    if (t) { document.body.classList.toggle('nav-open'); t.setAttribute('aria-expanded', document.body.classList.contains('nav-open')); return; }
    if (e.target.closest('[data-nav-close]')) document.body.classList.remove('nav-open');
  });

  /* Dialogs: <button data-open="dialog-id">, <button data-close> */
  document.addEventListener('click', function (e) {
    var o = e.target.closest('[data-open]');
    if (o) {
      e.preventDefault();
      var d = document.getElementById(o.getAttribute('data-open'));
      if (d) {
        applyDialogValues(d, o);
        openDialog(d);
      }
      closeMenus();
      return;
    }
    if (e.target.closest('[data-close]')) { e.preventDefault(); closeDialog(e.target.closest('dialog')); }
  });
  document.addEventListener('click', function (e) {
    if (e.target.tagName === 'DIALOG' && e.target.classList.contains('modal')) {
      var r = e.target.getBoundingClientRect();
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) closeDialog(e.target);
    }
  });

  /* Action menus (<details class="menu">): close on outside click / Escape */
  function closeMenus(except) {
    document.querySelectorAll('details.menu[open]').forEach(function (m) { if (m !== except) m.removeAttribute('open'); });
  }
  document.addEventListener('click', function (e) { closeMenus(e.target.closest('details.menu')); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') { closeMenus(); document.body.classList.remove('nav-open'); } });

  /* Confirmation dialog for destructive actions: <form data-confirm="Text" data-confirm-label="Delete"> */
  var pending = null;
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (f.hasAttribute('data-confirm') && !f.__confirmed) {
      e.preventDefault();
      var d = document.getElementById('confirm-dialog');
      if (!d) { if (window.confirm(f.getAttribute('data-confirm'))) { f.__confirmed = true; f.submit(); } return; }
      d.querySelector('[data-confirm-text]').textContent = f.getAttribute('data-confirm');
      var ok = d.querySelector('[data-confirm-ok]');
      // The default label is rendered by the server in the interface language.
      if (!ok.hasAttribute('data-default-label')) ok.setAttribute('data-default-label', ok.textContent);
      ok.textContent = f.getAttribute('data-confirm-label') || ok.getAttribute('data-default-label');
      ok.className = 'btn ' + (f.hasAttribute('data-confirm-safe') ? 'primary' : 'danger-solid');
      pending = f; openDialog(d); return;
    }
    if (e.defaultPrevented) return;   // another handler (e.g. the attendance confirmation) stopped this submit
    // Remember entered values so they survive a validation error round-trip.
    if (f.id && f.hasAttribute('data-persist')) {
      var data = {};
      Array.prototype.forEach.call(f.elements, function (el) {
        if (!el.name || el.name === 'csrf_token' || el.type === 'password' || el.type === 'file' || el.type === 'hidden' || el.type === 'submit') return;
        if (el.type === 'checkbox') data[el.name] = el.checked; else data[el.name] = el.value;
      });
      var context = {};
      if (f.dataset.retryFields) {
        f.dataset.retryFields.split(' ').forEach(function (name) {
          context[name] = f.elements[name].value;
        });
      }
      store.set('st-form', { id: f.id, data: data, path: location.pathname, context: context });
    }
    var b = e.submitter || f.querySelector('button[type=submit],button:not([type])');
    if (b && !b.hasAttribute('data-no-loading')) {
      // Keep the clicked button's name/value even though it becomes inactive.
      if (b.name) { var h = document.createElement('input'); h.type = 'hidden'; h.name = b.name; h.value = b.value; f.appendChild(h); }
      setTimeout(function () { b.classList.add('is-loading'); }, 0);
    }
  });
  document.addEventListener('click', function (e) {
    if (e.target.closest('[data-confirm-ok]') && pending) {
      var f = pending; pending = null; f.__confirmed = true; closeDialog(document.getElementById('confirm-dialog'));
      if (f.requestSubmit) f.requestSubmit(); else f.submit();
    }
  });

  /* Client-side table search: <input data-filter="#table-id"> */
  document.addEventListener('input', function (e) {
    var sel = e.target.getAttribute && e.target.getAttribute('data-filter');
    if (!sel) return;
    var q = e.target.value.trim().toLowerCase(), table = document.querySelector(sel), shown = 0;
    if (!table) return;
    table.querySelectorAll('tbody tr[data-row]').forEach(function (tr) {
      var hit = !q || tr.textContent.toLowerCase().indexOf(q) !== -1; tr.hidden = !hit; if (hit) shown++;
    });
    var none = table.querySelector('tr[data-no-match]'); if (none) none.hidden = shown !== 0;
  });

  /* Select-all checkboxes: <input type=checkbox data-check-all=".row-check"> */
  document.addEventListener('change', function (e) {
    var sel = e.target.getAttribute && e.target.getAttribute('data-check-all');
    if (sel) document.querySelectorAll(sel).forEach(function (c) { c.checked = e.target.checked; });
  });

  /* Auto-submit selects in filter bars */
  document.addEventListener('change', function (e) { if (e.target.hasAttribute && e.target.hasAttribute('data-autosubmit')) e.target.form.submit(); });

  /* After a validation error: restore the last form's input and reopen its dialog. */
  document.addEventListener('DOMContentLoaded', function () {
    var saved = store.get('st-form');
    store.del('st-form');
    var failed = document.querySelector('.flash .alert:not(.good)');
    var form = saved && failed && document.getElementById(saved.id);
    if (form) {
      var dialog = form.closest('dialog');
      var restore = true;
      if (form.dataset.retryFields) {
        // Use the current page's edit button to restore labels and IDs. If the grade version
        // changed in the meantime, the teacher must reopen Edit and review the new value.
        var fields = form.dataset.retryFields.split(' ');
        var trigger = saved.path === location.pathname && saved.context && dialog &&
          Array.from(document.querySelectorAll('[data-open="' + dialog.id + '"]')).find(function (button) {
            return fields.every(function (name) {
              return saved.context[name] && button.getAttribute('data-set-' + name) === saved.context[name];
            });
          });
        restore = Boolean(trigger);
        if (trigger) applyDialogValues(dialog, trigger);
      }
      if (restore) {
        Object.keys(saved.data).forEach(function (key) {
          var field = form.elements[key];
          if (!field || field.type === 'hidden') return;
          if (field.type === 'checkbox') field.checked = !!saved.data[key];
          else if (field.value !== undefined) field.value = saved.data[key];
        });
        if (dialog) openDialog(dialog);
      }
    }
    var auto = document.querySelector('dialog[data-autoopen]'); if (auto) openDialog(auto);
    // Attendance register (edit mode): warn before leaving with unsaved marks; confirm the summary before saving.
    var af = document.querySelector('form[data-att-form]');
    if (af) {
      var dirty = false, leaving = false, dlg = af.querySelector('#att-confirm');
      af.addEventListener('change', function () { dirty = true; });
      window.addEventListener('beforeunload', function (e) { if (dirty && !leaving) { e.preventDefault(); e.returnValue = ''; } });
      document.querySelectorAll('[data-att-cancel]').forEach(function (a) { a.addEventListener('click', function () { leaving = true; }); });
      var counts = function () {
        var k = { total: 0, present: 0, absent: 0, excused: 0, unmarked: 0 };
        af.querySelectorAll('tr[data-student]').forEach(function (tr) {
          k.total++; var c = tr.querySelector('input[type=radio]:checked'); if (c) k[c.value]++; else k.unmarked++;
        });
        return k;
      };
      af.addEventListener('submit', function (e) {
        if (af.dataset.confirmed) { leaving = true; return; }
        e.preventDefault();
        var k = counts();
        dlg.querySelectorAll('[data-k]').forEach(function (dd) { dd.textContent = k[dd.getAttribute('data-k')]; });
        var missing = af.hasAttribute('data-require-all') && k.unmarked > 0;
        dlg.querySelector('[data-unmarked-note]').hidden = !(k.unmarked > 0 && !missing);
        dlg.querySelector('[data-missing-note]').hidden = !missing;
        dlg.querySelector('[data-att-confirm]').disabled = missing || k.unmarked === k.total;
        openDialog(dlg);
      });
      dlg.querySelector('[data-att-back]').addEventListener('click', function () { dlg.close(); });
      dlg.querySelector('[data-att-confirm]').addEventListener('click', function () { af.dataset.confirmed = '1'; leaving = true; dlg.close(); af.requestSubmit ? af.requestSubmit() : af.submit(); });
      document.querySelectorAll('[data-att-nav]').forEach(function (el) {
        var guard = function (e) { if (dirty && !window.confirm(af.getAttribute('data-leave-msg'))) { e.preventDefault(); e.stopImmediatePropagation(); if (el.tagName !== 'A') el.form.reset(); } else leaving = true; };
        el.addEventListener(el.tagName === 'A' ? 'click' : 'change', guard, true);
      });
    }
  });
})();

/* AI Assistant: fetch-based chat with a thinking indicator. Answers are rendered on the server (escaped HTML from
   assistant.render) and links come from the server's allowlist; nothing here builds HTML from user text. */
(function () {
  var form = document.getElementById('ai-form');
  if (!form) return;
  var text = document.getElementById('ai-text'), log = document.getElementById('ai-log');
  var send = form.querySelector('.ai-send'), empty = document.getElementById('ai-empty'), end = document.getElementById('chat-end');
  var busy = false;
  function fit() { text.style.height = 'auto'; text.style.height = Math.min(text.scrollHeight, 220) + 'px'; }
  function update() { send.disabled = busy || !text.value.trim(); }
  function scroll() { log.scrollTop = log.scrollHeight; }
  function bubble(kind) {
    var row = document.createElement('div'); row.className = 'ai-msg ' + kind;
    var b = document.createElement('div'); b.className = 'ai-bubble'; row.appendChild(b);
    log.insertBefore(row, end); if (empty) empty.hidden = true; return b;
  }
  text.addEventListener('input', function () { fit(); update(); });
  text.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!send.disabled) form.requestSubmit(); }
  });
  document.querySelectorAll('[data-ai-suggest]').forEach(function (b) {
    b.addEventListener('click', function () { text.value = b.textContent.trim(); fit(); update(); form.requestSubmit(); });
  });
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    var msg = text.value.trim();
    if (!msg || busy) return;
    busy = true; update();
    bubble('user').textContent = msg;
    var thinking = bubble('bot'); thinking.classList.add('thinking');
    thinking.innerHTML = '<span></span><span></span><span></span>';
    thinking.setAttribute('aria-label', '…');
    var data = new FormData(form);
    text.value = ''; fit(); scroll();
    fetch(form.action, { method: 'POST', body: data, headers: { 'Accept': 'application/json' }, credentials: 'same-origin' })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (res) {
        thinking.classList.remove('thinking'); thinking.removeAttribute('aria-label');
        if (!res.ok || res.j.error) { thinking.textContent = res.j.error || form.dataset.error; return; }
        thinking.innerHTML = res.j.html;                       // escaped on the server
        if (res.j.links && res.j.links.length) {
          var box = document.createElement('div'); box.className = 'ai-links';
          res.j.links.forEach(function (l) {
            if (typeof l.href !== 'string' || l.href.charAt(0) !== '/' || l.href.charAt(1) === '/') return;
            var a = document.createElement('a'); a.className = 'btn sm'; a.href = l.href; a.textContent = l.label; box.appendChild(a);
          });
          thinking.appendChild(box);
        }
      })
      .catch(function () { thinking.classList.remove('thinking'); thinking.textContent = form.dataset.error; })
      .then(function () { busy = false; update(); scroll(); text.focus(); });
  });
  fit(); update(); scroll();
})();

// Chart values on tap (phones have no hover): elements with data-tip inside a chart show a small tooltip.
(function () {
  var tip = null;
  function hide() { if (tip) { tip.remove(); tip = null; } }
  document.addEventListener('click', function (e) {
    var t = e.target.closest && e.target.closest('.chart [data-tip]');
    hide();
    if (!t) return;
    tip = document.createElement('div');
    tip.className = 'chart-tip';
    tip.setAttribute('role', 'status');
    tip.textContent = t.getAttribute('data-tip');
    document.body.appendChild(tip);
    var r = t.getBoundingClientRect();
    var left = Math.max(8, Math.min(r.left + r.width / 2 - tip.offsetWidth / 2, window.innerWidth - tip.offsetWidth - 8));
    var top = r.top - tip.offsetHeight - 8;
    tip.style.left = left + 'px';
    tip.style.top = (top < 8 ? r.bottom + 8 : top) + 'px';
  });
  window.addEventListener('scroll', hide, { passive: true });
})();
