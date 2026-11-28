'use strict';
// homenet page. Everything shown comes from /api/board (who's home) and /api/live (the live monitor).
// All text goes in with textContent, never as HTML.

const TOKEN = document.querySelector('meta[name="homenet-token"]').content;
const $ = id => document.getElementById(id);
let live = null, board = null, monitorOn = true, tab = 'home';

// ------------------------------------------------------------------ little DOM helpers
function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text != null) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function put(id, ...nodes) { $(id).replaceChildren(...nodes); }
function table(rows, cols, rowClass) {
  if (!rows.length) return el('p', 'None.', 'empty');
  const wrap = el('div', null, 'scroll'), t = el('table'), head = el('tr');
  cols.forEach(c => head.appendChild(el('th', c[0], c[2] || '')));
  t.appendChild(head);
  rows.forEach(r => {
    const tr = el('tr', null, rowClass ? rowClass(r) : '');
    cols.forEach(c => {
      const v = c[1](r), td = el('td', null, c[2] || '');
      if (v instanceof Node) td.appendChild(v);
      else if (v && typeof v === 'object') { td.textContent = v.text ?? ''; if (v.cls) td.className += ' ' + v.cls; }
      else td.textContent = v ?? '';
      tr.appendChild(td);
    });
    t.appendChild(tr);
  });
  wrap.appendChild(t);
  return wrap;
}
const dash = v => (v === null || v === undefined) ? '—' : v;
const lvl = dbm => dbm == null ? 'none' : dbm >= -60 ? 'ok' : dbm >= -72 ? 'mid' : 'bad';
const pct = dbm => dbm == null ? 0 : Math.max(0, Math.min(100, 2 * (dbm + 100)));
const time = iso => (iso || '').slice(11, 19);

function signal(dbm, extra) {
  const s = el('span', null, 'sig'), b = el('span', null, 'bar'), fill = el('i', null, 'bg-' + lvl(dbm));
  fill.style.width = pct(dbm) + '%';
  b.appendChild(fill); s.appendChild(b);
  s.appendChild(el('span', dbm == null ? '—' : `${dbm} dBm${extra || ''}`, 'lvl-' + lvl(dbm)));
  return s;
}

