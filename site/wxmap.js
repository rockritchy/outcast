/* Weather map for Outcast (ported from Jordan's Snowcast Oregon).
   Draws radar, observed rain and model forecast grids from maps/<region>/*.json on a canvas.
   Each box of data is a "tile": the region the map opens on, any other region (more), and a coarser one for
   the whole lower 48 (wide), which is only downloaded once the view reaches past the region.
   Usage: WXMap.mount(element, {base:'maps/pnw/', wide:'maps/us/', more:['maps/colorado/'], tz, tzLabel, radarLink, places, presets, start:{layer, preset}}) */
(function () {
  'use strict';
  const BASE = 'maps/';
  const cache = {}, loadedAt = {}, have = {}; // have: files that have arrived, by address
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

  function getJSON0(url) {
    if (!cache[url]) cache[url] = fetch(url, {cache: 'no-cache'}).then(r => { if (!r.ok) throw new Error(url + ' ' + r.status); return r.json(); }).then(d => (have[url] = d));
    return cache[url];
  }
  async function unpack(b64, cols) { // cols is given when each cell is stored as the difference from its left neighbor
    const bin = atob(b64), u = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
    const ds = new DecompressionStream('deflate');
    const buf = await new Response(new Blob([u]).stream().pipeThrough(ds)).arrayBuffer();
    const g = new Uint8Array(buf);
    if (cols) for (let i = 0; i < g.length; i++) if (i % cols) g[i] += g[i - 1];
    return g;
  }
  const decoded = new Map();
  function gridAt(key, b64, cols) {
    if (!b64) return Promise.resolve(null);
    if (!decoded.has(key)) decoded.set(key, unpack(b64, cols));
    return decoded.get(key);
  }

  /* ---------- colour scales: [upper bound, colour] bands ---------- */
  const TEMP = [[-10,'#e8d5ff'],[0,'#c7a4f0'],[5,'#9b7fe0'],[10,'#6e6ad8'],[15,'#4b72d6'],[20,'#3a8fe0'],[25,'#45b1ec'],[28,'#7fd3f2'],[32,'#bdeefa'],
    [36,'#c9f2c2'],[40,'#97df8b'],[45,'#5fc46a'],[50,'#9ed24f'],[55,'#d9e04a'],[60,'#f5d142'],[65,'#f7ae3a'],[70,'#f28a35'],[75,'#ea6133'],[80,'#d83b35'],[90,'#b0213f'],[200,'#7d1340']];
  const PREC = [[0.01,null],[0.05,'#bfe8c4'],[0.1,'#8fd69a'],[0.25,'#4fbf6b'],[0.5,'#2c9a4c'],[0.75,'#f4e04d'],[1,'#f5b43c'],[1.5,'#ef7b33'],[2,'#e04b35'],[3,'#c0284a'],[4,'#9b2a8f'],[6,'#7a3ec4'],[99,'#c9b7f5']];
  const SNOW = [[0.1,null],[1,'#cfe6fb'],[2,'#9fcdf6'],[4,'#64a9ee'],[6,'#3d82dd'],[8,'#2e5fc4'],[12,'#5a49c0'],[18,'#8a45c4'],[24,'#b84bbd'],[36,'#e0609f'],[48,'#f08aa0'],[999,'#ffd1dc']];
  const LEVEL = [[1000,'#3b2fa0'],[2000,'#3f5fd0'],[3000,'#3e8fe0'],[4000,'#45b8d8'],[5000,'#62c99a'],[6000,'#a8d561'],[7000,'#e7cf4a'],[8000,'#f19a3c'],[10000,'#e25a36'],[99999,'#b8303e']];
  const WIND = [[10,null],[20,'#cfe9f7'],[30,'#8fd0ee'],[40,'#62b4d9'],[50,'#f2d04c'],[60,'#f19a3c'],[70,'#e2543a'],[85,'#b82f62'],[999,'#7d2a8f']];
  const CLOUD = [[20,null],[40,'rgba(235,240,245,.35)'],[60,'rgba(225,230,236,.55)'],[80,'rgba(210,216,224,.72)'],[101,'rgba(190,197,206,.86)']];
  const RAIN_DBZ = [[10,'#9be7a8'],[20,'#4cc96a'],[30,'#1f9d45'],[35,'#f3e14b'],[40,'#f5b13a'],[45,'#ee7631'],[50,'#d8382f'],[60,'#a8173d'],[99,'#e05ad2']];
  const SNOW_DBZ = [[10,'#c3dcfb'],[20,'#88b6f2'],[30,'#4d86e6'],[40,'#2f55c2'],[99,'#1d2f8f']];
  const MIX_DBZ = [[10,'#e3c9f5'],[20,'#c79be8'],[30,'#a46ad6'],[40,'#8040c0'],[99,'#5c1f99']];
  const FZR_DBZ = [[10,'#ffc6dd'],[20,'#ff8fbd'],[30,'#f2549a'],[40,'#d62a7a'],[99,'#a3105a']];
  const TYPE_SCALES = [RAIN_DBZ, SNOW_DBZ, MIX_DBZ, FZR_DBZ];

  const hex = c => { if (!c) return null; if (c.startsWith('rgba')) { const m = c.match(/[\d.]+/g); return [+m[0], +m[1], +m[2], Math.round(+m[3] * 255)]; }
    return [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16), 255]; };
  function lut(scale, dec) { // 256-entry colour table from quantised value
    const t = new Uint8ClampedArray(256 * 4);
    for (let q = 0; q < 255; q++) {
      const v = dec(q); let c = null;
      for (const [hi, col] of scale) if (v < hi) { c = col; break; }
      const rgba = hex(c);
      if (rgba) t.set(rgba, q * 4);
    }
    return t;
  }
  function bandsFor(scale, v) { for (const [hi, col] of scale) if (v < hi) return col; return null; }

  const DEC = {t: q => q / 2 - 30, p: q => (q / 40) ** 2, s: q => (q / 20) ** 2, l: q => q * 50, g: q => q / 2, c: q => q / 2};
  const LAYERS = [
    {id: 'none', label: 'Map only', kind: 'none', help: 'Roads, rivers and towns with no weather layer.'},
    {id: 'radar', label: 'Radar', kind: 'radar', help: 'NOAA radar, the last 2 hours every 6 minutes, colored by type: rain, snow, mix (wet snow or sleet) and freezing rain. The type comes from the radar\'s own precip flag checked against the HRRR ground temperature.'},
    {id: 'future', label: 'Future radar', kind: 'future', k: 'p', model: 'hrrr', help: 'What radar should look like each hour for the next 18 hours, from the HRRR model, colored by rain, snow, mix and freezing rain.'},
    {id: 'temp', label: 'Temperature', kind: 'model', k: 't', scale: TEMP, unit: '°F', help: 'Air temperature 2 m above the ground. The 32° line is where blue turns green.'},
    {id: 'precip', label: 'Precip total', kind: 'model', k: 'p', scale: PREC, unit: '"', help: 'Total rain and melted snow from now until the time shown, liquid inches.', total: true},
    {id: 'snow', label: 'Snow total', kind: 'model', k: 's', scale: SNOW, unit: '"', help: 'Total snowfall from now until the time shown, inches. Model grids smooth the peaks, so resort summits often get more.', total: true},
    {id: 'level', label: 'Snow level', kind: 'model', k: 'l', scale: LEVEL, unit: ' ft', help: 'Elevation where rain turns to snow. HRRR shows the freezing level less 1,000 ft.'},
    {id: 'wind', label: 'Wind gusts', kind: 'model', k: 'g', scale: WIND, unit: ' mph', help: 'Wind gusts at 10 m (ECMWF and GFS give steady wind, not gusts). Ridge-top lifts usually see more.'},
    {id: 'cloud', label: 'Clouds', kind: 'model', k: 'c', scale: CLOUD, unit: '%', help: 'Total cloud cover. Clear areas are sunny.'},
    {id: 'obs24', label: 'Rain last 24 h', kind: 'obs', key: '24', scale: PREC, unit: '"', help: 'Measured rain and melted snow in the last 24 hours, NOAA radar corrected with rain gauges.'},
    {id: 'obs72', label: 'Rain last 3 days', kind: 'obs', key: '72', scale: PREC, unit: '"', help: 'Measured rain and melted snow in the last 72 hours, NOAA radar corrected with rain gauges.'},
  ];
  const LUT = {};
  function lutFor(L) {
    if (L.kind === 'radar' || L.kind === 'future' || L.kind === 'none') return null;
    const k = L.kind === 'obs' ? 'p' : L.k;
    const id = L.id + (L.total ? 'T' : '');
    if (!LUT[id]) LUT[id] = lut(L.scale, DEC[k]);
    return LUT[id];
  }
  const RLUT = (() => { const t = new Uint8ClampedArray(256 * 4);
    for (let q = 1; q < 256; q++) { const ty = q >> 6, d = (q & 63) + 4; if ((q & 63) === 0) continue;
      const c = hex(bandsFor(TYPE_SCALES[ty], d)); if (c) { c[3] = 235; t.set(c, q * 4); } }
    return t; })();
  const TYPE_NAMES = ['rain', 'snow', 'mix', 'freezing rain'];

  const fmtTime = (t, tz) => new Date(t * 1000).toLocaleString('en-US', {weekday: 'short', hour: 'numeric', minute: '2-digit', timeZone: tz || 'America/Los_Angeles'}).replace(':00', '');
  const fmtRel = t => { const h = Math.round((t * 1000 - Date.now()) / 36e5); return h === 0 ? 'now' : h > 0 ? (h < 48 ? `in ${h} h` : `in ${Math.round(h / 24)} days`) : (h > -48 ? `${-h} h ago` : `${Math.round(-h / 24)} days ago`); };

  const CSS = `.wxm{display:grid;gap:10px;grid-template-columns:minmax(0,1fr);min-width:0}.wxm .stage{scroll-margin:120px 0 96px}.wxm *{min-width:0;box-sizing:border-box}.wxm .row{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.wxm .chips{display:flex;gap:6px;overflow-x:auto;padding-bottom:2px;scrollbar-width:thin;margin:0;max-width:none}
@media(min-width:700px){.wxm .chips{flex-wrap:wrap;overflow:visible}.wxm .chips button{flex:1 0 auto}}
/* ten areas: two even rows of five where they fit */
@media(min-width:960px){.wxm .chips[data-r=presets]:has(button:nth-child(10):last-child){display:grid;grid-template-columns:repeat(5,minmax(0,1fr))}}
.wxm button{font:inherit;font-size:14px;min-height:40px;padding:8px 13px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer;white-space:nowrap;flex:none}
.wxm button[aria-pressed=true]{background:var(--wxa,#0d2f47);border-color:var(--wxa,#0d2f47);color:#fff;font-weight:600}
.wxm button:focus-visible{outline:3px solid var(--wxa,#1f78b4);outline-offset:2px}
.wxm .stage{position:relative;border-radius:14px;overflow:hidden;background:#20303c;touch-action:none;user-select:none}
.wxm canvas{display:block;width:100%}
.wxm .zoom{position:absolute;right:8px;top:8px;display:grid;gap:6px}.wxm .zoom button{width:40px;padding:0;font-size:20px;line-height:1;background:rgba(255,255,255,.92);color:#123;border:0}
.wxm .stamp{position:absolute;left:8px;top:8px;background:rgba(10,20,28,.78);color:#fff;border-radius:10px;padding:6px 10px;font-size:14px;line-height:1.3;max-width:70%}
.wxm .stamp b{font-size:16px}
.wxm .read{position:absolute;left:8px;bottom:8px;background:rgba(255,255,255,.95);color:#0c1f2c;border-radius:10px;padding:6px 10px;font-size:14px;max-width:80%;display:none}
.wxm .time{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:8px;align-items:center}
.wxm input[type=range]{width:100%;height:40px;accent-color:var(--wxa,#1f78b4)}
.wxm .legend{display:flex;flex-wrap:wrap;gap:0;border-radius:8px;overflow:hidden;font-size:13px}
.wxm .legend span{flex:1 0 auto;min-width:34px;padding:3px 4px;text-align:center;color:#0c1f2c}
.wxm .legend span.d{color:#fff}
.wxm .help{font-size:14px;color:var(--mute);margin:0}
.wxm .stage [data-r=cam]:empty{display:none}.wxm .stage [data-r=cam]{position:absolute;inset:6px;z-index:5;display:flex}
.wxm .cam{flex:1;display:flex;flex-direction:column;gap:6px;border-radius:14px;padding:10px;background:rgba(12,24,33,.94);color:#fff;box-shadow:0 8px 28px rgba(0,0,0,.4)}
.wxm .cam .ct{display:flex;align-items:center;gap:8px}.wxm .cam .ct b{flex:1;font-size:16px;line-height:1.2}
.wxm .cam img{flex:1;min-height:0;width:100%;object-fit:contain;border-radius:8px;display:block;background:#20303c}
.wxm .cam .cb{display:flex;align-items:center;gap:8px;font-size:12.5px;color:#c9d6df}.wxm .cam .cb span{flex:1}
.wxm .cam a{font-weight:800;color:#8fd3ff}.wxm .cam button{border:0;border-radius:999px;background:#fff;color:#10202b;font-weight:800;font-size:14px;min-height:36px;padding:0 14px;cursor:pointer}
.wxm .camrow{display:flex;gap:10px;overflow-x:auto;scroll-snap-type:x mandatory;padding-bottom:4px}
.wxm .camrow button{display:grid;flex:none;gap:4px;padding:0;border-radius:12px;width:170px;background:var(--card);overflow:hidden;scroll-snap-align:start;text-align:start;white-space:normal}
.wxm .camrow img{width:170px;aspect-ratio:4/3;object-fit:cover;background:#20303c;display:block}
.wxm .camrow span{padding:2px 8px 8px;font-size:14px;line-height:1.3}
@media(prefers-reduced-motion:reduce){.wxm *{transition:none!important}}`;

  function drop(base) {
    for (const k of Object.keys(cache)) if (k.startsWith(base)) { delete cache[k]; delete have[k]; }
    for (const k of [...decoded.keys()]) if (k.startsWith(base)) decoded.delete(k);
  }

  function mount(root, cfg) {
    if (!document.getElementById('wxm-css')) { const s = document.createElement('style'); s.id = 'wxm-css'; s.textContent = CSS; document.head.appendChild(s); }
    const st = {layer: cfg.start?.layer || 'radar', model: 'nbm', i: 0, view: null, playing: null, sel: null, tz: cfg.tz || 'America/Los_Angeles'};
    const presets = cfg.presets;
    const mk = (base, kind) => ({base, kind, idx: null, bm: null, terrain: null, asked: false, failed: false});
    const HOME = mk(cfg.base || BASE, 'home'), MORE = (cfg.more || []).map(b => mk(b, 'more')), WIDE = cfg.wide ? mk(cfg.wide, 'wide') : null;
    const TILES = [HOME, ...MORE, ...(WIDE ? [WIDE] : [])];
    const getJSON = name => getJSON0(HOME.base + name);
    // each tile has its own folder; keys start with it so tiles never share decoded grids
    const grid = (T, key, b64, res) => gridAt(T.base + key, b64, T.idx.enc === 'dx' ? size(T, res)[1] : 0);
    const size = (T, res) => [Math.round((T.idx.bbox[0] - T.idx.bbox[1]) / res) + 1, Math.round((T.idx.bbox[3] - T.idx.bbox[2]) / res) + 1];
    for (const {base} of TILES) if (Date.now() - (loadedAt[base] || 0) > 20 * 60e3) { // maps update hourly: drop cached files after 20 minutes
      drop(base); loadedAt[base] = Date.now();
    }
    root.innerHTML = `<div class="wxm">
      <div class="chips" role="group" aria-label="Map layer" data-r="layers"></div>
      <div class="chips" role="group" aria-label="Weather model" data-r="models"></div>
      <div class="stage"><canvas aria-label="Weather map"></canvas><div class="stamp" aria-live="polite"></div>
        <div class="zoom"><button type="button" data-z="1" aria-label="Zoom in">+</button><button type="button" data-z="-1" aria-label="Zoom out">&minus;</button></div><div class="read"></div><div data-r="cam"></div></div>
      <div class="time"><button type="button" data-r="play" aria-label="Play">Play</button><input type="range" min="0" max="0" value="0" aria-label="Map time" data-r="slider"><button type="button" data-r="next" aria-label="Next time">Next</button></div>
      <div class="legend" data-r="legend"></div>
      <p class="help" data-r="help"></p>
      <div class="chips" role="group" aria-label="Map area" data-r="presets"></div>
      <div data-r="camstrip"></div>
      <p class="help" data-r="foot"></p></div>`;
    const $ = s => root.querySelector(`[data-r="${s}"]`);
    const canvas = root.querySelector('canvas'), stage = root.querySelector('.stage'), stamp = root.querySelector('.stamp'), read = root.querySelector('.read');
    let IDX = null, baseImg = null, baseKey = '', CAMS = []; // IDX: the home region's index, which sets the times on the slider
    const blobs = {};
    const THUMBS = {};
    let thumbsAsked = false;
    function loadThumbs() {
      if (thumbsAsked) return; thumbsAsked = true;
      getJSON('cams.json').then(m => { for (const c of CAMS) { const u = m[c.id]; if (typeof u !== 'string' || !u.startsWith('data:image/')) continue; const im = new Image(); im.onload = () => { clearTimeout(st.thT); st.thT = setTimeout(draw, 150); }; im.src = u; THUMBS[c.id] = im; } }).catch(() => {});
    }
    const camSrc = c => getJSON('cams.json').then(m => m[c.id] || null).catch(() => null);

    const setPreset = p => { st.view = {lat: (p.bbox[0] + p.bbox[1]) / 2, lon: (p.bbox[2] + p.bbox[3]) / 2, span: p.bbox[0] - p.bbox[1], fitLon: p.bbox[3] - p.bbox[2]}; st.preset = p.name; };
    setPreset(presets.find(p => p.name === cfg.start?.preset) || presets[0]);
    // Remember the last layer, model and view on this device, one per region (cfg.remember is the storage key).
    const keep = () => { if (!cfg.remember) return; try { localStorage.setItem(cfg.remember, JSON.stringify({layer: st.layer, model: st.model, preset: st.preset, lat: st.view.lat, lon: st.view.lon, span: st.view.span})); } catch (e) {} };
    try {
      const o = cfg.remember && JSON.parse(localStorage.getItem(cfg.remember) || 'null');
      if (o) {
        if (LAYERS.some(l => l.id === o.layer && l.kind !== 'none')) st.layer = o.layer;
        if (typeof o.model === 'string') st.model = o.model;
        const p = presets.find(x => x.name === o.preset);
        if (p) setPreset(p); else if ([o.lat, o.lon, o.span].every(Number.isFinite) && o.span > 0) { st.view = {lat: o.lat, lon: o.lon, span: o.span}; st.preset = null; }
      }
    } catch (e) {}

    function bounds(W, H) {
      const v = st.view;
      if (v.fitLon) { v.span = Math.max(v.span, v.fitLon * Math.cos(v.lat * Math.PI / 180) * H / W); v.fitLon = 0; }
      const latSpan = v.span, lonSpan = latSpan * (W / H) / Math.cos(v.lat * Math.PI / 180);
      return {n: v.lat + latSpan / 2, s: v.lat - latSpan / 2, w: v.lon - lonSpan / 2, e: v.lon + lonSpan / 2};
    }
    const L = () => LAYERS.find(l => l.id === st.layer);
    async function loadTile(T) {
      if (T.asked) return; T.asked = true;
      try {
        const [idx, bm] = await Promise.all([getJSON0(T.base + 'index.json'), getJSON0(T.base + 'basemap.json')]);
        const rows = Math.round((bm.bbox[0] - bm.bbox[1]) / bm.res) + 1, cols = Math.round((bm.bbox[3] - bm.bbox[2]) / bm.res) + 1;
        const g = await unpack(bm.terrain, bm.enc === 'dx' ? cols : 0);
        T.idx = idx; T.bm = bm; T.terrain = {g, rows, cols};
      } catch (e) { T.failed = true; if (T === HOME) throw e; }
      if (T !== HOME) later();
    }
    const holds = (bb, b) => bb[0] >= b.n && bb[1] <= b.s && bb[2] <= b.w && bb[3] >= b.e;
    const meets = (bb, b) => bb[0] > b.s && bb[1] < b.n && bb[2] < b.e && bb[3] > b.w;
    const DETAIL = 12; // degrees tall: above this only the coarse lower-48 tile is drawn
    // Tiles to draw for a view, coarse first. Starts any download the view needs; the map redraws when it lands.
    function tilesFor(b) {
      const all = [HOME, ...MORE], near = b.n - b.s <= DETAIL || !WIDE || WIDE.failed;
      if (near) for (const T of MORE) if (!T.asked && meets((cfg.boxes || {})[T.base] || [90, -90, -180, 180], b)) loadTile(T);
      const fine = near ? all.filter(T => T.idx && meets(T.bm.bbox, b)) : [];
      if (fine.some(T => holds(T.bm.bbox, b)) || !WIDE) return fine;
      loadTile(WIDE);
      return WIDE.idx ? [WIDE, ...fine] : near ? fine : [HOME];
    }
    const pending = () => TILES.some(T => T.asked && !T.idx && !T.failed);

    function drawChips() {
      $('layers').innerHTML = LAYERS.filter(l => cfg.layers ? cfg.layers.includes(l.id) : l.kind !== 'none').map(l => `<button type="button" data-l="${l.id}" aria-pressed="${l.id === st.layer}">${l.label}</button>`).join('');
      const lay = L();
      const ms = lay.kind === 'model' && !lay.model ? IDX.models.filter(m => m.files[lay.k]) : [];
      $('models').style.display = ms.length ? '' : 'none';
      $('models').innerHTML = ms.map(m => `<button type="button" data-m="${m.key}" aria-pressed="${m.key === st.model}">${esc(m.label)}</button>`).join('');
      $('presets').innerHTML = presets.map(p => `<button type="button" data-p="${esc(p.name)}" aria-pressed="${p.name === st.preset}">${esc(p.name)}</button>`).join('');
    }
    function legend() {
      const lay = L();
      let sc, fmt;
      if (lay.kind === 'none') { $('legend').innerHTML = ''; return; }
      if (lay.kind === 'radar' || lay.kind === 'future') {
        const g = (n, sc) => `<span class="${n === 'Rain' || n === 'Freezing rain' ? '' : 'd'}" style="flex:1 0 45%;text-align:left;padding:4px 8px;background:linear-gradient(90deg,${sc.map(x => x[1]).join(',')})">${n}</span>`;
        $('legend').innerHTML = g('Rain', RAIN_DBZ.slice(0, 7)) + g('Snow', SNOW_DBZ) + g('Mix (sleet, wet snow)', MIX_DBZ) + g('Freezing rain', FZR_DBZ);
        return;
      }
      sc = lay.scale; const u = lay.unit;
      const dark = c => { const h = hex(c); return h && (h[0] * .3 + h[1] * .59 + h[2] * .11) < 120; };
      let lo = null;
      $('legend').innerHTML = sc.map(([hi, c]) => { const lab = lo == null ? `<${hi}` : (hi > 900 ? `${lo}+` : `${lo}`); lo = hi; if (!c) return ''; return `<span class="${dark(c) ? 'd' : ''}" style="background:${c}">${lab}${u.trim() === '"' ? '"' : ''}</span>`; }).join('');
    }

    function current() {
      const lay = L();
      if (lay.kind === 'none') return {times: [], res: IDX.res_m};
      if (lay.kind === 'radar') return {times: IDX.radar?.times || [], res: IDX.res_r};
      if (lay.kind === 'obs') return {times: [IDX.radar?.observed?.[lay.key]].filter(Boolean), res: IDX.res_r};
      const m = IDX.models.find(x => x.key === (lay.model || st.model)) || IDX.models[0];
      return {times: m.times, res: IDX.res_m, m};
    }

    // The files a layer needs from one tile, and which of its frames matches the time on the slider.
    function plan(T) {
      const lay = L(), cur = current(), t = cur.times[st.i], I = T.idx;
      if (lay.kind === 'none') return {files: []};
      const near = (times, slack) => { let j = -1, bd = slack; times.forEach((x, i) => { const d = Math.abs(x - t); if (d <= bd) { bd = d; j = i; } }); return j; };
      if (lay.kind === 'radar') { const i = I.radar ? near(I.radar.times, 600) : -1; return i < 0 ? null : {files: [I.radar.file], i}; }
      if (lay.kind === 'obs') return I.radar?.observed?.[lay.key] ? {files: ['observed.json']} : null;
      const m = I.models.find(x => x.key === cur.m?.key); if (!m || !m.files[lay.k]) return null;
      const i = near(m.times, 1800); if (i < 0) return null;
      return {files: lay.kind === 'future' ? [m.files.p, m.files.y].filter(Boolean) : [m.files[lay.k]], i, m};
    }
    // One tile's grid for the layer and time on screen. wait=false returns null while its files are still downloading.
    async function layerData(T, wait) {
      const lay = L(), p = plan(T); if (!p || !p.files.length) return null;
      const urls = p.files.map(f => T.base + f);
      if (T.bad?.[urls[0]]) return null;
      if (!wait && !urls.every(u => have[u])) { const seen = st.layer + st.model; Promise.all(urls.map(getJSON0)).then(() => { if (seen === st.layer + st.model) later(); }, () => { T.bad = {...T.bad, [urls[0]]: 1}; later(); }); return {wait: true}; }
      const D = await Promise.all(urls.map(getJSON0)), d = D[0], {res_m, res_r} = T.idx, i = p.i;
      const dget = k => decoded.get(T.base + k), dhas = k => decoded.has(T.base + k), dset = (k, v) => decoded.set(T.base + k, v);
      if (lay.kind === 'radar') return {g: await grid(T, 'radar' + i, d.frames[i], res_r), res: res_r, radar: true};
      if (lay.kind === 'obs') return {g: await grid(T, 'obs' + lay.key, d[lay.key]?.d, res_r), res: res_r};
      const m = p.m, fn = p.files[0];
      if (lay.kind === 'future') {
        const key = 'fut' + m.key + i;
        if (!dhas(key)) dset(key, (async () => {
          const P = await grid(T, fn + i, d.frames[i], res_m), Y = D[1] ? await grid(T, m.files.y + i, D[1].frames[i], res_m) : null;
          const out = new Uint8Array(P.length);
          for (let x = 0; x < P.length; x++) {
            if (P[x] === 255) continue;
            const mmh = (P[x] / 40) ** 2 * 25.4; if (mmh < 0.1) continue;
            const dbz = 10 * Math.log10(200 * mmh ** 1.6), y = Y ? Y[x] : 1; if (!y || y === 255) continue;
            out[x] = ((y - 1) << 6) | Math.max(1, Math.min(63, Math.round(dbz - 4)));
          }
          return out; })());
        return {g: await dget(key), res: res_m, radar: true};
      }
      if (lay.total) { // running total from the first frame to this one, as a float grid
        const key = fn + 'T' + i;
        if (!dhas(key)) dset(key, (async () => {
          const dec = DEC[lay.k]; let acc = null;
          for (let j = 1; j <= i; j++) { const q = await grid(T, fn + j, d.frames[j], res_m); if (!q) continue; if (!acc) acc = new Float32Array(q.length); for (let x = 0; x < q.length; x++) if (q[x] < 255) acc[x] += dec(q[x]); }
          return acc || new Float32Array((await grid(T, fn + '0', d.frames[0], res_m)).length); })());
        return {f: await dget(key), res: res_m, k: lay.k};
      }
      return {g: await grid(T, fn + i, d.frames[i], res_m), res: res_m};
    }

    function quant(k, v) { return k === 'p' ? Math.min(254, Math.round(Math.sqrt(v) * 40)) : Math.min(254, Math.round(Math.sqrt(v) * 20)); }

    // The pixels of a W x H view that a box covers: [left, top, right, bottom], right and bottom not included.
    function pixels(bb, b, W, H) {
      const x = lon => (lon - b.w) / (b.e - b.w) * W, y = lat => (b.n - lat) / (b.n - b.s) * H, c = (v, m) => Math.max(0, Math.min(m, Math.ceil(v)));
      return [c(x(bb[2]), W), c(y(bb[0]), H), c(x(bb[3]), W), c(y(bb[1]), H)];
    }
    function baseLayer(W, H, b, tiles) {
      const key = [W, H, b.n, b.w, b.e].map(x => x.toFixed(4)).join() + tiles.map(T => T.base).join();
      if (key === baseKey) return baseImg;
      const img = new ImageData(W, H), d = img.data;
      for (let o = 0; o < d.length; o += 4) { d[o] = 32; d[o + 1] = 52; d[o + 2] = 66; d[o + 3] = 255; }
      for (const T of tiles) baseTile(T, d, W, H, b);
      baseKey = key; baseImg = img; return img;
    }
    function baseTile(tile, d, W, H, b) {
      const {bm, terrain} = tile, [N0, , W0] = bm.bbox, res = bm.res, rows = terrain.rows, cols = terrain.cols, T = terrain.g;
      const dy = (b.n - b.s) / H, dx = (b.e - b.w) / W, sh = 0.9 * Math.sqrt(0.02 / res); // coarser cells have bigger steps between them
      const [X0, Y0, X1, Y1] = pixels(bm.bbox, b, W, H);
      const bil = (fy, fx) => { const y0 = Math.floor(fy), x0 = Math.floor(fx), ty = fy - y0, tx = fx - x0, i = y0 * cols + x0;
        const a = T[i], b2 = T[i + 1], c = T[i + cols], d2 = T[i + cols + 1]; if (a === 255 || b2 === 255 || c === 255 || d2 === 255) return -1;
        return (a * (1 - tx) + b2 * tx) * (1 - ty) + (c * (1 - tx) + d2 * tx) * ty; };
      for (let py = Y0; py < Y1; py++) {
        const lat = b.n - py * dy, fy = Math.max(1, Math.min(rows - 2.01, (N0 - lat) / res));
        for (let px = X0; px < X1; px++) {
          const lon = b.w + px * dx, fx = Math.max(1, Math.min(cols - 2.01, (lon - W0) / res)), o = (py * W + px) * 4;
          let r = 32, g = 52, bl = 66;
          const e = bil(fy, fx);
          if (e >= 0) {
            const slope = (bil(fy, fx + 1) - bil(fy, fx - 1) + bil(fy + 1, fx) - bil(fy - 1, fx)) * 0.5 * sh; // light from the north-west
            const ft = e * 50, base = ft < 1500 ? [196, 204, 188] : ft < 4000 ? [204, 204, 190] : ft < 7000 ? [214, 210, 200] : [236, 236, 236];
            const k = Math.max(-45, Math.min(45, slope * 4));
            r = base[0] + k; g = base[1] + k; bl = base[2] + k;
          }
          d[o] = r; d[o + 1] = g; d[o + 2] = bl;
        }
      }
    }

    let drawing = 0;
    let keepT = 0;
    async function draw() {
      clearTimeout(keepT); keepT = setTimeout(keep, 400);
      if (!IDX) return;
      const my = ++drawing;
      const dpr = Math.min(1.5, devicePixelRatio || 1), cw = stage.clientWidth || 360, ch = Math.round(Math.min(Math.max(cw * (cfg.tall || 0.7), 300), Math.max(620, innerHeight * 0.72)));
      const W = Math.round(cw * dpr), H = Math.round(ch * dpr);
      canvas.style.height = ch + 'px';
      if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
      const ctx = canvas.getContext('2d'), b = bounds(W, H), lay = L();
      const tiles = tilesFor(b);
      let err = false, loading = pending(), parts = [];
      await Promise.all(tiles.map(async (T, i) => { // the home region is waited for; the others fill in when they arrive
        try { const x = await layerData(T, T === HOME); if (x?.wait) loading = true; else if (x && (x.g || x.f)) parts[i] = {T, ...x}; }
        catch (e) { if (T === HOME) err = true; }
      }));
      if (my !== drawing) return;
      const img = new ImageData(new Uint8ClampedArray(baseLayer(W, H, b, tiles).data), W, H), d = img.data;
      parts = parts.filter(Boolean);
      const fineBoxes = parts.filter(p => p.T !== WIDE).map(p => pixels(p.T.idx.bbox, b, W, H));
      for (const p of parts) paint(p, d, W, H, b, p.T === WIDE ? fineBoxes : []);
      ctx.putImageData(img, 0, 0);
      overlay(ctx, W, H, b, dpr, tiles);
      const cur = current(), t = cur.times[st.i];
      const what = lay.kind === 'model' && cur.m && !cur.m.files[lay.k] ? `${cur.m.label} has no ${lay.label.toLowerCase()} map` : err ? 'Map data could not load' : '';
      stamp.innerHTML = what ? esc(what) : `<b>${esc(lay.label)}</b>${cur.m && !lay.model ? ' &middot; ' + esc(cur.m.label) : ''}<br>${t ? esc(fmtTime(t, st.tz)) + (cfg.tzLabel ? ' ' + esc(cfg.tzLabel) : '') + ' &middot; ' + fmtRel(t) : ''}${loading ? '<br>Loading more map…' : ''}`;
      if (st.sel) readout();
    }

    // Draw one tile's weather over the terrain, leaving the pixel boxes in `skip` to a finer tile.
    function paint(data, d, W, H, b, skip) {
      const lay = L(), {bbox} = data.T.idx, N0 = bbox[0], W0 = bbox[2], res = data.res, [rows, cols] = size(data.T, res);
      const lutT = lutFor(lay), src = data.g || null, flt = data.f || null, [X0, Y0, X1, Y1] = pixels(bbox, b, W, H);
      const dy = (b.n - b.s) / H, dx = (b.e - b.w) / W, alpha = data.radar || lay.id === 'cloud' ? 1 : 0.78;
      for (let py = Y0; py < Y1; py++) {
        const fy = (N0 - (b.n - py * dy)) / res; if (fy < 0 || fy > rows - 1) continue;
        const y0 = Math.floor(fy), y1 = Math.min(rows - 1, y0 + 1), ty = fy - y0, row = skip.filter(s => py >= s[1] && py < s[3]);
        for (let px = X0; px < X1; px++) {
          const s = row.find(k => px >= k[0] && px < k[2]); if (s) { px = s[2] - 1; continue; }
          const fx = ((b.w + px * dx) - W0) / res; if (fx < 0 || fx > cols - 1) continue;
          let q;
          if (data.radar) {
            const x0 = Math.floor(fx), x1 = Math.min(cols - 1, x0 + 1), tx = fx - x0, iy0 = y0 * cols, iy1 = y1 * cols;
            const v = ((src[iy0 + x0] & 63) * (1 - tx) + (src[iy0 + x1] & 63) * tx) * (1 - ty) + ((src[iy1 + x0] & 63) * (1 - tx) + (src[iy1 + x1] & 63) * tx) * ty;
            if (v < 1) continue;
            const c = src[Math.round(fy) * cols + Math.round(fx)];
            const ty2 = (c & 63 ? c : Math.max(src[iy0 + x0], src[iy0 + x1], src[iy1 + x0], src[iy1 + x1])) >> 6;
            q = (ty2 << 6) | Math.round(v);
          } else {
            const x0 = Math.floor(fx), x1 = Math.min(cols - 1, x0 + 1), tx = fx - x0;
            const A = flt || src, i00 = y0 * cols + x0, i01 = y0 * cols + x1, i10 = y1 * cols + x0, i11 = y1 * cols + x1;
            if (!flt && (A[i00] === 255 || A[i01] === 255 || A[i10] === 255 || A[i11] === 255)) continue;
            const v = (A[i00] * (1 - tx) + A[i01] * tx) * (1 - ty) + (A[i10] * (1 - tx) + A[i11] * tx) * ty;
            q = flt ? quant(data.k, v) : Math.round(v);
          }
          const T = data.radar ? RLUT : lutT, o4 = q * 4, a = T[o4 + 3] / 255 * alpha;
          if (!a) continue;
          const o = (py * W + px) * 4;
          d[o] = d[o] * (1 - a) + T[o4] * a; d[o + 1] = d[o + 1] * (1 - a) + T[o4 + 1] * a; d[o + 2] = d[o + 2] * (1 - a) + T[o4 + 2] * a;
        }
      }
    }

    const XY = (b, W, H) => (lat, lon) => [(lon - b.w) / (b.e - b.w) * W, (b.n - lat) / (b.n - b.s) * H];
    const inBox = (bb, lat, lon) => lat <= bb[0] && lat >= bb[1] && lon >= bb[2] && lon <= bb[3];
    function overlay(ctx, W, H, b, dpr, tiles) {
      const P = XY(b, W, H), span = b.n - b.s, zoom = (IDX.bbox[0] - IDX.bbox[1]) / span, far = span > DETAIL;
      const fine = tiles.filter(T => T !== WIDE), boxes = fine.map(T => { const [x0, y0] = P(T.bm.bbox[0], T.bm.bbox[2]), [x1, y1] = P(T.bm.bbox[1], T.bm.bbox[3]); return [x0, y0, x1 - x0, y1 - y0]; });
      const poly = (arr, style, w) => { ctx.strokeStyle = style; ctx.lineWidth = w * dpr; ctx.beginPath();
        for (const ln of arr) { for (let i = 0; i < ln.length; i += 2) { const [x, y] = P(ln[i + 1], ln[i]); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); } } ctx.stroke(); };
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      for (const T of tiles) { // each tile's lines stay inside its own box, and the coarse ones outside the finer boxes
        ctx.save(); ctx.beginPath();
        if (T === WIDE) { ctx.rect(0, 0, W, H); for (const k of boxes) ctx.rect(...k); ctx.clip('evenodd'); }
        else if (tiles.length > 1) { ctx.rect(...boxes[fine.indexOf(T)]); ctx.clip(); }
        const BM = T.bm;
        poly(BM.lakes, 'rgba(40,110,170,.8)', 1);
        poly(BM.rivers, `rgba(40,110,190,${far ? .5 : .75})`, zoom > 2 ? 1.6 : far ? 0.7 : 1);
        poly(BM.coast, 'rgba(20,40,55,.9)', 1.2);
        if (!far) poly(BM.roads, 'rgba(255,255,255,.95)', zoom > 2 ? 3 : 2.2);
        poly(BM.roads, `rgba(150,40,40,${far ? .4 : .85})`, zoom > 2 ? 1.4 : far ? 0.8 : 1);
        poly(BM.states, 'rgba(20,30,40,.75)', 1.4);
        ctx.restore();
      }
      ctx.textBaseline = 'middle';
      // names are placed one at a time and skipped when they would cover one already there
      const taken = [], free = r => !taken.some(q => r[0] < q[2] && r[2] > q[0] && r[1] < q[3] && r[3] > q[1]);
      const label = (x, y, t, bold) => {
        ctx.font = `${bold ? 700 : 500} ${Math.round((bold ? 13 : 12) * dpr)}px system-ui,sans-serif`;
        const w = ctx.measureText(t).width, h = 8 * dpr, r = [x - 2 * dpr, y - h, x + w + 3 * dpr, y + h]; if (!free(r)) return false; taken.push(r);
        ctx.lineWidth = 3 * dpr; ctx.strokeStyle = 'rgba(255,255,255,.9)'; ctx.strokeText(t, x, y); ctx.fillStyle = '#10202b'; ctx.fillText(t, x, y); return true; };
      const on = (x, y, m) => x >= -m && y >= -m && x <= W + m && y <= H + m, k = far ? 0.65 : 1, marks = [];
      for (const p of cfg.places || []) { const [x, y] = P(p.lat, p.lon); if (on(x, y, 20)) { marks.push([p, x, y]); if (!far) taken.push([x - 7 * dpr, y - 8 * dpr, x + 7 * dpr, y + 5 * dpr]); } }
      for (const [p, x, y] of marks) {
        ctx.fillStyle = cfg.placeColor || '#0d2f47'; ctx.strokeStyle = '#fff'; ctx.lineWidth = 2 * k * dpr; ctx.beginPath();
        if (p.kind === 'river') ctx.arc(x, y, 6 * k * dpr, 0, 7); else { ctx.moveTo(x, y - 8 * k * dpr); ctx.lineTo(x + 7 * k * dpr, y + 5 * k * dpr); ctx.lineTo(x - 7 * k * dpr, y + 5 * k * dpr); ctx.closePath(); }
        ctx.fill(); ctx.stroke(); }
      if (!far) for (const [p, x, y] of marks) { 
        ctx.font = `700 ${Math.round(13 * dpr)}px system-ui,sans-serif`; const w = ctx.measureText(p.name).width;
        const right = x + 10 * dpr, left = x - 12 * dpr - w; // the other side when the first is off the edge or taken
        for (const lx of right + w > W ? [left] : [right, left]) if (label(lx, y, p.name, true)) break; }
      const big = far ? (span > 20 ? 1500000 : 600000) : zoom > 2 ? 8000 : span > 7 ? 100000 : 40000;
      const towns = far ? [] : (cfg.towns || []).slice();
      for (const T of tiles) for (const t of T.bm.towns) if (t.pop > big && !(T === WIDE && fine.some(F => inBox(F.bm.bbox, t.lat, t.lon)))) towns.push({name: t.n, lat: t.lat, lon: t.lon});
      for (const t of towns) { const [x, y] = P(t.lat, t.lon); if (!on(x, y, 0) || !label(x + 5 * dpr, y, t.name)) continue;
        ctx.fillStyle = '#10202b'; ctx.beginPath(); ctx.arc(x, y, 2.5 * dpr, 0, 7); ctx.fill(); }
      const pinZoom = cfg.camZoom ?? 1.8, thumbs = zoom >= (cfg.thumbZoom ?? 4.5);
      if (thumbs) loadThumbs();
      const tw = 76 * dpr, th = 57 * dpr; st.camBoxes = []; const placed = [];
      const camList = (zoom >= pinZoom || st.sel?.cam ? CAMS : []).slice().sort((a, b) => (st.sel?.cam === a) - (st.sel?.cam === b));
      for (const c of camList) { const [x, y] = P(c.lat, c.lon); if (x < -tw || y < -th || x > W + tw || y > H + th) continue; if (zoom < pinZoom && st.sel?.cam !== c) continue;
        const im = thumbs && THUMBS[c.id];
        const bx = x - tw / 2, by = y - th - 9 * dpr, on = st.sel?.cam === c;
        const crowded = !on && placed.some(q => bx < q[0] + tw + 4 * dpr && bx + tw + 4 * dpr > q[0] && by < q[1] + th + 4 * dpr && by + th + 4 * dpr > q[1]);
        if (im && im.complete && im.naturalWidth && !crowded) { placed.push([bx, by]);
          ctx.fillStyle = on ? '#ff8a00' : '#fff'; ctx.fillRect(bx - 3 * dpr, by - 3 * dpr, tw + 6 * dpr, th + 6 * dpr);
          ctx.beginPath(); ctx.moveTo(x - 6 * dpr, by + th + 3 * dpr); ctx.lineTo(x, y); ctx.lineTo(x + 6 * dpr, by + th + 3 * dpr); ctx.fill();
          ctx.drawImage(im, bx, by, tw, th);
          st.camBoxes.push({c, x0: bx / dpr, y0: by / dpr, x1: (bx + tw) / dpr, y1: (y) / dpr});
          continue;
        }
        st.camBoxes.push({c, x0: x / dpr - 16, y0: y / dpr - 16, x1: x / dpr + 16, y1: y / dpr + 16});
        ctx.fillStyle = st.sel?.cam === c ? '#ff8a00' : '#1b1b1b'; ctx.strokeStyle = '#fff'; ctx.lineWidth = 1.5 * dpr; const s = 6 * dpr;
        ctx.fillRect(x - s, y - s * 0.75, s * 2, s * 1.5); ctx.strokeRect(x - s, y - s * 0.75, s * 2, s * 1.5); ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(x, y, s * 0.4, 0, 7); ctx.fill(); }
      if (st.sel && !st.sel.cam) { const [x, y] = P(st.sel.lat, st.sel.lon); ctx.strokeStyle = '#ff8a00'; ctx.lineWidth = 2.5 * dpr; ctx.beginPath(); ctx.arc(x, y, 7 * dpr, 0, 7); ctx.stroke(); }
    }

    async function valueAt(lat, lon) {
      const lay = L(), at = TILES.filter(T => T.idx && inBox(T.idx.bbox, lat, lon)); let data = null, T = null; // finest tile first
      for (T of at) { try { data = await layerData(T, true); } catch (e) { data = null; } if (data) break; }
      if (!data) return null;
      const {bbox} = T.idx, [rows, cols] = size(T, data.res), iy = Math.round((bbox[0] - lat) / data.res), ix = Math.round((lon - bbox[2]) / data.res);
      if (iy < 0 || ix < 0 || iy >= rows || ix >= cols) return null;
      const i = iy * cols + ix;
      if (data.f) return data.f[i];
      if (!data.g) return null;
      const q = data.g[i];
      if (data.radar) { if (!q) return lay.kind === 'future' ? 'Dry' : 'Nothing on radar'; const d = (q & 63) + 4; return `${d < 20 ? 'Light' : d < 35 ? 'Moderate' : 'Heavy'} ${TYPE_NAMES[q >> 6]}`; }
      if (q === 255) return null;
      return DEC[lay.kind === 'obs' ? 'p' : lay.k](q);
    }
    function nearestName(lat, lon) {
      const all = (cfg.places || []).concat(cfg.towns || [], TILES.flatMap(T => (T.bm?.towns || []).map(t => ({name: t.n, lat: t.lat, lon: t.lon}))));
      let best = null, bd = 1e9; for (const p of all) { const dd = (p.lat - lat) ** 2 + ((p.lon - lon) * Math.cos(lat * Math.PI / 180)) ** 2; if (dd < bd) { bd = dd; best = p; } }
      const km = Math.sqrt(bd) * 111; return best ? (km < 4 ? best.name : `${Math.round(km * 0.621)} mi from ${best.name}`) : '';
    }
    async function readout() {
      const s = st.sel; if (!s || s.cam) { read.style.display = 'none'; return; }
      const v = await valueAt(s.lat, s.lon), lay = L();
      let txt = v == null ? 'No data here' : typeof v === 'string' ? v : lay.k === 't' ? Math.round(v) + '°F' : lay.k === 'l' ? Math.round(v / 100) * 100 + ' ft' : lay.k === 'g' ? Math.round(v) + ' mph' : lay.k === 'c' ? Math.round(v) + '% cloud' : (v < 0.01 ? 'None' : (lay.k === 's' ? v.toFixed(v < 10 ? 1 : 0) : v.toFixed(2)) + '"');
      read.innerHTML = `<b>${esc(txt)}</b> &middot; ${esc(nearestName(s.lat, s.lon))}`; read.style.display = 'block';
    }

    function nearCams() { const W = canvas.width, H = canvas.height, b = bounds(W, H); return CAMS.filter(c => { const [x, y] = XY(b, W, H)(c.lat, c.lon); return x >= 0 && y >= 0 && x <= W && y <= H; }).sort((a, b2) => a.lon - b2.lon); }
    function showCam(c) {
      const box = $('cam');
      if (!c) { box.innerHTML = ''; return; }
      const list = nearCams(); const k = list.indexOf(c), many = list.length > 1 && k >= 0;
      box.innerHTML = `<div class="cam" role="dialog" aria-label="${esc(c.name)}"><div class="ct"><b>${esc(c.name)}</b><button type="button" data-cx="close" aria-label="Close picture">Close</button></div><img alt="Camera view: ${esc(c.name)}"><div class="cb">${many ? '<button type="button" data-cx="prev" aria-label="Previous camera">&lsaquo;</button>' : ''}<span>Taken ${esc(fmtTime(c.t, st.tz))}, ${fmtRel(c.t)}. <a href="${esc(c.url)}" target="_blank" rel="noopener">Live camera</a></span>${many ? '<button type="button" data-cx="next" aria-label="Next camera">&rsaquo;</button>' : ''}</div></div>`;
      camSrc(c).then(u => { const im = box.querySelector('img'); if (im && u) im.src = u; });
      box.onclick = e => { const a = e.target.closest('[data-cx]'); if (!a) return; e.stopPropagation(); stop();
        if (a.dataset.cx === 'close') { st.sel = null; showCam(null); draw(); return; }
        const n = list[(k + (a.dataset.cx === 'next' ? 1 : list.length - 1)) % list.length]; st.sel = {cam: n}; showCam(n); draw(); };
      box.onpointerdown = e => e.stopPropagation();
    }
    function camStrip() {
      if (!CAMS.length) { $('camstrip').innerHTML = ''; return; }
      $('camstrip').innerHTML = `<h3 style="margin:6px 0 8px;font-size:18px">Travel cams</h3><div class="camrow">${CAMS.map((c, i) => `<button type="button" data-cam="${i}"><img alt="" data-ci="${i}"><span>${esc(c.name)}</span></button>`).join('')}</div>`;
      $('camstrip').querySelectorAll('img[data-ci]').forEach(im => camSrc(CAMS[+im.dataset.ci]).then(u => { if (u) im.src = u; }));
    }

    function setFrames(keep) {
      const cur = current(), n = cur.times.length;
      $('slider').max = Math.max(0, n - 1);
      if (!keep) {
        const lay = L();
        if (lay.kind === 'radar') st.i = n - 1;
        else { const now = Date.now() / 1000; let i = cur.times.findIndex(t => t >= now - 1800); st.i = lay.total ? Math.min(n - 1, Math.max(i, 0) + (n > 20 ? 8 : 4)) : Math.max(0, i); }
      }
      st.i = Math.max(0, Math.min(n - 1, st.i));
      $('slider').value = st.i;
      const lay = L(), multi = n > 1;
      $('play').disabled = !multi; $('next').disabled = !multi; $('slider').disabled = !multi; $("slider").parentNode.style.display = L().kind === "none" ? "none" : "";
      $('help').textContent = lay.help + (cur.m && !lay.model ? ' ' + cur.m.note : '');
      legend(); drawChips();
    }
    function stop() { if (st.playing) { clearTimeout(st.playing); st.playing = null; $('play').textContent = 'Play'; } }
    const calm = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
    function play() {
      stop(); if (current().times.length < 2) return;
      $('play').textContent = 'Pause';
      const tick = () => {
        if (!root.isConnected) { stop(); ro.disconnect(); return; }
        const n = current().times.length; st.i = (st.i + 1) % n; $('slider').value = st.i;
        draw().then(() => { if (st.playing) st.playing = setTimeout(tick, st.i === n - 1 ? 1600 : (L().kind === 'radar' ? 350 : 600)); });
      };
      st.playing = setTimeout(tick, 400);
    }
    const autoplay = () => { if ((L().kind === 'radar' || L().kind === 'future') && !calm()) { if (L().kind === 'radar') st.i = 0; play(); } };

    root.addEventListener('click', e => {
      const btn = e.target.closest('button'); if (!btn || !root.contains(btn)) return;
      if (btn.dataset.cam) { const c = CAMS[+btn.dataset.cam]; st.sel = {cam: c}; showCam(c); draw(); stage.scrollIntoView({block: 'nearest', behavior: 'smooth'}); return; }
      if (btn.dataset.l) { stop(); st.layer = btn.dataset.l; setFrames(false); draw(); autoplay(); }
      else if (btn.dataset.m) { stop(); const t = current().times[st.i]; st.model = btn.dataset.m; const ts = current().times; let j = ts.findIndex(x => x >= t); st.i = j < 0 ? ts.length - 1 : j; setFrames(true); draw(); }
      else if (btn.dataset.p) { const p = presets.find(x => x.name === btn.dataset.p); setPreset(p); drawChips(); draw(); }
      else if (btn.dataset.z) zoomAt(btn.dataset.z === '1' ? 0.6 : 1.6, canvas.clientWidth / 2, canvas.clientHeight / 2);
      else if (btn === $('next')) { stop(); st.i = (st.i + 1) % current().times.length; $('slider').value = st.i; draw(); }
      else if (btn === $('play')) {
        if (st.playing) return stop();
        if (calm()) { st.i = (st.i + 1) % current().times.length; $('slider').value = st.i; draw(); return; }
        play();
      }
    });
    $('slider').addEventListener('input', () => { stop(); st.i = +$('slider').value; draw(); });

    // Outcast: drag to pan, mouse wheel / trackpad / two-finger pinch to zoom around the pointer,
    // double-click or double-tap to zoom in; a single tap reads the value or opens a camera.
    // Zooming out stops when the lower 48 fills the view, and the middle of the view stays over it.
    const MINS = 0.25, EDGE = WIDE ? [50, 24, -125, -66.5] : null;
    const maxSpan = r => EDGE ? Math.max(EDGE[0] - EDGE[1], (EDGE[3] - EDGE[2]) * 0.8 * r.height / r.width) + 1 : 9;
    const keepIn = () => { if (!EDGE) return; const v = st.view; v.lat = Math.max(EDGE[1], Math.min(EDGE[0], v.lat)); v.lon = Math.max(EDGE[2], Math.min(EDGE[3], v.lon)); };
    let drag = null, redraw = 0;
    const pts = new Map();
    const later = () => { if (!redraw) redraw = requestAnimationFrame(() => { redraw = 0; draw(); }); };
    function zoomAt(k, cx, cy) { // k < 1 zooms in; (cx, cy) in CSS pixels on the canvas stays put
      const r = canvas.getBoundingClientRect(), b = bounds(r.width, r.height), v = st.view;
      const span = Math.max(MINS, Math.min(maxSpan(r), v.span * k)); k = span / v.span; if (k === 1) return;
      const lat = b.n - cy / r.height * (b.n - b.s), lon = b.w + cx / r.width * (b.e - b.w);
      v.lat = lat + (v.lat - lat) * k; v.lon = lon + (v.lon - lon) * k; v.span = span; keepIn();
      if (st.preset) { st.preset = null; drawChips(); }
      later();
    }
    canvas.addEventListener('wheel', e => {
      e.preventDefault();
      const r = canvas.getBoundingClientRect(), d = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      zoomAt(Math.exp(Math.max(-1, Math.min(1, d * (e.ctrlKey ? 0.01 : 0.0025)))), e.clientX - r.left, e.clientY - r.top);
    }, {passive: false});
    canvas.addEventListener('dblclick', e => { const r = canvas.getBoundingClientRect(); zoomAt(e.shiftKey ? 1.8 : 0.55, e.clientX - r.left, e.clientY - r.top); });
    let lastTap = 0;
    canvas.addEventListener('pointerdown', e => {
      pts.set(e.pointerId, {x: e.clientX, y: e.clientY}); canvas.setPointerCapture(e.pointerId);
      if (pts.size === 2) { const [a, c] = [...pts.values()]; drag = {pinch: Math.hypot(a.x - c.x, a.y - c.y), mx: (a.x + c.x) / 2, my: (a.y + c.y) / 2, moved: true}; return; }
      if (pts.size === 1) drag = {x: e.clientX, y: e.clientY, lat: st.view.lat, lon: st.view.lon, moved: false};
    });
    canvas.addEventListener('pointermove', e => {
      if (!pts.has(e.pointerId)) return; pts.set(e.pointerId, {x: e.clientX, y: e.clientY});
      if (!drag) return;
      const r = canvas.getBoundingClientRect();
      if (drag.pinch) {
        if (pts.size < 2) return;
        const [a, c] = [...pts.values()], dist = Math.hypot(a.x - c.x, a.y - c.y), mx = (a.x + c.x) / 2, my = (a.y + c.y) / 2;
        const b = bounds(r.width, r.height); // pan with the fingers' midpoint, then zoom around it
        st.view.lat += (my - drag.my) / r.height * (b.n - b.s); st.view.lon -= (mx - drag.mx) / r.width * (b.e - b.w);
        if (dist > 10 && drag.pinch > 10) zoomAt(drag.pinch / dist, mx - r.left, my - r.top);
        drag.pinch = dist; drag.mx = mx; drag.my = my; keepIn(); later(); return;
      }
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.abs(dx) + Math.abs(dy) > 6) drag.moved = true; if (!drag.moved) return;
      const b = bounds(r.width, r.height);
      st.view.lat = drag.lat + dy / r.height * (b.n - b.s); st.view.lon = drag.lon - dx / r.width * (b.e - b.w); keepIn();
      if (st.preset) { st.preset = null; drawChips(); }
      later();
    });
    const endPtr = e => {
      pts.delete(e.pointerId);
      const dd = drag;
      if (dd && dd.pinch) { if (pts.size === 0) drag = null; else { const [p] = [...pts.values()]; drag = {x: p.x, y: p.y, lat: st.view.lat, lon: st.view.lon, moved: true}; } return; }
      drag = null; if (!dd || e.type === 'pointercancel') return; if (dd.moved) { drawChips(); return; }
      const r = canvas.getBoundingClientRect(), b = bounds(r.width, r.height), x = e.clientX - r.left, y = e.clientY - r.top;
      if (e.pointerType === 'touch') { const now = Date.now(); if (now - lastTap < 300) { lastTap = 0; zoomAt(0.55, x, y); return; } lastTap = now; }
      const lat = b.n - y / r.height * (b.n - b.s), lon = b.w + x / r.width * (b.e - b.w);
      const hit = (st.camBoxes || []).slice().reverse().find(k => x >= k.x0 && x <= k.x1 && y >= k.y0 && y <= k.y1);
      const cam = hit ? hit.c : null;
      st.sel = cam ? {cam} : {lat, lon}; showCam(cam); draw(); if (cam) { const r = stage.getBoundingClientRect(); if (r.bottom > innerHeight - 90) stage.scrollIntoView({block: 'end', behavior: 'smooth'}); }
    };
    canvas.addEventListener('pointerup', endPtr);
    canvas.addEventListener('pointercancel', endPtr);
    const ro = new ResizeObserver(() => draw()); ro.observe(stage);

    loadTile(HOME).then(() => {
      IDX = HOME.idx;
      CAMS = (IDX.cams || []).filter(c => cfg.camTag && c.tag.includes(cfg.camTag));
      if (!IDX.radar && st.layer === 'radar') st.layer = 'temp';
      if (!IDX.models.find(m => m.key === st.model)) st.model = IDX.models[0]?.key;
      setFrames(false); draw(); if (!cfg.noStrip) camStrip(); autoplay();
      const g = new Date(IDX.generated * 1000).toLocaleString('en-US', {weekday: 'short', hour: 'numeric', minute: '2-digit', timeZone: st.tz});
      const link = cfg.radarLink || 'https://radar.weather.gov/';
      $('foot').innerHTML = `Maps updated ${esc(g)} ${esc(cfg.tzLabel || '')} time. Radar: NOAA MRMS. Models: NOAA NBM, HRRR and GFS, ECMWF, Canada GEM, via Open-Meteo. Map lines: Natural Earth. Zoom out for the lower 48 states. Detail is finest inside the Northwest and Colorado boxes. For radar right this minute, open the <a href="${esc(link)}" target="_blank" rel="noopener">Weather Service radar</a>.`;
    }).catch(e => { root.querySelector('.wxm').innerHTML = '<p class="help">The weather maps could not be loaded. Try again in a minute.</p>'; });
  }
  window.WXMap = {mount, reset() { for (const b of Object.keys(loadedAt)) { drop(b); delete loadedAt[b]; } }};
})();
