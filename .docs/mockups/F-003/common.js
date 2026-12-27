/* Терминал — общие части макетов: данные календаря, циферблат, вкладка
   настроек, главное окно. В программе это QWidget + QPainter и QSS. */

/* ── значки (в Qt — QIcon из SVG) ─────────────────────────────────── */
const I = {
  clock: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6.2"/><path d="M8 4.6V8l2.4 1.6" stroke-linecap="round"/></svg>',
  cal: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="2" y="3" width="12" height="11" rx="2"/><path d="M2 6.5h12M5.5 1.5v3M10.5 1.5v3"/><path d="M5 9.5h1.5M8 9.5h1.5M10.8 9.5h.7M5 12h1.5M8 12h1.5" stroke-linecap="round"/></svg>',
  kbd: '<svg width="22" height="18" viewBox="0 0 22 18" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="1.5" y="2.5" width="19" height="13" rx="2.5"/><path d="M5 6.5h1M8.5 6.5h1M12 6.5h1M15.5 6.5h1M5 9.5h1M8.5 9.5h1M12 9.5h1M15.5 9.5h1M7 12.5h8" stroke-linecap="round"/></svg>',
  dialIco: '<svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="10" cy="10" r="8"/><path d="M10 10l4-3" stroke-linecap="round"/><circle cx="10" cy="10" r="1.3" fill="currentColor" stroke="none"/></svg>',
  x: '<svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M2.5 2.5l7 7M9.5 2.5l-7 7"/></svg>',
  chevL: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.5L5.5 8 10 12.5"/></svg>',
  chevR: '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3.5L10.5 8 6 12.5"/></svg>',
  caret: '<svg width="10" height="10" viewBox="0 0 10 10" fill="currentColor"><path d="M1.5 3.5h7L5 7.5z"/></svg>',
  rep: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M11.5 5.5A4.8 4.8 0 0 0 2.7 4.2M2.5 1.8v2.6h2.6M2.5 8.5a4.8 4.8 0 0 0 8.8 1.3M11.5 12.2V9.6H8.9"/></svg>',
  lock: '<svg width="11" height="11" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="2.2" y="5.2" width="7.6" height="5.6" rx="1.2"/><path d="M3.8 5.2V3.8a2.2 2.2 0 0 1 4.4 0v1.4"/></svg>',
  plus: '<svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M6 1.8v8.4M1.8 6h8.4"/></svg>',
  merge: '<svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M1.5 4h4.5l2 3-2 3H1.5M12.5 4H8.8M12.5 10H8.8"/></svg>',
  tick: '<svg width="11" height="11" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.3l2.4 2.4 4.6-5"/></svg>',
  min: '<svg width="10" height="10" viewBox="0 0 10 10" stroke="currentColor" stroke-width="1.4"><path d="M1.5 7.5h7"/></svg>',
  max: '<svg width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" stroke-width="1.3"><rect x="1.5" y="1.5" width="7" height="7"/></svg>',
};

/* ── данные календаря: декабрь 2026 ───────────────────────────────── */
const CAL = {
  year: 2026, month: 11, days: 31, today: 25, selected: 28,
  exchangeOff: new Set([31]),          // объявлено биржей
  ownerOff: new Set([11, 30]),         // будни, снятые владельцем
  ownerOn: new Set([19]),              // суббота, включённая владельцем
  plan: [570, 690],                    // 09:30–11:30 из настроек
  repeat: [[1080, 1140]],              // 18:00–19:00 по рабочим дням
  once: { 23: [[690, 780]], 28: [[840, 930]] }, // на даты
};
const WD = ['пн', 'вт', 'ср', 'чт', 'пт', 'сб', 'вс'];
const WD_FULL = ['понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье'];
const dow = d => d % 7;                // 1 декабря 2026 — вторник
const fmt = t => String(Math.floor(t / 60)).padStart(2, '0') + ':' + String(t % 60).padStart(2, '0');
const span = w => fmt(w[0]) + '–' + fmt(w[1]);
function isTrading(d) {
  if (CAL.exchangeOff.has(d)) return false;
  if (CAL.ownerOff.has(d)) return false;
  if (CAL.ownerOn.has(d)) return true;
  if (CAL.once[d]) return true;        // время «один раз» делает день торговым
  return dow(d) < 5;
}
/* щелчок по дню: торгуем / не торгуем; день биржи не переключается */
function toggleDay(d) {
  if (CAL.exchangeOff.has(d)) return 'exchange';
  if (isTrading(d)) { CAL.ownerOn.delete(d); if (dow(d) < 5 || CAL.once[d]) CAL.ownerOff.add(d); return 'off'; }
  CAL.ownerOff.delete(d); if (!isTrading(d)) CAL.ownerOn.add(d); return 'on';
}
/* «один раз» на снятый день делает его торговым */
function addOnce(d, w) {
  (CAL.once[d] = CAL.once[d] || []).push(w);
  CAL.ownerOff.delete(d);
}
function dayStatus(d, what) {
  const n = '<b>' + WD[d % 7 === 0 ? 0 : dow(d)].replace(/^./, c => c.toUpperCase()) + ', ' + d + ' декабря</b>';
  if (what === 'exchange') return n + ': биржа в этот день не работает. Так сказала биржа — щелчком это не меняется.';
  if (what === 'off') return n + ' снят с торговли: ни входов, ни заявок. Открытая позиция закроется накануне по концу окна.';
  if (what === 'on') return n + ' — торговый день: плановое время и дополнительное по рабочим дням.';
  return '';
}
function parseTime(v) { const m = /^(\d{1,2}):?(\d{2})$/.exec(v.trim()); if (!m) return null; const h = +m[1], mi = +m[2]; return h < 24 && mi < 60 ? h * 60 + mi : null; }
function windowsOf(d) {
  if (!isTrading(d)) return [];
  const w = [{ s: CAL.plan[0], e: CAL.plan[1], kind: 'plan' }];
  CAL.repeat.forEach(r => w.push({ s: r[0], e: r[1], kind: 'repeat' }));
  (CAL.once[d] || []).forEach(r => w.push({ s: r[0], e: r[1], kind: 'once' }));
  return w.sort((a, b) => a.s - b.s);
}
function mergedOf(d) {
  const out = [];
  windowsOf(d).forEach(w => {
    const last = out[out.length - 1];
    if (last && w.s <= last[1]) last[1] = Math.max(last[1], w.e);
    else out.push([w.s, w.e]);
  });
  return out;
}
function dayName(d) { return WD_FULL[dow(d)] + ', ' + d + ' декабря'; }