const SVG = 'http://www.w3.org/2000/svg';
// RSSI history as a line (-90..-30 dBm), or latency as bars (null = lost, drawn in red). marks (latency only,
// right-aligned like the bars): seconds a Wi-Fi scan was running, drawn as ticks along the top.
function spark(values, kind, width = 120, height = 26, marks = null) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('class', 'spark'); svg.setAttribute('width', width); svg.setAttribute('height', height);
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`); svg.setAttribute('aria-hidden', 'true');
  if (!values || !values.length) return svg;
  const css = getComputedStyle(document.documentElement);
  const color = name => css.getPropertyValue(name).trim();
  if (kind === 'latency') {
    const n = values.length, w = width / Math.max(n, 30), max = Math.max(50, ...values.filter(v => v != null));
    values.forEach((v, i) => {
      const r = document.createElementNS(SVG, 'rect'), h = v == null ? height : Math.max(2, v / max * height);
      r.setAttribute('x', width - (n - i) * w); r.setAttribute('width', Math.max(1, w - 1));
      r.setAttribute('y', height - h); r.setAttribute('height', h);
      r.setAttribute('fill', color(v == null ? '--bad' : v < 50 ? '--ok' : v < 150 ? '--mid' : '--bad'));
      if (v == null) r.setAttribute('opacity', '.5');
      svg.appendChild(r);
    });
    if (marks) {
      const off = marks.length - n;
      values.forEach((v, i) => {
        if (!marks[off + i]) return;
        const t = document.createElementNS(SVG, 'rect');
        t.setAttribute('x', width - (n - i) * w); t.setAttribute('width', Math.max(1, w - 1));
        t.setAttribute('y', 0); t.setAttribute('height', 3); t.setAttribute('fill', color('--accent'));
        svg.appendChild(t);
      });
    }
    return svg;
  }
  const pts = values.map((v, i) => {
    const x = values.length === 1 ? width : i / (values.length - 1) * (width - 2) + 1;
    const y = height - 2 - (Math.min(Math.max(v, -90), -30) + 90) / 60 * (height - 4);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const line = document.createElementNS(SVG, 'polyline');
  line.setAttribute('points', pts.join(' ')); line.setAttribute('fill', 'none'); line.setAttribute('stroke-width', '1.8');
  line.setAttribute('stroke', color('--' + (lvl(values[values.length - 1]) === 'none' ? 'away' : lvl(values[values.length - 1]))));
  svg.appendChild(line);
  return svg;
}

// ------------------------------------------------------------------ tabs
function showTab(name) {
  if (!document.querySelector(`[data-panel="${name}"]`)) name = 'home';
  tab = name;
  document.querySelectorAll('nav button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === name)));
  document.querySelectorAll('section[data-panel]').forEach(s => { s.hidden = s.dataset.panel !== name; });
  if (location.hash.slice(1) !== name) history.replaceState(null, '', '#' + name);
  render();
}
document.querySelectorAll('nav button').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));
window.addEventListener('hashchange', () => showTab(location.hash.slice(1)));

// ------------------------------------------------------------------ actions
let toastTimer;
function toast(text, error) {
  const t = $('toast');
  t.textContent = text; t.className = 'toast' + (error ? ' error' : ''); t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, error ? 9000 : 6000);
}
async function act(name, params = {}, button) {
  if (button) button.disabled = true;
  try {
    const r = await fetch('/api/action/' + name, {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-Homenet-Token': TOKEN},
      body: JSON.stringify(params)});
    const data = await r.json().catch(() => ({message: 'No answer from homenet.'}));
    toast(data.message || (r.ok ? 'Done.' : 'That didn\'t work.'), !r.ok);
  } catch (e) {
    toast('Can\'t reach homenet. Is "python -m homenet web" still running?', true);
  } finally {
    if (button) button.disabled = false;
    refreshLive();
  }
}
document.addEventListener('click', e => {
  const b = e.target.closest('button[data-action]');
  if (!b) return;
  const params = {};
  ['folder', 'file', 'mode'].forEach(k => { if (b.dataset[k]) params[k] = b.dataset[k]; });
  if (b.dataset.action === 'capture_stop') toast('Stopping and converting the capture... this can take a few seconds.');
  act(b.dataset.action, params, b);
});
$('survey-form').addEventListener('submit', e => {
  e.preventDefault();
  act('survey_start', {room: $('room').value, source: $('survey-source').value}, e.submitter);
});

// ------------------------------------------------------------------ Who's home
function what(d) { return d.hostname || d.ble_name || (d.randomized ? 'private address' : d.vendor) || 'unknown maker'; }
function renderHome() {
  if (!board) return;
  const b = board;
  $('board-meta').textContent = `Last check ${b.last_poll} (${b.last_poll_ago}): ${b.counts.lan} on the network, ` +
    `${b.counts.ble} Bluetooth nearby. Away after ${b.away_minutes} min unseen.`;
  put('board-problems', ...b.problems.map(p => el('div', p, 'warn')));
  const people = [];
  if (!b.people.length) {
    const hint = el('p', 'No people yet. Give a device a person with ', 'empty');
    hint.appendChild(el('span', 'python -m homenet add <mac> "Paul\'s phone" --person Paul', 'mono'));
    hint.appendChild(document.createTextNode(', or "homenet - name devices" in the Tool Launcher.'));
    people.push(hint);
  }
  b.people.forEach(p => {
    const c = el('div', null, 'card person' + (p.home ? ' home' : ''));
    c.append(el('div', p.home ? 'HOME' : 'AWAY', 'state'), el('div', p.name, 'name'), el('div', 'since ' + p.since, 'meta'));
    const ul = el('ul');
    p.devices.forEach(d => ul.appendChild(el('li', (d.home ? '● ' : '○ ') + d.name + ', seen ' + d.last_seen_ago)));
    c.appendChild(ul); people.push(c);
  });
  put('people', ...people);
  put('devices', table(b.devices, [
    ['Device', d => d.name], ['Person', d => d.person || ''], ['State', d => d.home ? 'home' : 'away'],
    ['Last seen', d => d.last_seen_ago], ['Type', d => d.kind === 'ble' ? 'Bluetooth' : 'Network'],
    ['Address', d => ({text: d.mac || d.host || '', cls: 'mono'})]]));
  $('flagcount').textContent = b.flagged ? `(${b.flagged} flagged: seen on several days)` : '';
  put('unknown', table(b.unknown, [
    ['#', d => d.number], ['', d => ({text: d.flagged ? 'FLAG' : '', cls: 'flag'})],
    ['Address', d => ({text: d.mac || d.key, cls: 'mono'})], ['What', d => what(d)],
    ['Where', d => d.ip || (d.kind === 'ble' ? 'Bluetooth' : '')], ['Days', d => d.days_seen, 'num'],
    ['Times', d => d.sightings, 'num'], ['First seen', d => d.first_seen], ['Last seen', d => d.last_seen_ago]]));
}

// ------------------------------------------------------------------ Wi-Fi
function renderWifi() {
  const w = live.wifi, links = [];
  if (!w.interfaces.length) links.push(el('p', 'No Wi-Fi adapter found (or Windows location access is off, which netsh needs).', 'warn'));
  w.interfaces.forEach(i => {
    const c = el('div', null, 'card');
    if (!i.connected) { c.appendChild(el('div', `${i.Name}: ${i.State || '?'}`, 'warn')); links.push(c); return; }
    const grid = el('div', null, 'link-card');
    const cell = (label, value, cls) => { const d = el('div'); d.append(el('div', label, 'label'), value instanceof Node ? value : el('div', value, cls)); return d; };
    grid.append(cell('Network', i.SSID || '', 'big'), cell('Signal', `${i.rssi} dBm`, 'big lvl-' + lvl(i.rssi)),
      cell('Band / channel', `${i.Band || ''} ch ${i.Channel || '?'}`), cell('Speed (rx / tx)', `${dash(i['Receive rate (Mbps)'])} / ${dash(i['Transmit rate (Mbps)'])} Mbps`),
      cell('Access point', i['AP BSSID'] || '', 'mono'), cell('Radio / security', `${i['Radio type'] || ''} · ${i.Authentication || ''}`));
    c.appendChild(grid);
    const hist = w.link_history[i.Name] || [];
    if (hist.length) {
      const row = el('div', null, 'sig');
      row.append(spark(hist, 'rssi', 260, 34), el('span', `last ${hist.length * live.interval | 0} s: min ${Math.min(...hist)}, ` +
        `avg ${Math.round(hist.reduce((a, b) => a + b, 0) / hist.length)}, max ${Math.max(...hist)} dBm`, 'meta'));
      c.appendChild(row);
    }
    c.appendChild(el('div', i.Description || '', 'meta'));
    links.push(c);
  });
  put('links', ...links);
  renderPhone(live.phone);
  renderMesh(w.mesh);

  const adv = [];
  w.advice.yours.forEach(a => adv.push(el('div', a.text, 'advice ' + a.level)));
  Object.entries(w.advice.clearest).forEach(([band, ranked]) => {
    const row = el('div', null, 'band-row'), chips = el('div', null, 'chips');
    row.appendChild(el('b', band));
    ranked.slice(0, 4).forEach((c, k) => chips.appendChild(el('span', `${c.channel}${c.dfs ? ' DFS' : ''} (${c.score})`, 'chip' + (k === 0 ? ' clear' : ''))));
    row.appendChild(chips); adv.push(row);
  });
  adv.push(el('p', 'Clearest channels with an interference score (lower is clearer); your own network\'s access points are not counted.', 'meta'));
  put('advice', ...adv);

  const usage = w.usage.map(u => {
    const row = el('div', null, 'band-row'), chips = el('div', null, 'chips');
    row.appendChild(el('b', u.band));
    u.channels.forEach(c => chips.appendChild(el('span', `${c.channel} ×${c.count}`, `chip ${c.level}${c.mine ? ' mine' : ''}`)));
    row.appendChild(chips); return row;
  });
  put('usage', ...(usage.length ? usage : [el('p', 'No scan results yet.', 'empty')]));

  const mine = new Set(w.interfaces.map(i => (i['AP BSSID'] || '').toLowerCase()));
  $('net-count').textContent = `${w.networks.length} access points heard in the last 30 s`;
  put('networks', table(w.networks, [
    ['Network', n => n.ssid], ['Signal', n => signal(n.rssi, ` · ${n.signal}%`)], ['Band', n => n.band],
    ['Ch', n => dash(n.channel), 'num'], ['Radio', n => n.radio], ['Security', n => n.auth],
    ['Access point', n => ({text: n.bssid, cls: 'mono'})]], n => mine.has(n.bssid) ? 'mine' : ''));

  const order = {'connected': 0, 'in range': 1, 'out of range': 2};
  const profiles = [...w.profiles].sort((a, b) => order[a.state] - order[b.state] || a.name.localeCompare(b.name));
  put('profiles', table(profiles, [['Profile', p => p.name],
    ['', p => ({text: p.state + (p.state === 'in range' ? ` (${p.signal}%)` : ''), cls: p.state === 'connected' ? 'lvl-ok' : p.state === 'in range' ? 'lvl-mid' : 'meta'})]]));
}

// the phone running phone.py in Termux (Android), when it has sent anything
function renderPhone(p) {
  if (!p) return put('phone');
  const c = el('div', null, 'card phone-card');
  const title = el('h3', 'Phone');
  title.appendChild(el('span', p.stale ? ` · last heard ${p.age} s ago (is phone.py still running?)` : ' · live', p.stale ? 'warn' : 'meta'));
  c.appendChild(title);
  if (!p.connected) c.appendChild(el('div', `Not connected to Wi-Fi (${p.state || 'unknown'}).`, 'warn'));
  else {
    const grid = el('div', null, 'link-card');
    const cell = (label, value, cls) => { const d = el('div'); d.append(el('div', label, 'label'), el('div', value, cls)); return d; };
    grid.append(cell('Network', p.ssid || 'hidden by Android', 'big'), cell('Signal', `${p.rssi} dBm`, 'big lvl-' + lvl(p.rssi)),
      cell('Band / channel', `${p.band || '?'} ch ${dash(p.channel)}`), cell('Link speed', p.speed == null ? '—' : p.speed + ' Mbps'),
      cell('Access point', p.bssid || 'hidden by Android', 'mono'), cell('Phone address', p.ip || '—', 'mono'));
    c.appendChild(grid);
    if (p.history.length) {
      const row = el('div', null, 'sig'), h = p.history.filter(v => v != null);
      row.append(spark(h, 'rssi', 260, 34));
      if (h.length) row.appendChild(el('span', `min ${Math.min(...h)}, max ${Math.max(...h)} dBm`, 'meta'));
      c.appendChild(row);
    }
    if (p.held) c.appendChild(el('p', `The signal hasn't changed for ${p.held_for} s: with its screen off, Android repeats ` +
      'the last reading, so this may be stale. Turn the phone\'s screen on for fresh readings.', 'warn'));
    if (p.location_off) c.appendChild(el('p', 'Android hides the network and access point until Termux:API has Location permission and Location is on.', 'warn'));
  }
  if (p.networks.length) {
    c.appendChild(el('div', `${p.heard} access points the phone heard${p.networks_age != null ? ` ${p.networks_age} s ago` : ''}:`, 'meta small'));
    c.appendChild(table(p.networks.slice(0, 12), [['Network', n => n.ssid || '(hidden)'], ['Signal', n => signal(n.rssi)],
      ['Band', n => n.band], ['Ch', n => dash(n.channel), 'num']], n => n.bssid && n.bssid === p.bssid ? 'mine' : ''));
  }
  if (p.log) {
    let text = `Every reading is logged to ${p.log} (${p.logged} so far this run).`;
    if (p.backfilled) text += ` ${p.backfilled} were saved on the phone while the PC was out of reach and sent later` +
      (p.backfilled_age != null ? ` (last ${p.backfilled_age} s ago).` : '.');
    c.appendChild(el('p', text, 'meta small'));
  }
  put('phone', c);
}

