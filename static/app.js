/* WMS IMG v3 - comportamiento de formularios */
(function () {
  const CAT = window.CATALOG || [];
  const LOCS = window.LOCATIONS || [];
  const fmt = (n) => Number(n || 0).toLocaleString('es-PE', { maximumFractionDigits: 2 });
  const byId = (id) => document.getElementById(id);

  function findProduct(value) {
    const v = (value || '').trim().toLowerCase();
    if (!v) return null;
    return CAT.find(p => p.code.toLowerCase() === v || (p.barcode && p.barcode.toLowerCase() === v) ||
      `${p.code} — ${p.desc}`.toLowerCase() === v) || null;
  }

  // Selector de articulo: campo con lista + id oculto. Admite lector de codigo de barras.
  document.querySelectorAll('[data-picker]').forEach(input => {
    const hidden = byId(input.dataset.picker);
    const update = () => {
      const p = findProduct(input.value);
      hidden.value = p ? p.id : '';
      input.setCustomValidity(p || !input.value ? '' : 'Selecciona un artículo de la lista');
      document.dispatchEvent(new CustomEvent('product:change', { detail: p }));
    };
    input.addEventListener('input', update);
    input.addEventListener('change', update);
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); update(); } });
    if (hidden.value) {
      const p = CAT.find(x => String(x.id) === String(hidden.value));
      if (p) { input.value = `${p.code} — ${p.desc}`; setTimeout(update, 0); }
    }
  });

  function infoHTML(p) {
    if (!p) return '<span class="muted">Escanea o escribe el código del artículo para ver su stock.</span>';
    const chips = p.locs.map(l => `<span class="chip"><b>${l.code}</b>: ${fmt(l.qty)}</span>`).join('') ||
      '<span class="muted small">Sin stock ubicado</span>';
    const pend = p.pending > 0 ? `<span class="chip" style="border-color:#f3cf8c;background:#fff4e0">Sin ubicar: ${fmt(p.pending)}</span>` : '';
    return `<div class="row">
      <div><small>Familia</small><b style="font-size:13px">${p.family || '—'}</b></div>
      <div><small>Stock total</small><b>${fmt(p.stock)} ${p.unit}</b></div>
      <div><small>Mínimo</small><b>${p.min ? fmt(p.min) : '—'}</b></div>
      <div><small>Máximo</small><b>${p.max ? fmt(p.max) : '—'}</b></div>
      <div><small>Ubicación fija</small><b style="font-size:13px">${p.deflocCode || '—'}</b></div>
    </div><div class="chips">${chips}${pend}</div>`;
  }

  const info = byId('product-info');
  if (info) {
    info.innerHTML = infoHTML(null);
    document.addEventListener('product:change', e => { info.innerHTML = infoHTML(e.detail); });
  }

  // ---- Entrada: asignar ubicacion ahora o despues
  const locSel = byId('location_id');
  const modeRadios = document.querySelectorAll('input[name="assign_mode"]');
  function syncMode() {
    const now = document.querySelector('input[name="assign_mode"]:checked');
    if (!locSel || !now) return;
    const enabled = now.value === 'now';
    locSel.disabled = !enabled;
    locSel.required = enabled;
    const wrap = byId('location-wrap');
    if (wrap) wrap.style.opacity = enabled ? 1 : .5;
  }
  modeRadios.forEach(r => r.addEventListener('change', syncMode));
  syncMode();
  if (locSel && modeRadios.length) {
    document.addEventListener('product:change', e => {
      const p = e.detail;
      if (p && p.defloc && !locSel.dataset.touched) locSel.value = String(p.defloc);
    });
    locSel.addEventListener('change', () => { locSel.dataset.touched = '1'; });
  }

  // ---- Salida / traslado / ajuste: origenes segun stock del articulo
  function fillOrigins(sel, p, opts) {
    if (!sel) return;
    const keep = sel.dataset.keep || sel.value;
    sel.innerHTML = '';
    if (!p) { sel.add(new Option('Primero selecciona el artículo', '')); return; }
    let any = false;
    p.locs.forEach(l => { sel.add(new Option(`${l.code} — disponible ${fmt(l.qty)} ${p.unit}`, l.id)); any = true; });
    if (opts.pending && p.pending > 0) { sel.add(new Option(`SIN UBICAR — disponible ${fmt(p.pending)} ${p.unit}`, 'PEND')); any = true; }
    if (opts.allLocations) {
      const used = new Set(p.locs.map(l => String(l.id)));
      LOCS.filter(l => !used.has(String(l.id))).forEach(l => sel.add(new Option(`${l.code} — sin stock registrado`, l.id)));
      if (!(p.pending > 0)) sel.add(new Option('SIN UBICAR — 0', 'PEND'));
      any = true;
    }
    if (!any) sel.add(new Option('Este artículo no tiene stock disponible', ''));
    if (keep && [...sel.options].some(o => o.value === keep)) sel.value = keep;
    sel.dataset.keep = '';
    sel.dispatchEvent(new Event('change'));
  }
  const origin = byId('origin');
  if (origin) {
    const opts = { pending: origin.dataset.pending === '1', allLocations: origin.dataset.all === '1' };
    document.addEventListener('product:change', e => fillOrigins(origin, e.detail, opts));
    fillOrigins(origin, null, opts);
  }

  // Ajuste: mostrar cantidad del sistema en el lugar elegido
  const sysq = byId('system-qty');
  if (sysq && origin) {
    let current = null;
    document.addEventListener('product:change', e => { current = e.detail; });
    origin.addEventListener('change', () => {
      if (!current) { sysq.textContent = '—'; return; }
      let q = 0;
      if (origin.value === 'PEND') q = current.pending;
      else { const l = current.locs.find(x => String(x.id) === origin.value); q = l ? l.qty : 0; }
      sysq.textContent = `${fmt(q)} ${current.unit}`;
    });
  }

  // Salida: series disponibles del articulo
  const serialBox = byId('serial-help');
  if (serialBox) {
    const SER = window.SERIALS || {};
    document.addEventListener('product:change', e => {
      const p = e.detail;
      const list = p ? (SER[p.id] || []) : [];
      serialBox.innerHTML = list.length
        ? 'Series disponibles: ' + list.slice(0, 40).map(s => `<span class="chip">${s}</span>`).join(' ') + (list.length > 40 ? ' …' : '')
        : '<span class="muted">Este artículo no tiene series registradas.</span>';
    });
  }

  // Confirmacion para acciones sensibles
  document.querySelectorAll('[data-confirm]').forEach(el => {
    el.addEventListener('click', e => { if (!confirm(el.dataset.confirm)) e.preventDefault(); });
  });
})();