/* ── SVG ──────────────────────────────────────────────────────────── */
const NS = 'http://www.w3.org/2000/svg';
function S(tag, attrs, parent) {
  const e = document.createElementNS(NS, tag);
  for (const k in attrs) e.setAttribute(k, attrs[k]);
  if (parent) parent.appendChild(e);
  return e;
}
function svgText(parent, x, y, str, attrs) {
  const t = S('text', Object.assign({ x, y }, attrs || {}), parent);
  t.textContent = str;
  return t;
}
/* диагональная штриховка дня биржи — в Qt это QBrush(Qt.BDiagPattern) */
function hatchDefs(svg, id, color) {
  const defs = S('defs', {}, svg);
  const p = S('pattern', { id, width: 6, height: 6, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' }, defs);
  S('rect', { width: 6, height: 6, fill: 'transparent' }, p);
  S('line', { x1: 0, y1: 0, x2: 0, y2: 6, stroke: color || '#4b4a4f', 'stroke-width': 2 }, p);
}

/* ── циферблат 24 ч ───────────────────────────────────────────────────
   Часы: внешнее кольцо 0–11, внутреннее 12–23 (как на образце).
   Минуты: одно кольцо 00–55 шагом 5; щелчок ставит кратное 5,
   любое другое — с клавиатуры. */
function drawDial(svg, size, part, value, onPick) {
  svg.innerHTML = '';
  svg.setAttribute('width', size); svg.setAttribute('height', size);
  svg.setAttribute('viewBox', `0 0 ${size} ${size}`);
  const c = size / 2, R = size / 2 - 1;
  const r1 = R * 0.81, r2 = R * 0.52, disc = R * 0.145;
  S('circle', { cx: c, cy: c, r: R, fill: '#3b3a40' }, svg);
  const at = (deg, r) => [c + r * Math.sin(deg * Math.PI / 180), c - r * Math.cos(deg * Math.PI / 180)];
  let selDeg, selR, small = false;
  if (part === 'h') {
    selDeg = (value % 12) * 30; selR = value < 12 ? r1 : r2;
  } else {
    selDeg = value * 6; selR = r1; small = value % 5 !== 0;
  }
  const [sx, sy] = at(selDeg, selR);
  const dr = small ? 5 : disc;
  const [hx, hy] = at(selDeg, selR - dr);
  S('line', { x1: c, y1: c, x2: hx, y2: hy, stroke: '#fe817f', 'stroke-width': 2 }, svg);
  S('circle', { cx: c, cy: c, r: 3.5, fill: '#fe817f' }, svg);
  S('circle', { cx: sx, cy: sy, r: dr, fill: '#fe817f' }, svg);
  const fs1 = Math.round(size * 0.058), fs2 = Math.round(size * 0.053);
  const label = (txt, deg, r, fs, on) => svgText(svg, at(deg, r)[0], at(deg, r)[1] + fs * 0.36, txt,
    { 'text-anchor': 'middle', 'font-size': fs, fill: on ? '#2a1213' : '#fffeff', 'font-weight': on ? 600 : 400 });
  if (part === 'h') {
    for (let h = 0; h < 12; h++) label(String(h), h * 30, r1, fs1, h === value);
    for (let h = 12; h < 24; h++) label(String(h), (h % 12) * 30, r2, fs2, h === value);
  } else {
    for (let m = 0; m < 60; m += 5) label(String(m).padStart(2, '0'), m * 6, r1, fs1, m === value);
  }
  if (onPick) {
    svg.onclick = ev => {
      const b = svg.getBoundingClientRect();
      const x = ev.clientX - b.left - c, y = ev.clientY - b.top - c;
      const dist = Math.hypot(x, y);
      if (dist > R) return;
      let deg = Math.atan2(x, -y) * 180 / Math.PI; if (deg < 0) deg += 360;
      if (part === 'h') {
        let h = Math.round(deg / 30) % 12;
        if (dist < (r1 + r2) / 2) h += 12;
        onPick(h);
      } else {
        onPick((Math.round(deg / 30) % 12) * 5);
      }
    };
  }
}

/* Выбор времени: одна или две пары плашек (начало — конец) и циферблат
   для активной плашки. Печатать можно прямо в плашки. */
function TimePicker(root, opts) {
  const o = Object.assign({ slots: [[18, 0]], size: 248, part: 'h', active: 0, keyboard: false, small: false, captions: null }, opts);
  const st = { slots: o.slots.map(s => s.slice()), part: o.part, active: o.active, keyboard: o.keyboard };
  root.classList.add('tp'); if (o.side) root.classList.add('side');
  root.innerHTML = '';
  const pl = document.createElement('div'); pl.className = 'plaques'; pl.style.alignItems = 'flex-start'; root.appendChild(pl);
  const inputs = [];
  st.slots.forEach((s, i) => {
    if (i > 0) { const d = document.createElement('span'); d.className = 'colon'; d.style.cssText = 'font-weight:400;color:#8f8c96;padding:0 2px;align-self:center;margin-top:' + (o.captions ? '-18px' : '0'); d.textContent = '—'; pl.appendChild(d); }
    const box = document.createElement('div'); box.style.cssText = 'display:flex;flex-direction:column;align-items:center;gap:6px';
    const row = document.createElement('div'); row.className = 'plaques'; row.style.gap = o.small ? '6px' : '8px';
    box.appendChild(row); pl.appendChild(box);
    ['h', 'm'].forEach((p, j) => {
      if (j === 1) { const c = document.createElement('span'); c.className = 'colon'; c.textContent = ':'; if (o.small || o.cls) c.style.fontSize = o.small ? '24px' : '28px'; row.appendChild(c); }
      const inp = document.createElement('input');
      inp.className = 'plq' + (o.small ? ' sm' : '') + (o.cls ? ' ' + o.cls : '');
      inp.setAttribute('inputmode', 'numeric'); inp.maxLength = 2;
      inp.setAttribute('aria-label', (o.captions ? o.captions[i] + ', ' : '') + (p === 'h' ? 'часы' : 'минуты'));
      inp.dataset.slot = i; inp.dataset.part = p;
      row.appendChild(inp); inputs.push(inp);
    });
    if (o.captions) { const c = document.createElement('div'); c.style.cssText = 'color:#8f8c96;font-size:12px'; c.textContent = o.captions[i]; box.appendChild(c); }
  });
  const cap = null;
  const kcap = document.createElement('div'); kcap.className = 'plq-cap'; kcap.innerHTML = '<span>часы</span><span>минуты</span>';
  root.appendChild(kcap);
  const holder = document.createElement('div'); holder.className = 'dial-holder'; holder.style.cssText = 'margin-top:18px'; root.appendChild(holder);
  const svg = S('svg', { class: 'dial', role: 'img', 'aria-label': 'Циферблат' }, holder);
  const hint = document.createElement('div'); hint.className = 'kbd-hint';
  hint.innerHTML = 'Наберите цифрами: <b style="color:#b8b5be">1800</b> — это 18:00.<br>Tab — дальше, Enter — сохранить.<br>Стрелки ↑ ↓ — на единицу больше или меньше.';
  hint.style.cssText = 'padding:22px 6px 10px';
  holder.appendChild(hint);

  function paint() {
    inputs.forEach(inp => {
      const s = st.slots[+inp.dataset.slot], p = inp.dataset.part;
      if (document.activeElement !== inp) inp.value = String(p === 'h' ? s[0] : s[1]).padStart(2, '0');
      inp.classList.toggle('on', +inp.dataset.slot === st.active && p === st.part);
    });
    const s = st.slots[st.active];
    svg.style.display = st.keyboard ? 'none' : 'block';
    hint.style.display = st.keyboard ? 'block' : 'none';
    kcap.style.display = st.keyboard && st.slots.length === 1 ? 'flex' : 'none';
    drawDial(svg, o.size, st.part, st.part === 'h' ? s[0] : s[1], v => {
      if (st.part === 'h') { s[0] = v; st.part = 'm'; } else { s[1] = v; if (st.active < st.slots.length - 1) { st.active++; st.part = 'h'; } }
      paint(); if (o.onChange) o.onChange(st);
    });
  }
  inputs.forEach((inp, idx) => {
    inp.addEventListener('focus', () => { st.active = +inp.dataset.slot; st.part = inp.dataset.part; paint(); inp.select(); });
    inp.addEventListener('input', () => {
      inp.value = inp.value.replace(/\D/g, '');
      const v = +inp.value, s = st.slots[+inp.dataset.slot], p = inp.dataset.part;
      const okv = p === 'h' ? v <= 23 : v <= 59;
      inp.classList.toggle('bad', !okv);
      if (!okv) return;
      if (p === 'h') s[0] = v; else s[1] = v;
      paint();
      if (inp.value.length === 2 && inputs[idx + 1]) inputs[idx + 1].focus();
    });
    inp.addEventListener('keydown', e => {
      const s = st.slots[+inp.dataset.slot], p = inp.dataset.part;
      if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        const d = e.key === 'ArrowUp' ? 1 : -1;
        if (p === 'h') s[0] = (s[0] + d + 24) % 24; else s[1] = (s[1] + d + 60) % 60;
        inp.value = String(p === 'h' ? s[0] : s[1]).padStart(2, '0'); paint(); e.preventDefault();
      }
    });
    inp.addEventListener('blur', () => { inp.classList.remove('bad'); paint(); });
  });
  paint();
  return {
    st, paint,
    setKeyboard(k) { st.keyboard = k; paint(); },
    focus(slot, part) { st.active = slot; st.part = part; paint(); },
  };
}

/* ── вкладка «Торговое окно» окна настроек ───────────────────────── */
function timeField(v, focus) {
  return `<span class="field timefield${focus ? ' focus' : ''}"><input value="${v}" aria-label="время"><span class="clock" title="Выбрать на циферблате">${I.clock}</span></span>`;
}
function buildSettings(root, variant) {
  const calLabel = { a: 'Дни и доп. время…', b: 'Календарь', c: 'Календарь…' }[variant];
  const planRow = `
    <div class="lbl">Плановое время</div>
    <div class="row">с ${timeField('09:30')} по ${timeField('11:30')}
      <button class="btn ${variant === 'b' ? 'dark' : ''}" style="margin-left:10px">${I.cal}${calLabel}</button></div>`;
  const summary = variant === 'c' ? `
    <div class="lbl" style="color:var(--text-dim);font-size:12.5px;align-self:start;padding-top:10px">Обычный торговый день</div>
    <div>${dayStripSVG()}</div>` : `
    <div class="summary">
      <span class="chip">${I.tick} пн–пт</span>
      <span class="chip">снято вами: 11.12, 30.12</span>
      <span class="chip">${I.lock} биржа: 31.12</span>
      <span class="chip acc">${I.rep} 18:00–19:00 по рабочим дням</span>
      <span class="chip acc">${I.plus} на даты: 2</span>
    </div>`;
  root.innerHTML = `
  <div class="win" style="width:760px">
    <div class="win-title"><span>Настройки робота</span><span class="grow"></span><span class="wbtn">${I.x}</span></div>
    <div class="tabs">
      <span class="tab">Инструмент и данные</span><span class="tab">Сигнал</span><span class="tab">Вход и выход</span>
      <span class="tab on">Торговое окно</span><span class="tab">Деньги</span><span class="tab">Бой</span><span class="tab">Программа</span>
    </div>
    <div style="padding:16px 16px 10px">
      <div class="group"><span class="gt">Время работы (московское)</span>
        <div class="form">
          ${planRow}
          ${summary}
          <div class="hint">С какого и до какого времени робот может открывать позиции в обычный торговый день. Время московское, даже если компьютер стоит в другом поясе. Граница считается по времени закрытия свечи и в окно не входит. В какие дни торговать и дополнительное время на отдельные даты — в календаре.</div>

          <div class="lbl">В конце окна</div>
          <div><span class="check on"><span class="box">${I.tick}</span>Закрывать позицию в конце окна</span></div>
          <div class="hint">Галочка стоит — позиция закрывается по времени, что бы ни было на графике. Дополнительное время — отдельное окно: позиция закрывается в конце <b style="color:var(--text)">каждого</b> окна, а не только последнего за день. Пересекающиеся и стыкующиеся окна считаются одним.</div>

          <div class="lbl">Заявка на выход по концу окна</div>
          <div><span class="field" style="width:220px">По рынку<span class="caret">${I.caret}</span></span></div>
          <div class="hint">Какой заявкой робот закрывает позицию по концу окна и перед нерабочим днём. «По рынку» — по любой цене, сразу; так работает ваш нынешний робот.</div>

          <div class="lbl off">Отступ предельной цены</div>
          <div><span class="field off" style="width:120px">2,00 %</span></div>
          <div class="lbl off">Ждать исполнения</div>
          <div><span class="field off" style="width:120px">1 св.</span></div>
          <div class="hint off" style="margin-top:4px">Оба числа действуют только при заявке «с предельной ценой».</div>
        </div>
      </div>
    </div>
    <div class="win-foot"><button class="btn primary">ОК</button><button class="btn">Отмена</button><button class="btn">Применить</button></div>
  </div>`;
}

/* полоса суток для варианта C: плановое и повторяющиеся окна обычного дня */
function dayStripSVG() {
  const W = 480, H = 46, x = m => 4 + (W - 8) * (m - 360) / 1080;
  let s = `<svg width="${W}" height="${H}" style="display:block;margin:6px 0 4px">`;
  s += `<rect x="4" y="8" width="${W - 8}" height="18" rx="4" fill="#2c2b31" stroke="#3b3a40"/>`;
  const p = CAL.plan;
  s += `<rect x="${x(p[0])}" y="8" width="${x(p[1]) - x(p[0])}" height="18" rx="3" fill="#4b4a4f"/>`;
  CAL.repeat.forEach(r => { s += `<rect x="${x(r[0])}" y="8" width="${x(r[1]) - x(r[0])}" height="18" rx="3" fill="#50272b" stroke="#fe817f"/>`; });
  for (let h = 6; h <= 24; h += 3) {
    s += `<line x1="${x(h * 60)}" x2="${x(h * 60)}" y1="27" y2="31" stroke="#5a5960"/>`;
    s += `<text x="${x(h * 60)}" y="43" fill="#8f8c96" font-size="11" text-anchor="${h === 6 ? 'start' : h === 24 ? 'end' : 'middle'}">${String(h).padStart(2, '0')}</text>`;
  }
  s += `<text x="${x(p[1]) + 5}" y="21" fill="#b8b5be" font-size="11">плановое ${span(p)}</text>`;
  const r = CAL.repeat[0];
  s += `<text x="${x(r[1]) + 5}" y="21" fill="#f79395" font-size="11">↻ ${span(r)}</text>`;
  return s + '</svg>';
}

/* ── главное окно ─────────────────────────────────────────────────── */
function rng(seed) { return () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
function candles() {
  const r = rng(7);
  const anchors = [[540, 218300], [585, 218140], [630, 219230], [645, 219300], [690, 219680], [780, 219100],
    [900, 218600], [1020, 218900], [1095, 218420], [1140, 218760], [1260, 218500], [1425, 218650]];
  const at = t => { for (let i = 1; i < anchors.length; i++) if (t <= anchors[i][0]) { const [t0, p0] = anchors[i - 1], [t1, p1] = anchors[i]; return p0 + (p1 - p0) * (t - t0) / (t1 - t0); } return anchors[anchors.length - 1][1]; };
  const out = []; let prev = 218320;
  for (let i = 0; i < 60; i++) {
    const t = 540 + i * 15;               // открытие
    const close = Math.round((at(t + 15) + (r() - .5) * 140) / 5) * 5;
    const open = prev;
    const hi = Math.max(open, close) + Math.round(r() * 70 / 5) * 5 + 10;
    const lo = Math.min(open, close) - Math.round(r() * 70 / 5) * 5 - 10;
    out.push({ t, open, close, hi, lo }); prev = close;
  }
  // сделки на ценах закрытия — подогнать свечи под журнал
  const fix = (t, p) => { const c = out.find(k => k.t + 15 === t); if (c) { c.close = p; c.hi = Math.max(c.hi, p + 15); c.lo = Math.min(c.lo, p - 15); const n = out[out.indexOf(c) + 1]; if (n) { n.open = p; n.hi = Math.max(n.hi, p); n.lo = Math.min(n.lo, p); } } };
  fix(585, 218140); fix(630, 219230); fix(645, 219300); fix(690, 219680); fix(1095, 218420); fix(1140, 218760);
  return out;
}
function chartSVG(W, H) {
  const cs = candles();
  const padL = 8, padR = 76, padT = 22, padB = 24;
  const pw = W - padL - padR, ph = H - padT - padB;
  const lo = Math.min(...cs.map(c => c.lo)) - 60, hi = Math.max(...cs.map(c => c.hi)) + 60;
  const y = p => padT + ph * (hi - p) / (hi - lo);
  const step = pw / cs.length;
  const xT = t => padL + (t - 540) / 15 * step;
  let s = `<svg width="${W}" height="${H}" style="display:block;background:#151418">`;
  // фон: вне окна темнее, внутри — светлее (сплошные заливки под свечами)
  s += `<rect x="${padL}" y="${padT}" width="${pw}" height="${ph}" fill="#151418"/>`;
  const wins = [{ w: CAL.plan, kind: 'plan' }, ...CAL.repeat.map(w => ({ w, kind: 'repeat' }))];
  wins.forEach(({ w, kind }) => {
    s += `<rect x="${xT(w[0])}" y="${padT}" width="${xT(w[1]) - xT(w[0])}" height="${ph}" fill="#1e1d23"/>`;
    s += `<rect x="${xT(w[0])}" y="3" width="${xT(w[1]) - xT(w[0])}" height="16" rx="3" fill="${kind === 'plan' ? '#3b3a40' : '#50272b'}"/>`;
    s += `<text x="${xT(w[0]) + 6}" y="15" font-size="11" fill="${kind === 'plan' ? '#b8b5be' : '#f79395'}">${kind === 'plan' ? 'плановое ' : '↻ '}${span(w)}</text>`;
  });
  // сетка и ось цены
  for (let p = Math.ceil(lo / 250) * 250; p < hi; p += 250) {
    s += `<line x1="${padL}" x2="${padL + pw}" y1="${y(p)}" y2="${y(p)}" stroke="#2a292f"/>`;
    s += `<text x="${padL + pw + 8}" y="${y(p) + 4}" font-size="11.5" fill="#b8b5be">${p.toLocaleString('ru-RU').replace(/\u00a0/g, ' ')}</text>`;
  }
  for (let t = 540; t <= 1440; t += 60) {
    s += `<line x1="${xT(t)}" x2="${xT(t)}" y1="${padT}" y2="${padT + ph}" stroke="#222127"/>`;
    s += `<text x="${xT(t)}" y="${H - 7}" font-size="11.5" fill="#b8b5be" text-anchor="${t === 540 ? 'start' : t === 1440 ? 'end' : 'middle'}">${fmt(t % 1440)}</text>`;
  }
  // средняя EMA(15)
  let e = cs[0].close; const k = 2 / 16; const pts = [];
  cs.forEach((c, i) => { e = i ? c.close * k + e * (1 - k) : c.close; pts.push(`${(xT(c.t) + step / 2).toFixed(1)},${y(e).toFixed(1)}`); });
  // свечи
  cs.forEach(c => {
    const up = c.close >= c.open, col = up ? '#26a69a' : '#f2364a', cx = xT(c.t) + step / 2;
    s += `<line x1="${cx}" x2="${cx}" y1="${y(c.hi)}" y2="${y(c.lo)}" stroke="${col}" stroke-width="1.2"/>`;
    const top = y(Math.max(c.open, c.close)), h = Math.max(1.5, Math.abs(y(c.open) - y(c.close)));
    s += `<rect x="${cx - step * 0.32}" y="${top}" width="${step * 0.64}" height="${h}" fill="${col}"/>`;
  });
  s += `<polyline points="${pts.join(' ')}" fill="none" stroke="#64b5f6" stroke-width="1.8"/>`;
  // метки сделок на свече, закрывшейся в момент сделки
  const cAt = t => cs.find(c => c.t + 15 === t);
  const mark = (t, kind) => {
    const c = cAt(t), cx = xT(c.t) + step / 2;
    if (kind === 'long') { const yy = y(c.lo) + 10; s += `<path d="M${cx} ${yy} l7 12 h-14z" fill="#26a69a"/>`; }
    if (kind === 'short') { const yy = y(c.hi) - 10; s += `<path d="M${cx} ${yy} l7 -12 h-14z" fill="#f2364a"/>`; }
    if (kind === 'exit') { const yy = y(c.close); s += `<rect x="${cx + step * 0.42}" y="${yy - 5}" width="10" height="10" fill="#b0bec5"/>`; }
  };
  mark(585, 'long'); mark(630, 'exit'); mark(645, 'short'); mark(690, 'exit'); mark(1095, 'long'); mark(1140, 'exit');
  // последняя цена
  const last = cs[cs.length - 1];
  s += `<rect x="${padL + pw + 2}" y="${y(last.close) - 9}" width="${padR - 6}" height="18" rx="2" fill="#26a69a"/>`;
  s += `<text x="${padL + pw + 8}" y="${y(last.close) + 4}" font-size="11.5" fill="#0b2420" font-weight="600">${last.close.toLocaleString('ru-RU').replace(/\u00a0/g, ' ')}</text>`;
  s += `<rect x="${padL + 6}" y="${padT + 6}" width="300" height="20" rx="3" fill="#252429"/>`;
  s += `<text x="${padL + 14}" y="${padT + 20}" font-size="12" fill="#fffeff">MXH7 · 15 минут · EMA(15) — линия средней</text>`;
  return s + '</svg>';
}

function buildMain(root) {
  const tb = (t, cls) => `<span class="btn quiet sm ${cls || ''}" style="min-height:28px">${t}</span>`;
  root.innerHTML = `
  <div class="win" style="width:1504px;background:var(--outer)">
    <div class="win-title"><span>Терминал</span><span class="grow"></span><span class="wbtn">${I.min}</span><span class="wbtn">${I.max}</span><span class="wbtn">${I.x}</span></div>
    <div style="display:flex;gap:18px;padding:5px 12px;background:var(--sheet);color:var(--text);font-size:13px;border-bottom:1px solid #000">
      <span>Программа</span><span>Настройки</span><span>Вид</span><span>Справка</span></div>
    <div style="display:flex;align-items:center;gap:4px;padding:5px 10px;background:var(--sheet);border-bottom:1px solid var(--raised)">
      ${tb('Старт')}${tb('Стоп')}<span class="btn sm" style="min-height:28px;background:var(--accent-dim);color:var(--accent-ink)">Отключиться</span>
      <span style="color:var(--text-dim);margin:0 6px 0 12px">Режим:</span>
      <span class="field" style="width:230px;min-height:28px">Лонг и шорт (переворот)<span class="caret">${I.caret}</span></span>
      <span style="width:14px"></span>${tb('Включить бой')}${tb('Снять заявку')}${tb('Закрыть позицию')}
      <span style="flex:1"></span>${tb('Параметры робота…')}
    </div>
    <div style="display:flex;align-items:center;gap:36px;padding:10px 16px;background:var(--sheet)">
      ${[['Инструмент', 'MXH7 · 15 минут', ''], ['Связь', 'Связь есть', 'profit'], ['Режим', 'РАБОТАЕТ · Лонг и шорт (переворот)', ''], ['Позиция', 'Нет позиции', ''], ['Прибыль за день', '+948,00 ₽ · сделок 3', 'profit'], ['Комиссия за день', '102,00 ₽', '']]
      .map(([a, b, c]) => `<div><div style="color:var(--text-dim);font-size:12.5px">${a}</div><div class="${c}" style="font-weight:600;margin-top:2px">${b}</div></div>`).join('')}
      <span style="flex:1"></span>
      <span style="background:#4b4a4f;color:#fffeff;font-weight:700;letter-spacing:.04em;padding:12px 18px;border-radius:6px">СИМУЛЯЦИЯ</span>
    </div>
    <div style="padding:8px;background:var(--outer)">
      <div style="border:1px solid var(--raised);border-radius:6px;overflow:hidden;background:var(--sheet)">
        <div style="height:28px;background:var(--accent-dim);display:flex;align-items:center;justify-content:center;position:relative;font-weight:600;font-size:13px">
          MXH7 · 15 минут
          <span style="position:absolute;right:6px;display:flex;gap:3px">
            <span class="wbtn" style="width:22px;height:20px;display:grid;place-items:center;background:#662928;border-radius:3px">${I.min}</span>
            <span class="wbtn" style="width:22px;height:20px;display:grid;place-items:center;background:#662928;border-radius:3px">${I.max}</span></span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;padding:7px 10px">
          <span style="color:var(--text-dim)">Слои меток:</span>
          <span class="check on" style="margin-left:4px"><span class="box">${I.tick}</span>Прогноз</span>
          <span class="check on" style="margin-left:8px"><span class="box">${I.tick}</span>Факт</span>
          <span style="flex:1"></span>
          ${['Что на графике ▾', 'К последней свече', 'Весь период', 'Разбор всех сделок', 'Развернуть график'].map(t => `<span class="btn sm" style="background:var(--raised)">${t}</span>`).join('')}
        </div>
        <div style="padding:0 10px 6px;color:var(--text-dim);font-size:12.5px">СВЕЧА <b style="color:var(--text)">25.12.2026 23:30 МСК</b>&nbsp;&nbsp; ОТКР <span class="profit">218 620</span>&nbsp;&nbsp; МАКС <span class="profit">218 705</span>&nbsp;&nbsp; МИН <span class="profit">218 590</span>&nbsp;&nbsp; ЗАКР <span class="profit">218 650</span>&nbsp;&nbsp; ИЗМЕНЕНИЕ <span class="profit">+30 (+0,01%)</span>&nbsp;&nbsp; последняя свеча</div>
        <div style="padding:0 10px">${chartSVG(1466, 330)}</div>
        <div style="display:flex;align-items:end;gap:2px;padding:8px 10px 0;border-bottom:1px solid var(--raised)">
          <span class="tab on" style="padding:6px 14px">Сделки</span><span class="tab" style="padding:6px 14px">Решения робота</span>
          <span style="flex:1"></span><span class="btn sm" style="background:var(--raised);margin-bottom:4px">Отчёты…</span><span class="btn sm" style="background:var(--raised);margin:0 0 4px 6px">Выгрузить оба журнала…</span>
        </div>
        <table class="table">
          <tr><th>Вход<br>(МСК)</th><th>Выход<br>(МСК)</th><th>Сторона</th><th>Объём</th><th>Цена<br>входа</th><th>Цена<br>выхода</th><th>Причина<br>выхода</th><th>Результат за<br>вычетом комиссии, ₽</th><th>Движение<br>цены, %</th><th>Комиссия, ₽</th></tr>
          <tr><td>25.12.2026 09:45</td><td>25.12.2026 10:30</td><td>Лонг</td><td class="num">1</td><td class="num">218 140,00</td><td class="num">219 230,00</td><td>Тейк-профит +0,5%</td><td class="num profit">+1 056,00 ₽</td><td class="num profit">+0,50%</td><td class="num">34,00 ₽</td></tr>
          <tr class="sel"><td>25.12.2026 10:45</td><td>25.12.2026 11:30</td><td>Шорт</td><td class="num">1</td><td class="num">219 300,00</td><td class="num">219 680,00</td><td>Конец торгового окна — 09:30–11:30</td><td class="num loss">−414,00 ₽</td><td class="num loss">−0,17%</td><td class="num">34,00 ₽</td></tr>
          <tr><td>25.12.2026 18:15</td><td>25.12.2026 19:00</td><td>Лонг</td><td class="num">1</td><td class="num">218 420,00</td><td class="num">218 760,00</td><td>Конец торгового окна — 18:00–19:00</td><td class="num profit">+306,00 ₽</td><td class="num profit">+0,16%</td><td class="num">34,00 ₽</td></tr>
        </table>
        <div style="padding:8px 10px;color:var(--profit);font-weight:600;font-size:13px;border-top:1px solid var(--raised)">Итог за период — Сделок: 3 · Прибыльных: 67% · Валовая: +1 050,00 ₽ · Комиссия: 102,00 ₽ · Чистая прибыль: +948,00 ₽</div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;padding:8px 2px 0;color:var(--text-dim)">Свёрнуто:
        <span class="btn sm" style="background:var(--raised)">SiH7 · 5 минут</span></div>
    </div>
    <div style="display:flex;align-items:center;gap:10px;padding:5px 10px;background:var(--sheet);border-top:1px solid var(--raised);color:var(--text-dim);font-size:12.5px">
      График: встроенная отрисовка Qt<span style="flex:1"></span><span class="btn sm" style="background:var(--raised)">Отладка ▴</span><span>16:23:43 МСК · 0.3.9</span></div>
  </div>
  <div style="display:grid;grid-template-columns:repeat(2, 1fr);gap:24px;margin-top:18px;width:1504px">
    <div style="background:var(--sheet);border-radius:8px;padding:14px 16px">
      <div class="section-cap">Акцент и смысл рядом — не путаются</div>
      <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap">
        <button class="btn primary">Сохранить</button>
        <span class="loss" style="font-weight:600;font-size:15px">−414,00 ₽</span>
        <svg width="70" height="40"><line x1="12" x2="12" y1="2" y2="38" stroke="#f2364a" stroke-width="1.3"/><rect x="6" y="8" width="12" height="24" fill="#f2364a"/><line x1="34" x2="34" y1="4" y2="36" stroke="#26a69a" stroke-width="1.3"/><rect x="28" y="12" width="12" height="18" fill="#26a69a"/><line x1="56" x2="56" y1="2" y2="38" stroke="#f2364a" stroke-width="1.3"/><rect x="50" y="6" width="12" height="20" fill="#f2364a"/></svg>
        <span class="profit" style="font-weight:600;font-size:15px">+1 056,00 ₽</span>
        <span style="background:var(--alarm);color:#fff;font-weight:600;padding:6px 12px;border-radius:5px">Робот остановлен: позиция у брокера не сошлась</span>
      </div>
    </div>
    <div style="background:var(--sheet);border-radius:8px;padding:14px 16px;color:var(--text-dim);font-size:12.5px;line-height:1.6">
      <div class="section-cap">Цвета смысла</div>
      <span style="color:#fe817f">■</span> акцент #fe817f — кнопки, выделение, фокус &nbsp;·&nbsp;
      <span style="color:#f2364a">■</span> свеча вниз #f2364a, 4,5:1 к фону графика &nbsp;·&nbsp;
      <span style="color:#ff4f60">■</span> убыток текстом #ff4f60, 4,8:1 к листу &nbsp;·&nbsp;
      <span style="color:#26a69a">■</span> свеча вверх #26a69a — как сейчас &nbsp;·&nbsp;
      <span style="color:#3ccf9a">■</span> прибыль #3ccf9a, 7,8:1 &nbsp;·&nbsp;
      <span style="color:#b3122a">■</span> тревога #b3122a, белый текст 6,9:1 — вместо нынешней лососевой плашки, которая совпала бы с кораллом
    </div>
  </div>`;
}

/* ── окно выбора времени поверх другого окна (QDialog) ─────────────── */
let floatingTP = null;
function closeTimeDialog() { if (floatingTP) { floatingTP.remove(); floatingTP = null; } }
function timeDialogHTML(title, kbOn) {
  return `<div class="win-title"><span>${title}</span><span class="grow"></span><span class="wbtn x" style="cursor:pointer">${I.x}</span></div>
    <div class="tp-host" style="padding:22px 20px 6px"></div>
    <div class="win-foot" style="border-top:0;padding-top:4px">
      <span class="left"><span class="icon-btn kb${kbOn ? ' on' : ''}" title="${kbOn ? 'Показать циферблат' : 'Ввод с клавиатуры'}">${kbOn ? I.dialIco : I.kbd}</span></span>
      <button class="btn quiet cancel">Отмена</button><button class="btn text save">Сохранить</button></div>`;
}
function wireTimeDialog(w, tp, onSave, onClose) {
  const kb = w.querySelector('.kb');
  kb.onclick = () => { tp.setKeyboard(!tp.st.keyboard); kb.classList.toggle('on', tp.st.keyboard); kb.innerHTML = tp.st.keyboard ? I.dialIco : I.kbd; };
  w.querySelector('.save').onclick = () => { const s = tp.st.slots[0]; if (onSave) onSave(fmt(s[0] * 60 + s[1])); if (onClose) onClose(); };
  w.querySelector('.cancel').onclick = () => onClose && onClose();
  w.querySelector('.x').onclick = () => onClose && onClose();
}
function openTimeDialog(anchor, title, value, onSave) {
  closeTimeDialog();
  const w = document.createElement('div');
  w.className = 'win'; w.style.cssText = 'position:absolute;z-index:50;width:330px;border-color:#5a5960';
  w.innerHTML = timeDialogHTML(title, false);
  document.body.appendChild(w);
  const r = anchor.getBoundingClientRect();
  w.style.left = (r.left + window.scrollX) + 'px';
  w.style.top = (r.bottom + window.scrollY + 6) + 'px';
  const t = parseTime(value) ?? 600;
  const tp = TimePicker(w.querySelector('.tp-host'), { slots: [[Math.floor(t / 60), t % 60]], size: 248 });
  wireTimeDialog(w, tp, onSave, closeTimeDialog);
  floatingTP = w;
}
document.addEventListener('click', e => {
  const c = e.target.closest('.timefield .clock');
  if (!c) return;
  const inp = c.parentElement.querySelector('input');
  openTimeDialog(c.parentElement, 'Выбор времени', inp.value, v => { inp.value = v; inp.dispatchEvent(new Event('change', { bubbles: true })); });
});