function button(label, action, data = {}, cls = '') {
  const b = el('button', label, cls);
  b.dataset.action = action;
  Object.entries(data).forEach(([k, v]) => { b.dataset[k] = v; });
  return b;
}

function renderMesh(m) {
  $('mesh-note').textContent = m ? `${m.ssid}: radios grouped by the device they probably belong to` : '';
  if (!m) return put('mesh', el('p', 'Not connected to Wi-Fi.', 'empty'));
  const parts = m.advice.map(a => el('div', a.text, 'advice ' + a.level));
  const cards = el('div', null, 'cards');
  m.units.forEach(u => {
    const c = el('div', null, 'card unit' + (u.current ? ' here' : ''));
    const h = el('h3', u.name);
    if (u.current) h.appendChild(el('span', '  · you\'re connected here', 'lvl-ok meta'));
    c.append(h, el('div', (u.radio_types.join(', ') || 'unknown radio') + (u.best != null ? ` · strongest ${u.best} dBm` : ''), 'meta'));
    const shown = u.radios.filter(r => !r.hidden), hidden = u.radios.length - shown.length;
    c.appendChild(table(shown, [
      ['Band', r => ({text: (r.current ? '▶ ' : '') + (r.band || '?'), cls: r.current ? 'lvl-ok' : ''})],
      ['Ch', r => dash(r.channel), 'num'], ['Signal', r => signal(r.rssi)],
      ['Access point', r => ({text: r.bssid, cls: 'mono'})]]));
    if (hidden) c.appendChild(el('div', `plus ${hidden} hidden network${hidden > 1 ? 's' : ''} (links between units, or guest/IoT networks)`, 'meta small'));
    cards.appendChild(c);
  });
  parts.push(cards);
  if (m.switches.length) {
    parts.push(el('h3', 'Where this PC has been connected (newest first)'));
    const ul = el('ul', null, 'plain');
    m.switches.forEach(s => ul.appendChild(el('li', s.bssid ?
      `${time(s.time)}  ${s.unit} · ${s.band || '?'} ch ${s.channel || '?'} · ${dash(s.rssi)} dBm  (${s.bssid})` :
      `${time(s.time)}  disconnected`)));
    parts.push(ul);
  }
  put('mesh', ...parts);
}

// ------------------------------------------------------------------ Bluetooth
function renderBluetooth() {
  const bt = live.bluetooth, ble = live.ble;
  $('radio').textContent = [bt.radio, bt.radio_status].filter(Boolean).join(' · ');
  const byAddr = Object.fromEntries(ble.devices.map(d => [d.address, d]));
  put('paired', bt.paired.length || bt.ready ? table(bt.paired, [
    ['', d => ({text: d.connected ? '● connected' : '○ idle', cls: d.connected ? 'lvl-ok' : 'meta'})],
    ['Device', d => d.name], ['Yours', d => ({text: d.yours || '', cls: 'lvl-ok'})], ['Type', d => d.type],
    ['Signal', d => byAddr[d.address] ? signal(byAddr[d.address].rssi) : '—'],
    ['Last connected', d => d.last], ['Address', d => ({text: d.address, cls: 'mono'})]]) : el('p', 'Loading...', 'empty'));
  $('ble-count').textContent = ble.enabled ? `${ble.devices.length} heard in the last 30 s` + (ble.yours ? `, ${ble.yours} of yours` : '') : 'listening is off';
  const parts = [];
  if (ble.error) parts.push(el('p', ble.error, 'warn'));
  if (ble.recording) parts.push(el('p', `Recording adverts to ${ble.recording.file} (${ble.recording.count} so far).`, 'meta'));
  parts.push(table(ble.devices, [
    ['Device', d => ({text: d.label, cls: d.yours ? 'lvl-ok' : ''})], ['Signal', d => signal(d.rssi)],
    ['History', d => spark(d.hist, 'rssi')], ['Maker', d => d.yours ? (d.company || d.maker || '') : (d.name ? (d.company || d.maker || '') : '')],
    ['', d => ({text: d.paired ? 'paired' : '', cls: 'meta'})],
    ['Address', d => ({text: d.address + (d.address_type === 'random' ? ' (random)' : ''), cls: 'mono'})]], d => d.yours ? 'mine' : ''));
  put('ble', ...parts);
}

// ------------------------------------------------------------------ Network health
function renderHealth() {
  const p = live.ping;
  if (!p) { put('verdict', el('p', 'Pinging is off (HOMENET_PING=false).', 'empty')); put('pings'); return; }
  const v = el('div', p.verdict.text, 'advice verdict lvl-' + p.verdict.level);
  put('verdict', v);
  put('pings', ...['router', 'internet'].map(name => {
    const s = p[name], c = el('div', null, 'card ping');
    c.appendChild(el('h3', name === 'router' ? 'Router' : 'Internet'));
    c.appendChild(el('div', s.target || (name === 'router' ? 'no default gateway found' : ''), 'meta mono'));
    if (!s.n) { c.appendChild(el('p', s.target ? 'Waiting...' : '', 'empty')); return c; }
    c.appendChild(el('div', `${dash(s.avg)} ms`, 'big'));
    const st = el('div', null, 'stats');
    st.append(el('span', `max ${dash(s.max)} ms`), el('span', `loss ${s.loss}%`, s.loss === 0 ? 'lvl-ok' : s.loss < 10 ? 'lvl-mid' : 'lvl-bad'));
    c.append(st, spark(s.hist, 'latency', 300, 40, p.scans));
    return c;
  }));
  renderScans(p);
}

function renderScans(p) {
  const mode = live.wifi.scan_mode, parts = [];
  const row = el('div', null, 'row');
  [['normal', 'Normal (every refresh)'], ['quiet', 'Quiet (every 30 s)'], ['paused', 'Paused']].forEach(([m, label]) => {
    const b = button(label, 'scan_mode', {mode: m}, m === mode ? 'primary' : '');
    if (m === mode) b.disabled = true;
    row.appendChild(b);
  });
  parts.push(el('p', 'homenet asks Windows to scan for nearby networks so the Wi-Fi tab stays fresh. While it scans, ' +
    'the radio briefly listens on other channels, which can delay your traffic. The blue ticks above the bars mark ' +
    'seconds when a scan was running.', 'meta'), row);
  const e = p.scan_effect;
  if (e) {
    const rate = s => s.n ? s.spikes / s.n : 0, d = e.during, o = e.other;
    parts.push(el('p', `During scans: ${d.spikes} of ${d.n} router pings spiked (over 30 ms or lost), average ${dash(d.avg)} ms. ` +
      `Other times: ${o.spikes} of ${o.n}, average ${dash(o.avg)} ms.`));
    const worse = rate(d) >= 0.15 && rate(d) > 2 * rate(o);
    parts.push(el('div', worse ? 'Scans are behind a good share of the spikes. Use Quiet or Paused when you need steady latency (calls, games).' :
      rate(d) + rate(o) === 0 ? 'No spikes either way right now.' :
      'The spikes don\'t line up with scans, so something else causes them: weak signal, interference, or the router itself.',
      'advice ' + (worse ? 'warn' : 'ok')));
  } else {
    parts.push(el('p', mode === 'normal' ? 'Scans run every refresh, so nearly every ping overlaps one and there\'s nothing ' +
      'to compare against. Switch to Quiet for a couple of minutes to see whether the spikes go away.' :
      mode === 'paused' ? 'Scans are paused, so any spikes you see now aren\'t caused by homenet.' :
      'Collecting: the comparison appears after about a minute in Quiet mode.', 'meta'));
  }
  put('scans', ...parts);
}

// ------------------------------------------------------------------ Events
function renderEvents() {
  $('events-note').textContent = `Weak signal means below ${live.alert_dbm} dBm twice in a row. Also: roaming between access ` +
    'points, network changes, disconnects and packet loss. Kept while this window is open, and in events.log in the data folder.';
  put('events', live.events.length ? (() => {
    const box = el('div', null, 'card'); box.style.padding = '0';
    live.events.forEach(e => {
      const row = el('div', null, 'event ' + e.level);
      row.append(el('span', time(e.time), 'meta mono'), el('span', e.kind, 'kind'), el('span', e.message, 'msg'));
      box.appendChild(row);
    });
    return box;
  })() : el('p', 'Nothing yet.', 'empty'));
}

// ------------------------------------------------------------------ Survey
let sourcePicked = false;
function renderSurvey() {
  const s = live.survey, parts = [];
  const phoneLive = live.phone && !live.phone.stale;
  // on the phone itself, measure with the phone by default (once phone.py is sending)
  if (!sourcePicked && live.viewer && !live.viewer.local && phoneLive) { $('survey-source').value = 'phone'; sourcePicked = true; }
  if ($('survey-source').value === 'phone' && !phoneLive)
    parts.push(el('p', live.viewer && live.viewer.lan ? 'The phone isn\'t sending readings yet: run python phone.py in Termux (see the Tools tab).'
      : 'Measuring with the phone needs LAN access: restart homenet with python -m homenet web --lan.', 'warn'));
  if (!s) parts.push(el('p', 'No survey today yet.', 'meta'));
  else {
    parts.push(el('p', s.message, s.recording ? 'lvl-ok' : 'meta'));
    if (s.recording) {
      const bar = el('div', null, 'progress'), fill = el('i');
      fill.style.width = (100 * s.session / s.target) + '%'; bar.appendChild(fill);
      parts.push(bar, el('div', `${s.current}: ${s.session} of ${s.target} samples`, 'meta'));
    }
  }
  put('survey-status', ...parts);
  if (s && s.rooms.length) {
    put('survey-rooms', el('h2', 'Rooms'), table(s.rooms, [
      ['Room', r => ({text: (r.room === s.current ? '▶ ' : '') + r.room})],
      ['Verdict', r => el('span', r.verdict, 'chip ' + r.cls)], ['Average', r => signal(r.avg)],
      ['Worst / best', r => `${dash(r.min)} / ${dash(r.max)}`, 'num'], ['Speed', r => r.rx == null ? '—' : r.rx + ' Mbps', 'num'],
      ['Router', r => r.router_ms == null ? '—' : r.router_ms + ' ms', 'num'],
      ['Internet', r => r.internet_ms == null ? '—' : r.internet_ms + ' ms', 'num'],
      ['Samples', r => r.n + (r.dropped ? ` (${r.dropped} offline)` : '') + (r.frozen ? ' (may be stale)' : ''), 'num'], ['By', r => r.device]]));
    const ul = el('ul', null, 'plain'); s.advice.forEach(a => ul.appendChild(el('li', a)));
    put('survey-advice', el('h2', 'What to do'), ul);
  } else { put('survey-rooms'); put('survey-advice'); }
  renderPlan();
  put('reports', live.reports.length ? (() => {
    const ul = el('ul', null, 'plain');
    live.reports.forEach(name => {
      const li = el('li'), a = el('a', name.replace('survey_', '').replace('.html', ''));
      a.href = '/survey/' + encodeURIComponent(name); a.target = '_blank'; a.rel = 'noopener';
      li.appendChild(a); ul.appendChild(li);
    });
    return ul;
  })() : el('p', 'No reports yet. Record some rooms, then Write report.', 'empty'));
}

// the floor plan card: add a picture per floor, then pick a room and tap where it is
let planFloor = null, planRoom = '', planKey = '';
function renderPlan() {
  const floors = live.floors || [], s = live.survey, rooms = s ? s.rooms : [], plan = (s && s.plan) || {};
  if (!floors.some(f => f.id === planFloor)) planFloor = floors.length ? floors[0].id : null;
  if (planRoom && !rooms.some(r => r.room === planRoom)) planRoom = '';
  // rebuild only when something changed, so a chosen file or an open menu survives the 3 s refresh
  const key = JSON.stringify([floors, planFloor, planRoom, plan, rooms.map(r => [r.room, r.avg, r.cls])]);
  if (key === planKey) return;
  planKey = key;
  const card = el('div', null, 'card');
  card.appendChild(el('h2', 'Floor plan'));
  const add = el('div', null, 'row'), file = el('input'), name = el('input'), addBtn = el('button', 'Add floor plan');
  file.type = 'file'; file.accept = 'image/png,image/jpeg';
  name.placeholder = 'Floor name, e.g. Ground floor'; name.maxLength = 40;
  addBtn.type = 'button';
  addBtn.onclick = () => {
    const f = file.files[0];
    if (!f) return toast('Choose a picture of the floor plan first (PNG or JPEG).', true);
    if (f.size > 8 * 1024 * 1024) return toast('That picture is over 8 MB; use a smaller one.', true);
    const reader = new FileReader();
    reader.onload = () => { planKey = ''; act('plan_upload', {name: name.value, image: reader.result}, addBtn); };
    reader.readAsDataURL(f);
  };
  add.append(file, name, addBtn);
  if (!floors.length) {
    card.append(el('p', 'Add a picture of each floor (a photo or a drawing). Then place the rooms you recorded on it, ' +
      'and the report shows a heat map of your Wi-Fi.', 'meta'), add);
    return put('survey-plan', card);
  }
  const bar = el('div', null, 'row');
  if (floors.length > 1) {
    const pick = el('select');
    pick.setAttribute('aria-label', 'Floor');
    floors.forEach(f => { const o = el('option', f.name); o.value = f.id; o.selected = f.id === planFloor; pick.appendChild(o); });
    pick.onchange = () => { planFloor = pick.value; planKey = ''; renderPlan(); };
    bar.appendChild(pick);
  }
  const roomPick = el('select');
  roomPick.setAttribute('aria-label', 'Room to place');
  const none = el('option', rooms.length ? 'Pick a room to place' : 'Record a room first'); none.value = ''; roomPick.appendChild(none);
  rooms.forEach(r => {
    const o = el('option', r.room + (plan[r.room] ? ' (placed)' : ''));
    o.value = r.room; o.selected = r.room === planRoom; roomPick.appendChild(o);
  });
  roomPick.onchange = () => { planRoom = roomPick.value; planKey = ''; renderPlan(); };
  bar.appendChild(roomPick);
  if (planRoom && plan[planRoom]) {
    const off = el('button', 'Take off the plan'); off.type = 'button';
    off.onclick = () => { planKey = ''; act('plan_unplace', {room: planRoom}, off); };
    bar.appendChild(off);
  }
  const floor = floors.find(f => f.id === planFloor);
  const del = el('button', 'Delete this floor plan'); del.type = 'button';
  del.onclick = () => { if (confirm(`Delete the floor plan ${floor.name}?`)) { planKey = ''; act('plan_delete', {floor: floor.id}, del); } };
  bar.appendChild(del);
  const wrap = el('div', null, 'plan-wrap'), img = el('img');
  img.src = floor.url; img.alt = floor.name;
  wrap.appendChild(img);
  const byRoom = Object.fromEntries(rooms.map(r => [r.room, r]));
  Object.entries(plan).filter(([, p]) => p.floor === floor.id).forEach(([room, p]) => {
    const r = byRoom[room] || {}, left = (100 * p.x) + '%', top = (100 * p.y) + '%';
    const dot = el('div', null, 'plan-dot ' + (r.cls || 'none') + (room === planRoom ? ' picked' : ''));
    const label = el('div', room + (r.avg != null ? ` ${r.avg} dBm` : ''), 'plan-label');
    dot.style.left = label.style.left = left; dot.style.top = label.style.top = top;
    wrap.append(dot, label);
  });
  wrap.onclick = e => {
    if (!planRoom) return toast('Pick a room first, then tap where it is on the plan.', true);
    const box = img.getBoundingClientRect();
    const x = (e.clientX - box.left) / box.width, y = (e.clientY - box.top) / box.height;
    if (x < 0 || x > 1 || y < 0 || y > 1) return;
    planKey = '';
    act('plan_place', {room: planRoom, floor: floor.id, x: Math.round(x * 10000) / 10000, y: Math.round(y * 10000) / 10000});
  };
  const more = el('details'), sum = el('summary', 'Add another floor');
  more.append(sum, add);
  card.append(bar, wrap, el('p', 'Pick a room, then tap where it is. Dots are coloured by signal; Write report draws a ' +
    'heat map from them.', 'meta small'), more);
  put('survey-plan', card);
}

// ------------------------------------------------------------------ Tools
function renderTools() {
  $('csv-status').textContent = live.csv ? `Recording to ${live.csv.file} (${live.csv.rows} rows).` : 'Write every refresh to a spreadsheet-friendly file.';
  $('csv-start').disabled = !!live.csv; $('csv-stop').disabled = !live.csv;
  const r = live.ble.recording;
  $('blerec-status').textContent = !live.ble.enabled ? 'Bluetooth LE listening is off.' :
    r ? `Recording to ${r.file} (${r.count} adverts).` : 'Every raw advertisement heard, one JSON object per line.';
  $('blerec-start').disabled = !live.ble.enabled || !!r; $('blerec-stop').disabled = !r;
  const c = live.capture;
  $('capture-status').textContent = !c.available ? 'Needs administrator rights. Start "homenet - dashboard (admin, capture)" in the Tool Launcher, or run python -m homenet web --admin.' :
    c.running ? `Capturing to ${c.file}: ${c.raw_mb} MB raw, ${c.seconds} s.` : (c.message || 'This PC\'s own traffic, saved for Wireshark.');
  $('capture-start').disabled = !c.available || c.running; $('capture-stop').disabled = !c.running;
  renderCaptures(c);
  renderLan(live.viewer || {});
  put('files', table(live.files, [['File', f => ({text: f.name, cls: 'mono'})], ['Size', f => f.kb + ' KB', 'num'],
    ['Saved', f => f.modified.replace('T', ' ')]]));
  put('notices', live.notices.length ? (() => {
    const ul = el('ul', null, 'plain'); live.notices.forEach(n => ul.appendChild(el('li', `${time(n.time)}  ${n.text}`))); return ul;
  })() : el('p', 'None yet.', 'empty'));
}

function renderLan(v) {
  const parts = [];
  if (!v.lan) {
    parts.push(el('p', 'Off. To open this page on your phone, restart homenet with python -m homenet web --lan ' +
      '(or set HOMENET_LAN=true). Phones then need the access key.'));
  } else if (v.link) {
    parts.push(el('p', 'On your phone (same Wi-Fi), open this link once:'), el('p', v.link, 'mono big-link'),
      el('p', 'For the room survey with the phone, in Termux on the phone: pkg install python termux-api, then ' +
        `curl -O ${v.link.split('/k/')[0]}/phone.py and python phone.py (it asks for the link above). ` +
        'Keep the key private; python -m homenet phone key --new replaces it.'));
  } else {
    parts.push(el('p', 'You\'re on the phone. The key link is only shown on the PC.'));
  }
  put('lan-status', ...parts);
}

function renderCaptures(c) {
  $('analysis').textContent = c.analysis.running ? c.analysis.message : '';
  put('captures', c.captures.length ? table(c.captures, [
    ['File', f => ({text: f.name, cls: 'mono'})], ['Size', f => f.mb + ' MB', 'num'], ['Saved', f => f.modified.replace('T', ' ')],
    ['', f => {
      const span = el('span', null, 'row tight');
      span.append(button(f.report ? 'Show report' : 'Analyse', 'capture_report', {file: f.name}),
                  button(c.wireshark ? 'Open in Wireshark' : 'Open', 'capture_open', {file: f.name}));
      return span;
    }]]) : el('p', 'No captures yet.', 'empty'));
  const r = c.report;
  if (!r) return put('report');
  const parts = [el('h2', 'Report: ' + r.file)];
  parts[0].appendChild(el('span', 'analysed ' + r.analysed.replace('T', ' '), 'meta'));
  r.findings.forEach(f => parts.push(el('div', f.text, 'advice ' + f.level)));
  const bits = [`${r.packets} packets over ${r.seconds} s (${r.mb} MB${r.mbit_s ? `, ${r.mbit_s} Mbit/s` : ''})`];
  if (r.this_pc) bits.push(`this PC is ${r.this_pc}`);
  if (r.cleaned && r.cleaned.error) bits.push(r.cleaned.error);
  else if (r.cleaned && (r.cleaned.relabelled || r.cleaned.duplicates)) {
    bits.push([r.cleaned.relabelled ? 'relabelled as Wi-Fi so Wireshark reads it' : '',
               r.cleaned.duplicates ? `removed ${r.cleaned.duplicates} duplicate copies pktmon made` : ''].filter(Boolean).join(', '));
  }
  parts.push(el('p', bits.join(' · ') + '.', 'meta'));
  if (r.tshark) {
    const t = r.tshark.ack_rtt_ms;
    parts.push(el('p', `Wireshark's cross-check: ${r.tshark.resent} real retransmissions; round trips ${dash(t.p50)} ms typical, ` +
      `${dash(t.p90)} ms for the slowest 1 in 10, ${dash(t.p99)} ms for the slowest 1 in 100.`, 'meta'));
  }
  const cards = el('div', null, 'cards wide');
  const card = (title, node) => { const d = el('div', null, 'card'); d.append(el('h3', title), node); return d; };
  cards.append(
    card('What kind of traffic', table(r.protocols.filter(p => p.kb), [['Type', p => p.name], ['KB', p => p.kb, 'num'], ['Share', p => p.pct + '%', 'num']])),
    card('Busiest servers', table(r.servers, [['Server', s => s.name || s.ip], ['KB', s => s.kb, 'num'],
      ['Re-sent', s => ({text: String(s.resent), cls: s.resent ? 'lvl-mid' : 'meta'}), 'num']])),
    card('Sites looked up or visited', table(r.sites, [['Name', s => ({text: s.name, cls: 'mono'})], ['Times', s => s.count, 'num']])));
  parts.push(cards, el('p', 'Site names come from DNS lookups and the name a browser sends when opening a secure connection. ' +
    'Lookups made over encrypted DNS and QUIC connections don\'t show, so servers can appear without a name.', 'meta'));
  put('report', ...parts);
}

// ------------------------------------------------------------------ refresh loop
const RENDER = {home: renderHome, wifi: renderWifi, bluetooth: renderBluetooth, health: renderHealth,
                events: renderEvents, survey: renderSurvey, tools: renderTools};
function render() {
  $('no-monitor').hidden = monitorOn;
  if (tab === 'home') return renderHome();
  if (live) RENDER[tab]();
}
function header() {
  const bits = [];
  if (live) {
    const link = live.wifi.interfaces.find(i => i.connected);
    bits.push(link ? `${link.SSID} ${link.rssi} dBm` : 'Wi-Fi not connected');
    if (live.ping && live.ping.internet.n) bits.push(`internet ${dash(live.ping.internet.avg)} ms`);
    if (live.capture.running) bits.push('● capturing');
    if (live.csv) bits.push('● recording CSV');
    if (live.survey && live.survey.recording) bits.push('● surveying ' + live.survey.current);
    bits.push(live.admin ? 'administrator' : `updated ${time(live.time)}`);
  }
  $('status').textContent = bits.join('  ·  ');
  const warn = live ? live.events.filter(e => e.level === 'warn').length : 0;
  $('event-count').textContent = warn ? String(warn) : '';
}
async function refreshLive() {
  try {
    const data = await (await fetch('/api/live', {cache: 'no-store'})).json();
    // homenet restarted (new token): reload so actions keep working
    if (data.started && live && live.started && data.started !== live.started) return location.reload();
    monitorOn = data.monitor !== false;
    live = monitorOn ? data : null;
    header(); render();
  } catch (e) { $('status').textContent = 'Can\'t reach homenet. Is "python -m homenet web" still running?'; }
}
async function refreshBoard() {
  try { board = await (await fetch('/api/board', {cache: 'no-store'})).json(); if (tab === 'home') renderHome(); }
  catch (e) { $('board-meta').textContent = 'Can\'t reach homenet. Is "python -m homenet web" still running?'; }
}

showTab(location.hash.slice(1) || 'home');
refreshBoard(); refreshLive();
setInterval(refreshBoard, 30000);
setInterval(() => { if (!document.hidden) refreshLive(); }, 3000);
