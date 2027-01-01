/* Melomundi: the atlas. Data: data/core.json (built by pipeline/export_app.py), data/sources.json on demand. */
{
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const store = { get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
                set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} } };

// ---------------------------------------------------------------- state
const LAYERS = [
  { k: "mus", label: "Musicians", c: "--born", mark: "multi", subs: [["born", "born", "--born"], ["died", "died", "--died"], ["lived", "lived", "--lived"], ["performed", "performed", "--performed"]] },
  { k: "genre", label: "Genre origins", c: "--genre", mark: "area" },
  { k: "conn", label: "Connections", c: "--neutral", mark: "line", subs: [["taught", "teachers", "--taught"], ["member_of", "members", "--member"], ["influenced", "influences", "--influenced"]] },
  { k: "org", label: "Schools, clubs, labels", c: "--org", mark: "ring" },
  { k: "event", label: "Landmark gigs", c: "--event", mark: "ring" },
  { k: "song", label: "Songs about places", c: "--song", mark: "ring" },
];
// the view saved on this device, laid over the defaults key by key: a view saved by an older version
// (missing layers or sub-layers) must not hide the map
const DEF = {
  on: { mus: true, genre: true, conn: true, org: false, event: false, song: false },
  sub: { born: true, died: false, lived: true, performed: false, taught: true, member_of: true, influenced: false },
  genre: null, y0: 1400, y1: 2030, undated: true,
};
const SAVED = (v => v && typeof v === "object" ? v : {})(store.get("mm.view", {}));
const S = { ...DEF, ...SAVED, on: { ...DEF.on, ...(SAVED.on || {}) }, sub: { ...DEF.sub, ...(SAVED.sub || {}) } };
if (!Number.isFinite(S.y1)) S.y1 = DEF.y1;
S.y0 = SAVED.from ?? (SAVED.y0 > 1400 ? SAVED.y0 : null);      // null: from the earliest date (known once the data is in)
let fromStart = !Number.isFinite(S.y0) || S.y0 > S.y1;
if (fromStart) { S.y0 = DEF.y0; if (S.y0 > S.y1) S.y1 = DEF.y1; }
S.dev = store.get("mm.dev", null);          // {email} when developer mode is on (logged in through Cloudflare Access)
S.edits = store.get("mm.edits", []);
S.saved = store.get("mm.saved", []);        // edits written to GitHub but not yet in a build of the map
const saveView = () => store.set("mm.view", { on: S.on, sub: S.sub, genre: S.genre, from: S.y0 > DEF.y0 ? S.y0 : null, y1: S.y1, undated: S.undated });

// ---------------------------------------------------------------- data
const D = {};
async function getJSON(url, onBytes) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  if (!onBytes || !r.body) return r.json();
  const reader = r.body.getReader(); const parts = []; let n = 0;
  const total = +r.headers.get("content-length") || 0;
  for (;;) { const { done, value } = await reader.read(); if (done) break; parts.push(value); n += value.length; onBytes(n, total); }
  const all = new Uint8Array(n); let o = 0; for (const p of parts) { all.set(p, o); o += p.length; }
  return JSON.parse(new TextDecoder().decode(all));
}
function index(core) {
  D.built = core.built;
  D.P = new Map(core.places.map(([id, name, prec, lat, lon]) => [id, { id, name, prec, lat, lon }]));
  D.A = new Map(core.artists.map(([id, kind, name, genres, img]) => [id, { id, kind, name, genres, img }]));
  D.G = new Map(core.genres.map(([id, name, region, origin]) => [id, { id, name, region, origin, n: 0 }]));
  D.O = new Map(core.orgs.map(([id, type, name]) => [id, { id, type, name }]));
  D.W = new Map(core.works.map(([id, title, credits]) => [id, { id, title, credits }]));
  D.F = core.facts.map(([id, k, sid, role, pid, edtf, lo, hi, disputed]) => ({ id, k, sid, role, pid, edtf, lo, hi, disputed }));
  D.C = core.conns.map(([id, type, from, to, edtf, lo, hi]) => ({ id, type, from, to, edtf, lo, hi }));
  D.AF = core.affs.map(([id, role, aid, oid, edtf, lo, hi]) => ({ id, role, aid, oid, edtf, lo, hi }));
  D.E = core.events.map(([id, kind, title, pid, edtf, lo, hi, landmark, performers]) => ({ id, kind, title, pid, edtf, lo, hi, landmark, performers }));
  D.bySubj = new Map();
  for (const f of D.F) (D.bySubj.get(f.sid) || D.bySubj.set(f.sid, []).get(f.sid)).push(f);
  for (const a of D.A.values()) for (const g of a.genres) if (D.G.has(g)) D.G.get(g).n++;
  D.loc = new Map();                    // where an artist is drawn for connections: birthplace, else any place
  for (const [sid, fs] of D.bySubj) {
    const b = fs.find(f => f.role === "born" && f.pid) || fs.find(f => f.role === "formed" && f.pid) || fs.find(f => f.pid);
    if (b) D.loc.set(sid, b.pid);
  }
  D.names = [];
  for (const a of D.A.values()) D.names.push([a.name, "artist", a.id]);
  for (const g of D.G.values()) D.names.push([g.name, "genre", g.id]);
  for (const o of D.O.values()) D.names.push([o.name, "org", o.id]);
  for (const p of D.P.values()) D.names.push([p.name, "place", p.id]);
  for (const n of D.names) n.push(fold(n[0]));
}
const fold = s => String(s).normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
const nameOf = id => (D.A.get(id) || D.O.get(id) || D.G.get(id) || D.P.get(id) || {}).name || (D.W.get(id) || {}).title || id;

// ---------------------------------------------------------------- filters
const inTime = (lo, hi) => (lo == null && hi == null) ? S.undated : (hi ?? lo) >= S.y0 && (lo ?? hi) <= S.y1;
// The time slider runs from the century of the earliest date in the data to DEF.y1. Nearly everything is recent,
// so the track is stretched: 60% of it is 1800 to now, 25% is 1400 to 1800, and the rest is what came before.
const TRACK = 1000, bends = () => [[0, DEF.y0], ...[[.15, 1400], [.4, 1800]].filter(b => b[1] > DEF.y0), [1, DEF.y1]];
function along(x, from, to) {
  const b = bends(); let i = 1; while (i < b.length - 1 && x > b[i][from]) i++;
  const [p, q] = [b[i - 1], b[i]]; return p[to] + (x - p[from]) / (q[from] - p[from]) * (q[to] - p[to]);
}
const yearAt = v => { const y = along(v / TRACK, 0, 1); return y < 1400 ? Math.max(DEF.y0, Math.round(y / 10) * 10) : Math.round(y); };
const spotOf = y => Math.round(along(Math.min(DEF.y1, Math.max(DEF.y0, y)), 1, 0) * TRACK);
const era = y => y < 0 ? `${-y} BC` : `${y}`;
function firstYear() {                       // after the data is in: where the slider starts
  let min = 1400;
  for (const xs of [D.F, D.C, D.AF, D.E]) for (const x of xs) { const y = x.lo ?? x.hi; if (y != null && y < min) min = y; }
  DEF.y0 = Math.floor(min / 100) * 100;
  if (fromStart || S.y0 < DEF.y0) S.y0 = DEF.y0;
  showYears();
}
function showYears() { $("#y0").value = spotOf(S.y0); $("#y1").value = spotOf(S.y1); $("#yrs").textContent = `${era(S.y0)} – ${era(S.y1)}`; }
const inGenre = id => !S.genre || (D.A.get(id)?.genres || []).includes(S.genre);
const ROLE_COLOR = { born: "--born", died: "--died", lived: "--lived", performed: "--performed", formed: "--born", based: "--lived",
                     originated: "--genre", about: "--song", origin: "--lived", active: "--lived", dissolved: "--died",
                     studied: "--studied", recorded: "--made", composed: "--made" };
const EVENT_ROLES = ["born", "died", "lived", "performed"];      // a dot takes the first of these switched on that happened there
const CONN = { taught: ["teacher of", "student of", "--taught"], member_of: ["member of", "has member", "--member"],
               influenced: ["influenced", "influenced by", "--influenced"],
               collaborated: ["collaborated with", "collaborated with", "--played"], played_with: ["played with", "played with", "--played"],
               performed_work: ["performed works by", "works performed by", "--works"],
               arranged_work: ["arranged works by", "works arranged by", "--works"],
               text_setting: ["set texts by", "texts set by", "--works"] };
const connVar = type => CONN[type]?.[2] || "--other";

function pointFC(groups) {   // groups: Map pid -> [items]
  const feats = [];
  for (const [pid, items] of groups) {
    const p = D.P.get(pid); if (!p) continue;
    feats.push({ type: "Feature", geometry: { type: "Point", coordinates: [p.lon, p.lat] }, properties: { pid, n: items.length, name: p.name } });
  }
  return { type: "FeatureCollection", features: feats };
}
const push = (m, k, v) => (m.get(k) || m.set(k, []).get(k)).push(v);
const KM = { site: 2, neighbourhood: 4, locality: 18, region: 250, country: 600, unknown: 30 };

function layerData() {
  const mus = new Map(), org = new Map(), song = new Map(), gen = [], ev = new Map();
  for (const f of D.F) {
    if (!f.pid || !inTime(f.lo, f.hi)) continue;
    if (f.k === "a" && S.sub[f.role] && inGenre(f.sid)) push(mus, f.pid, f);
    else if (f.k === "o" && (f.role === "formed" || f.role === "based")) push(org, f.pid, f);
    else if (f.k === "w" && f.role === "about" && (!S.genre || D.W.get(f.sid)?.credits.some(([a]) => inGenre(a)))) push(song, f.pid, f);
    else if (f.k === "g" && (!S.genre || f.sid === S.genre)) gen.push(f);
  }
  for (const e of D.E) if (e.landmark && inTime(e.lo, e.hi) && (!S.genre || e.performers.some(inGenre))) push(ev, e.pid, e);
  // one area for each place, however many genres began there; genreMarks() names or counts them
  const gens = new Map(); for (const f of gen) if (D.P.has(f.pid)) push(gens, f.pid, f);
  for (const fs of gens.values()) fs.sort(oldest);
  const genre = pointFC(gens);
  for (const { properties: p } of genre.features) Object.assign(p, { km: KM[D.P.get(p.pid).prec] || 30, ...genreProps([p.pid], gens.get(p.pid)) });
  const lines = [], ends = new Map(), seen = new Set();
  for (const c of D.C) {
    if (!S.sub[c.type] || !inTime(c.lo, c.hi) || !(inGenre(c.from) || inGenre(c.to))) continue;
    const a = D.P.get(D.loc.get(c.from)), b = D.P.get(D.loc.get(c.to));
    // every musician in a shown connection gets a dot, also when both are in one place (no arc)
    for (const [x, p] of [[c.from, a], [c.to, b]]) if (p && !seen.has(x)) { seen.add(x); push(ends, p.id, x); }
    if (!a || !b || a === b) continue;
    lines.push({ type: "Feature", geometry: { type: "LineString", coordinates: arc(a, b) }, properties: { cid: c.id, type: c.type } });
  }
  const musFC = pointFC(mus);
  for (const f of musFC.features) {
    const n = {}; for (const x of mus.get(f.properties.pid)) n[x.role] = (n[x.role] || 0) + 1;
    const roles = EVENT_ROLES.filter(r => n[r]);
    f.properties.role = roles[0]; f.properties.what = roles.map(r => `${n[r]} ${r}`).join(", ");
  }
  const connpt = pointFC(ends);
  for (const f of connpt.features) { const xs = ends.get(f.properties.pid);
    f.properties.aid = xs.length === 1 ? xs[0] : ""; f.properties.who = xs.slice(0, 3).map(nameOf).join(", ") + (xs.length > 3 ? ` +${xs.length - 3}` : ""); }
  return { mus: musFC, org: pointFC(org), song: pointFC(song), event: pointFC(ev), genre, conn: { type: "FeatureCollection", features: lines },
           connpt, groups: { mus, org, song, event: ev, genre: gens } };
}
const oldest = (a, b) => (a.lo ?? a.hi ?? 9999) - (b.lo ?? b.hi ?? 9999) || nameOf(a.sid).localeCompare(nameOf(b.sid));
// what a click on these places' genres opens: the genre, the place, or the group of places
function genreProps(pids, fs) {
  const gids = [...new Set(fs.map(f => f.sid))], one = gids.length === 1;
  return { t: one ? "genre" : pids.length === 1 ? "place" : "near", id: one ? gids[0] : pids.join(","), n: gids.length,
    tip: one ? `${esc(nameOf(gids[0]))} <span class="dim">originated in ${esc(pids.map(nameOf).join(", "))}</span>`
      : `${esc(pids.slice(0, 3).map(nameOf).join(", "))}${pids.length > 3 ? ` +${pids.length - 3}` : ""} <span class="dim">· ${gids.length} genres</span>` };
}
// ---- the genres' names on the map. Places that would touch on the screen share one point. Close in, a point has its
// genres' names, the oldest first, as far as there is room for them; a point without room, or seen from afar, has their number.
const NAMES_FROM = 4;                          // the globe's size (see globeSize) from which several names are listed
const globeSize = () => map.getZoom() - Math.log2(Math.cos(map.getCenter().lat * Math.PI / 180));   // the zoom that gives this globe at the equator
const sizeStep = () => Math.floor(globeSize() * 2) / 2;
let markStep = null;
function genreMarks() {
  markStep = sizeStep();
  const rad = Math.PI / 180, R = 512 * 2 ** markStep / (2 * Math.PI), lists = markStep >= NAMES_FROM, singles = markStep >= 2;
  const gap = lists ? 14 : singles ? 26 : 36, groups = [];
  const apart = (a, b) => { let d = Math.abs(a.lon - b.lon); if (d > 180) d = 360 - d;
    return [R * d * rad * Math.cos((a.lat + b.lat) / 2 * rad), R * (a.lat - b.lat) * rad]; };
  const places = [...current.groups.genre].map(([pid, fs]) => ({ p: D.P.get(pid), pid, fs })).sort((a, b) => b.fs.length - a.fs.length || (a.pid < b.pid ? -1 : 1));
  for (const x of places) {
    const g = groups.find(g => Math.hypot(...apart(g.p, x.p)) < gap);
    if (g) { g.pids.push(x.pid); g.fs.push(...x.fs); } else groups.push({ p: x.p, pids: [x.pid], fs: [...x.fs] });
  }
  for (const g of groups) { g.fs.sort(oldest); g.names = [...new Set(g.fs.map(f => f.sid))].map(nameOf); g.box = g.names.length > 1 ? 13 : 7; }
  groups.sort((a, b) => b.names.length - a.names.length);
  // boxes are [left, top, right, bottom] from the group's own point; taken: every point, then every list placed so far
  const taken = groups.map(g => ({ p: g.p, g, b: [-g.box, -g.box, g.box, g.box] }));
  const free = (g, b) => taken.every(t => { if (t.g === g) return true;
    let dx = t.p.lon - g.p.lon; if (dx > 180) dx -= 360; if (dx < -180) dx += 360;
    dx *= R * rad * Math.cos((t.p.lat + g.p.lat) / 2 * rad); const dy = (g.p.lat - t.p.lat) * R * rad;
    return dx + t.b[0] > b[2] || dx + t.b[2] < b[0] || dy + t.b[1] > b[3] || dy + t.b[3] < b[1]; });
  const short = n => n.length > 28 ? n.slice(0, 27).trimEnd() + "…" : n;
  const features = groups.map(g => {
    const n = g.names.length, props = { ...genreProps(g.pids, g.fs), show: n > 1 ? "count" : "dot", names: "", more: "", at: "top" };
    for (const k of n === 1 ? (singles ? [1] : []) : lists ? (n <= 5 ? [n, 2] : [4, 2]) : []) {
      if (k > n || props.names) continue;
      const names = g.names.slice(0, k).map(short), more = n > k ? `+${n - k} more` : "";
      const w = Math.max(...[...names, more].map(x => x.length)) * 6.9 + 4, h = (k + (more ? 1 : 0)) * 15.6 + 2, o = 9;
      for (const [at, b] of [["top", [-w / 2, o, w / 2, o + h]], ["bottom", [-w / 2, -o - h, w / 2, -o]], ["left", [o, -h / 2, o + w, h / 2]], ["right", [-o - w, -h / 2, -o, h / 2]]])
        if (free(g, b)) { Object.assign(props, { show: "list", at, names: names.join("\n") + (more ? "\n" : ""), more }); taken.push({ p: g.p, g, b }); break; }
    }
    return { type: "Feature", geometry: { type: "Point", coordinates: [g.p.lon, g.p.lat] }, properties: props };
  });
  return { type: "FeatureCollection", features };
}
function arc(a, b, n = 40) {        // great circle, longitudes kept continuous
  const r = Math.PI / 180, [la1, lo1, la2, lo2] = [a.lat * r, a.lon * r, b.lat * r, b.lon * r];
  const d = 2 * Math.asin(Math.sqrt(Math.sin((la2 - la1) / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin((lo2 - lo1) / 2) ** 2));
  if (d < 1e-6) return [[a.lon, a.lat], [b.lon, b.lat]];
  const pts = []; let prev = null;
  for (let i = 0; i <= n; i++) {
    const t = i / n, A = Math.sin((1 - t) * d) / Math.sin(d), B = Math.sin(t * d) / Math.sin(d);
    const x = A * Math.cos(la1) * Math.cos(lo1) + B * Math.cos(la2) * Math.cos(lo2);
    const y = A * Math.cos(la1) * Math.sin(lo1) + B * Math.cos(la2) * Math.sin(lo2);
    const z = A * Math.sin(la1) + B * Math.sin(la2);
    let lon = Math.atan2(y, x) / r; const lat = Math.atan2(z, Math.sqrt(x * x + y * y)) / r;
    if (prev != null) while (lon - prev > 180) lon -= 360; while (prev != null && prev - lon > 180) lon += 360;
    pts.push([lon, lat]); prev = lon;
  }
  return pts;
}

// ---------------------------------------------------------------- map
maplibregl.setWorkerUrl("vendor/maplibre-gl-csp-worker.js");
const map = new maplibregl.Map({
  container: "map", style: "https://tiles.openfreemap.org/styles/liberty",
  center: [-30, 12], zoom: 1.6, attributionControl: { compact: true }, maxPitch: 70,
});
map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "bottom-right");
let mapLoaded = false;                          // "load" fires once; isStyleLoaded() can be false again later
map.once("load", () => { mapLoaded = true; });
let current = null;
const radiusByZoom = (base) => ["interpolate", ["linear"], ["zoom"], 1, ["+", base, ["*", 1.6, ["sqrt", ["get", "n"]]]], 8, ["+", base * 2, ["*", 2.6, ["sqrt", ["get", "n"]]]]];
function addLayers() {
  map.setProjection({ type: "globe" });
  map.setSky({ "sky-color": "#0a1630", "horizon-color": "#203a6b", "fog-color": "#0b1222", "atmosphere-blend": ["interpolate", ["linear"], ["zoom"], 0, 1, 6, 0] });
  const d = current = layerData();
  for (const k of ["genre", "conn", "connpt", "org", "song", "event", "mus"]) map.addSource(k, { type: "geojson", data: d[k] });
  map.addSource("genremark", { type: "geojson", data: genreMarks() });
  map.on("move", () => { if (sizeStep() !== markStep) map.getSource("genremark").setData(genreMarks()); });
  map.addSource("hl", { type: "geojson", data: empty() });
  map.addSource("hlpath", { type: "geojson", data: empty() });
  map.addSource("hlconn", { type: "geojson", data: empty() });
  const connColor = ["match", ["get", "type"], ...Object.keys(CONN).flatMap(t => [t, css(connVar(t))]), css("--other")];
  const m = 78271.517;     // metres per pixel at zoom 0 (512-px tiles), at the equator
  map.addLayer({ id: "genre-area", type: "circle", source: "genre", paint: {
    "circle-color": css("--genre"), "circle-opacity": ["interpolate", ["linear"], ["zoom"], 2, .14, 6, .05],
    "circle-stroke-color": css("--genre"), "circle-stroke-opacity": ["interpolate", ["linear"], ["zoom"], 2, .55, 6, .25],
    "circle-stroke-width": ["interpolate", ["linear"], ["zoom"], 5, ["case", [">", ["get", "km"], 100], 1, 0], 7, 1],
    "circle-radius": ["interpolate", ["exponential", 2], ["zoom"], 0, ["/", ["*", ["get", "km"], 1000], m], 22, ["/", ["*", ["get", "km"], 1000 * 4194304], m]],
    "circle-pitch-alignment": "map" } });
  map.addLayer({ id: "genre-dot", type: "circle", source: "genremark", filter: ["!=", ["get", "show"], "count"], paint: {
    "circle-color": css("--genre"), "circle-opacity": .55, "circle-radius": 6, "circle-stroke-color": css("--genre-deep"), "circle-stroke-width": 1.5 } });
  map.addLayer({ id: "conn", type: "line", source: "conn", layout: { "line-cap": "round" }, paint: {
    "line-color": connColor,
    "line-width": ["interpolate", ["linear"], ["zoom"], 1, 1.1, 8, 2.4], "line-opacity": .7 } });
  const circle = (id, src, color, base) => map.addLayer({ id, type: "circle", source: src, paint: {
    "circle-color": color, "circle-radius": radiusByZoom(base), "circle-opacity": .82,
    "circle-stroke-color": "#070a12", "circle-stroke-width": .8, "circle-blur": .15 } });
  // organisations, gigs and songs are rings, so that they never pass for a musician's dot
  const ring = (id, color) => {
    map.addLayer({ id: id + "-edge", type: "circle", source: id, paint: { "circle-radius": radiusByZoom(2.5), "circle-opacity": 0,
      "circle-stroke-color": "#070a12", "circle-stroke-width": 4.4, "circle-stroke-opacity": .85 } });
    map.addLayer({ id, type: "circle", source: id, paint: { "circle-color": "#070a12", "circle-opacity": .35, "circle-radius": radiusByZoom(2.5),
      "circle-stroke-color": color, "circle-stroke-width": 3 } });
  };
  // a musician in a connection: a small white dot, under the coloured dots, which say more
  map.addLayer({ id: "connpt", type: "circle", source: "connpt", paint: { "circle-color": css("--neutral"),
    "circle-radius": ["interpolate", ["linear"], ["zoom"], 1, 2.4, 8, 5], "circle-stroke-color": "#070a12", "circle-stroke-width": 1.2 } });
  ring("org", css("--org")); ring("song", css("--song")); ring("event", css("--event"));
  circle("mus", "mus", ["match", ["get", "role"], ...EVENT_ROLES.flatMap(r => [r, css(ROLE_COLOR[r])]), css("--other")], 2.2);
  map.addLayer({ id: "genre-count", type: "circle", source: "genremark", filter: ["==", ["get", "show"], "count"], paint: {
    "circle-color": css("--genre-deep"), "circle-radius": ["step", ["get", "n"], 11, 10, 13, 100, 16], "circle-stroke-color": "#ffffff", "circle-stroke-width": 1.5 } });
  // genreMarks() has made room for the names; one only gives way to the names of a selection
  map.addLayer({ id: "genre-number", type: "symbol", source: "genremark", filter: ["==", ["get", "show"], "count"], layout: {
    "text-field": ["to-string", ["get", "n"]], "text-font": ["Noto Sans Bold"], "text-size": 12.5, "text-allow-overlap": true }, paint: { "text-color": "#ffffff" } });
  map.addLayer({ id: "genre-label", type: "symbol", source: "genremark", filter: ["==", ["get", "show"], "list"], layout: {
    "text-field": ["format", ["get", "names"], {}, ["get", "more"], { "text-font": ["literal", ["Noto Sans Bold"]], "text-color": "#ffffff" }],
    "text-font": ["Noto Sans Italic"], "text-size": 13, "text-max-width": 60, "text-anchor": ["get", "at"], "text-justify": "auto",
    "text-offset": ["match", ["get", "at"], "top", ["literal", [0, .7]], "bottom", ["literal", [0, -.7]], "left", ["literal", [.7, 0]], ["literal", [-.7, 0]]], "text-padding": 0 },
    paint: { "text-color": "#ffd0e4", "text-halo-color": "#070a12", "text-halo-width": 1.4 } });
  // the selection: thin lines to people in the connection's colour, a solid white line from place to place;
  // dark edges keep both readable on the light base map
  const line = (id, source, color, width, opacity = 1) => map.addLayer({ id, type: "line", source, layout: { "line-cap": "round" },
    paint: { "line-color": color, "line-width": width, "line-opacity": opacity } });
  map.addSource("flight", { type: "geojson", data: empty() });
  line("flight-edge", "flight", "#070a12", 5.5, .7);
  line("flight", "flight", "#ffffff", 2.6);
  map.setPaintProperty("flight", "line-dasharray", [1.4, 1.6]);
  line("hlconn-edge", "hlconn", "#070a12", 2.8, .45);
  line("hlconn", "hlconn", connColor, 1.5);
  line("hlpath-edge", "hlpath", "#070a12", 5, .8);
  line("hlpath", "hlpath", "#ffffff", 2.6);
  map.addLayer({ id: "hl-edge", type: "circle", source: "hl", paint: { "circle-color": "#070a12", "circle-radius": 11.5 } });
  map.addLayer({ id: "hl", type: "circle", source: "hl", paint: {
    "circle-color": ["get", "color"], "circle-radius": 8, "circle-stroke-color": "#ffffff", "circle-stroke-width": 2 } });
  map.addLayer({ id: "hl-label", type: "symbol", source: "hl", layout: {
    "text-field": ["get", "label"], "text-font": ["Noto Sans Regular"], "text-size": 12, "text-offset": [0, 1.4], "text-allow-overlap": false },
    paint: { "text-color": "#ffffff", "text-halo-color": "#070a12", "text-halo-width": 1.5 } });
  applyVisibility();
  for (const id of ["mus", "connpt", "org", "song", "event", "genre-area", ...MARKS, "conn"]) {
    map.on("mouseenter", id, () => map.getCanvas().style.cursor = "pointer");
    map.on("mouseleave", id, () => map.getCanvas().style.cursor = "");
  }
  const tip = new maplibregl.Popup({ closeButton: false, closeOnClick: false, offset: 10 });
  map.on("mousemove", e => {
    const f = map.queryRenderedFeatures(e.point, { layers: MARKS })[0] ||
      pickArea(map.queryRenderedFeatures(e.point, { layers: ["hl", "mus", "connpt", "org", "song", "event", "genre-area"].filter(l => map.getLayer(l)) }));
    if (!f) return tip.remove();
    const p = f.properties, L = f.layer.id;
    const t = L === "genre-area" || MARKS.includes(L) ? p.tip
      : L === "hl" ? esc(p.label) : L === "connpt" ? `${esc(p.who)} <span class="dim">· ${esc(p.name)}</span>` : `${esc(p.name)} <span class="dim">· ${L === "mus" ? esc(p.what) : p.n + " " + ({ org: "organisations", song: "songs", event: "gigs" })[L]}</span>`;
    tip.setLngLat(e.lngLat).setHTML(t).addTo(map);
  });
  map.on("click", e => {
    // a genre's name, or the number of genres, always opens them, whatever lies under it
    const lab = map.queryRenderedFeatures([[e.point.x - 2, e.point.y - 2], [e.point.x + 2, e.point.y + 2]], { layers: ["genre-label", "genre-number", "genre-count"] })[0];
    if (lab) return open({ t: lab.properties.t, id: lab.properties.id });
    const fs = map.queryRenderedFeatures([[e.point.x - 4, e.point.y - 4], [e.point.x + 4, e.point.y + 4]],
      { layers: ["mus", "connpt", "org", "song", "event", "genre-dot", "genre-area", "conn"] });
    if (!fs.length) return;
    const f = fs.find(f => f.layer.id !== "conn" && f.layer.id !== "genre-area") || pickArea(fs);
    if (f.layer.id === "conn") return open({ t: "conn", id: f.properties.cid });
    if (f.layer.id === "genre-dot" || f.layer.id === "genre-area") return open({ t: f.properties.t, id: f.properties.id });
    if (f.layer.id === "connpt" && f.properties.aid) return open({ t: "artist", id: f.properties.aid });
    open({ t: "place", id: f.properties.pid });
  });
}
const MARKS = ["genre-label", "genre-number", "genre-count", "genre-dot"];
const empty = () => ({ type: "FeatureCollection", features: [] });
// of overlapping genre areas, the smallest: a city's genre inside a country's is otherwise unreachable
function pickArea(fs) {
  const areas = fs.filter(f => f.layer.id === "genre-area");
  if (!areas.length || fs[0].layer.id !== "genre-area") return fs[0];
  return areas.reduce((a, b) => (+b.properties.km < +a.properties.km ? b : a));
}
function refresh() {
  if (!current || !map.getSource("mus")) return;     // before the map's layers exist: they start from S
  current = layerData();
  for (const k of ["genre", "conn", "connpt", "org", "song", "event", "mus"]) map.getSource(k).setData(current[k]);
  map.getSource("genremark").setData(genreMarks());
  applyVisibility(); stats(); saveView();
}
function applyVisibility() {
  const vis = { mus: ["mus"], genre: ["genre-area", ...MARKS], conn: ["conn", "connpt"], org: ["org", "org-edge"], event: ["event", "event-edge"], song: ["song", "song-edge"] };
  for (const [k, ids] of Object.entries(vis)) for (const id of ids) if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", S.on[k] && !(FL.on && (k === "conn" || k === "genre")) ? "visible" : "none");      // in flight: a quiet globe
  drawKey();
}
// ---------------------------------------------------------------- key: only what is showing
const CONN_KEY = { taught: "teacher and student", member_of: "member of a group", influenced: "influence",
  played_with: "played together", collaborated: "collaborated", performed_work: "performed their works", arranged_work: "arranged their works", text_setting: "set their texts" };
let sel = { roles: [], path: false, conns: [], people: false };      // what the selection has drawn
function drawKey() {
  if (!current) return;
  const row = (mark, c, label) => `<li><span class="dot ${mark}" style="--c:var(${c})"></span><span>${esc(label)}</span></li>`;
  const byColour = (keys, colour, label) => { const m = new Map(); for (const k of keys) push(m, colour(k), label(k)); return [...m]; };
  const has = fc => fc.features.length > 0, all = [], one = [];
  if (S.on.mus) for (const r of EVENT_ROLES) if (current.mus.features.some(f => f.properties.role === r)) all.push(row("", ROLE_COLOR[r], r));
  if (S.on.genre && has(current.genre)) {
    all.push(row("area", "--genre", "genre origin"));
    all.push(`<li><span class="dot count">2</span><span>number of genres</span></li>`);
  }
  if (S.on.conn) {
    for (const t of ["taught", "member_of", "influenced"]) if (current.conn.features.some(f => f.properties.type === t)) all.push(row("line", connVar(t), CONN_KEY[t]));
    if (has(current.connpt)) all.push(row("", "--neutral", "musician in a connection"));
  }
  if (S.on.org && has(current.org)) all.push(row("ring", "--org", "school, club or label"));
  if (S.on.event && has(current.event)) all.push(row("ring", "--event", "landmark gig"));
  if (S.on.song && has(current.song)) all.push(row("ring", "--song", "song about a place"));
  for (const [c, ls] of byColour(sel.roles, r => ROLE_COLOR[r] || "--other", r => r)) one.push(row("", c, ls.join(", ")));
  if (sel.people) one.push(row("", "--neutral", "the two musicians"));
  if (sel.path) one.push(row("line", "--neutral", "from place to place"));
  for (const [c, ls] of byColour(sel.conns, connVar, t => CONN_KEY[t] || "other link")) one.push(row("line", c, ls.join(", ")));
  $("#keylist").innerHTML = all.join("") + (one.length ? (all.length ? `<li class="head">Selected</li>` : "") + one.join("") : "");
  $("#key").hidden = !all.length && !one.length;
}
function selected(o = {}) { sel = { roles: [], path: false, conns: [], people: false, ...o }; drawKey(); }
function stats() {
  if (!current) return;
  const n = [...current.groups.mus.values()].reduce((s, a) => s + a.length, 0);
  $("#stats").textContent = `${D.A.size.toLocaleString()} artists · ${n.toLocaleString()} on the map` + (D.built ? ` · ${D.built}` : "");
}

// ---------------------------------------------------------------- side panel
function renderLayers() {
  $("#layers").innerHTML = LAYERS.map(L => `
    <label class="layer ${S.on[L.k] ? "" : "off"}" style="--c:var(${L.c})">
      <input type="checkbox" data-layer="${L.k}" ${S.on[L.k] ? "checked" : ""}><span class="dot ${L.mark}"></span><span>${L.label}</span>
    </label>
    ${L.subs && S.on[L.k] ? `<div class="subs">${L.subs.map(([k, lab, c]) =>
      `<button class="chip ${S.sub[k] ? "on" : "off"}" style="--c:var(${c})" data-sub="${k}">${lab}</button>`).join("")}</div>` : ""}`).join("");
}
$("#layers").addEventListener("change", e => { const k = e.target.dataset.layer; if (k) { S.on[k] = e.target.checked; renderLayers(); refresh(); } });
$("#layers").addEventListener("click", e => { const k = e.target.dataset.sub; if (k) { S.sub[k] = !S.sub[k]; renderLayers(); refresh(); } });

function years() {
  let a = yearAt(+$("#y0").value), b = yearAt(+$("#y1").value); if (a > b) [a, b] = [b, a];
  S.y0 = a; S.y1 = b; $("#yrs").textContent = `${era(a)} – ${era(b)}`;
}
for (const id of ["#y0", "#y1"]) $(id).addEventListener("input", () => { years(); refreshSoon(); });
let rt = null; const refreshSoon = () => { clearTimeout(rt); rt = setTimeout(refresh, 60); };
$("#undated").addEventListener("change", e => { S.undated = e.target.checked; refresh(); });
let playing = null;
$("#play").addEventListener("click", () => {
  if (playing) { clearInterval(playing); playing = null; $("#play").textContent = "▶ Play"; return; }
  const span = Math.max(10, Math.min(40, S.y1 - S.y0)); let y = S.y0;
  $("#undated").checked = S.undated = false; $("#play").textContent = "❚❚ Pause";
  playing = setInterval(() => {
    if (y + span > DEF.y1) { clearInterval(playing); playing = null; $("#play").textContent = "▶ Play"; return; }
    S.y0 = y; S.y1 = y + span; showYears(); refresh(); y += y < 1400 ? 20 : y < 1700 ? 5 : 2;
  }, 120);
});

function hitsFor(q, types, n = 12) {
  q = fold(q.trim()); if (q.length < 2) return [];
  const starts = [], inside = [];
  for (const x of D.names) { if (types && !types.includes(x[1])) continue;
    const i = x[3].indexOf(q); if (i === 0) starts.push(x); else if (i > 0) inside.push(x);
    if (starts.length > 200) break; }
  return [...starts.sort((a, b) => a[0].length - b[0].length), ...inside].slice(0, n);
}
const TYPE = { artist: "musician", genre: "genre", org: "organisation", place: "place", near: "places" };
$("#q").addEventListener("input", e => {
  $("#hits").innerHTML = hitsFor(e.target.value).map(([n, t, id]) => `<li data-t="${t}" data-id="${esc(id)}">${esc(n)} <small>${TYPE[t]}</small></li>`).join("");
});
$("#hits").addEventListener("click", e => { const li = e.target.closest("li"); if (!li) return;
  $("#hits").innerHTML = ""; $("#q").value = ""; open({ t: li.dataset.t, id: li.dataset.id }); });
$("#q").addEventListener("keydown", e => { if (e.key === "Enter") $("#hits li")?.click(); if (e.key === "Escape") $("#hits").innerHTML = ""; });

$("#genreq").addEventListener("input", e => {
  const q = fold(e.target.value);
  const list = [...D.G.values()].filter(g => !q || fold(g.name).includes(q) || fold(g.region || "").includes(q)).sort((a, b) => b.n - a.n).slice(0, 40);
  $("#genrehits").innerHTML = list.map(g => `<li data-id="${esc(g.id)}">${esc(g.name)} <small>${g.n}</small></li>`).join("");
});
$("#genreq").addEventListener("focus", e => e.target.dispatchEvent(new Event("input")));
$("#genrehits").addEventListener("click", e => { const li = e.target.closest("li"); if (li) setGenre(li.dataset.id); });
document.addEventListener("click", e => { if (!e.target.closest(".genre-pick")) $("#genrehits").innerHTML = ""; if (!e.target.closest(".search")) $("#hits").innerHTML = ""; });
$("#genreclear").addEventListener("click", () => setGenre(null));
function setGenre(id, toggle = false) {
  if (toggle && S.genre === id) id = null;            // the card's button turns the filter off again
  S.genre = id; $("#genreq").value = id ? nameOf(id) : ""; $("#genreclear").hidden = !id; $("#genrehits").innerHTML = ""; refresh();
  redraw();                                           // the open card's button shows the new state
  if (id) {                                           // and the map goes to where the genre's musicians are
    if (!S.on.mus) { S.on.mus = true; renderLayers(); applyVisibility(); }
    if (current) fitGenre();                          // (at start-up the layers come later: start() fits)
  }
}
function fitGenre() {
  fit([...current.groups.mus.keys()].map(pid => D.P.get(pid)).filter(Boolean).map(p => [p.lon, p.lat]));
}
$("#collapse").addEventListener("click", () => { $("#side").hidden = true; $("#expand").hidden = false; });
$("#expand").addEventListener("click", () => { $("#side").hidden = false; $("#expand").hidden = true; });

// ---------------------------------------------------------------- details
const hist = [];
let bodyY = 0;                                        // where the card was scrolled to when it was minimised
const minimised = () => $("#info").classList.contains("min");
// minimised: only a bar with the name is left, and the selection stays on the globe
function minimise(on) {
  if (on === minimised()) return;
  if (on) bodyY = $("#body").scrollTop;
  $("#info").classList.toggle("min", on);
  if (!on) $("#body").scrollTop = bodyY;
  const b = $("#min"); b.textContent = on ? "+" : "–"; b.title = on ? "Show details" : "Minimise";
  b.setAttribute("aria-label", b.title); b.setAttribute("aria-expanded", String(!on));
  crumb();
}
function crumb() {
  const v = hist[hist.length - 1]; if (!v) return;
  $("#crumb").textContent = minimised() ? [...$("#body").querySelectorAll(".title")].map(t => t.textContent.trim()).join(" – ") || TYPE[v.t] || v.t : TYPE[v.t] || v.t;
}
function open(v, push = true) {
  if (push) { hist.push(v); minimise(false); }        // a new selection shows its card; a redraw leaves it minimised
  $("#info").hidden = false; $("#back").hidden = hist.length < 2;
  const r = { artist: viewArtist, place: viewPlace, near: viewNear, genre: viewGenre, org: viewOrg, conn: viewConn, work: viewWork }[v.t];
  $("#body").innerHTML = r ? r(v.id) : `<p class="empty">Nothing here.</p>`;
  crumb();
  $("#body").scrollTop = 0;
  if (location.hash !== "#" + v.t + ":" + v.id) history.replaceState(null, "", "#" + v.t + ":" + v.id);
}
$("#back").addEventListener("click", () => { hist.pop(); const v = hist[hist.length - 1]; if (v) open(v, false); });
$("#min").addEventListener("click", e => { e.stopPropagation(); minimise(!minimised()); });
$(".infobar").addEventListener("click", e => { if (minimised() && !e.target.closest("button")) minimise(false); });
$("#close").addEventListener("click", () => { minimise(false); hush(); $("#info").hidden = true; hist.length = 0; highlight(null); history.replaceState(null, "", location.pathname); });
$("#body").addEventListener("click", e => {
  const b = e.target.closest("[data-go]");
  if (b) { const [t, ...id] = b.dataset.go.split(":"); return open({ t, id: id.join(":") }); }
  const h = e.target.closest("[data-hear]"); if (h) return listen(h.dataset.hear);
  const g = e.target.closest("[data-genre]"); if (g) return setGenre(g.dataset.genre, g.classList.contains("chip"));
  const s = e.target.closest("[data-src]"); if (s) return showSources(s);
  const fly = e.target.closest("[data-fly]"); if (fly) return flyTo(fly.dataset.fly);
  const d = e.target.closest("[data-dev]"); if (d) return devAction(d.dataset.dev, d.dataset);
});
const go = (t, id, label) => `<button class="link" data-go="${t}:${esc(id)}">${esc(label ?? nameOf(id))}</button>`;
const placeLink = pid => pid ? go("place", pid, D.P.get(pid)?.name || pid) : `<span class="dim">place unknown</span>`;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function fmt(edtf) {
  if (!edtf) return "";
  let s = String(edtf), m;
  if ((m = s.match(/^\.\.\/(.+)$/))) return `by ${fmt(m[1])}`;
  if ((m = s.match(/^([^/.]+)\/([^/.]+)$/))) return `${fmt(m[1])}–${fmt(m[2])}`;      // 196X/197X: 1960s–1970s
  if ((m = s.match(/^([^/]+)\/\.\.$/))) return `${fmt(m[1])}–`;
  if (/^0\d{3}$/.test(s)) return String(+s);
  if ((m = s.match(/^(-?\d{4})-(\d\d)-(\d\d)$/))) return `${+m[3]} ${MONTHS[+m[2] - 1]} ${m[1]}`;
  if ((m = s.match(/^(-?\d{4})-(\d\d)$/))) return `${MONTHS[+m[2] - 1]} ${m[1]}`;
  if ((m = s.match(/^(\d{3})X$/))) return `${m[1]}0s`;
  if ((m = s.match(/^(\d{2})XX$/))) { const n = +m[1] + 1; return `${n}${{ 1: "st", 2: "nd", 3: "rd", 21: "st" }[n] || "th"} century`; }
  return s.replace("/", "–").replace("~", " (circa)").replace("?", " (uncertain)");
}
function factRow(f, withSubject) {
  const c = ROLE_COLOR[f.role] || "--dim";
  const pe = f.id && pendingFor(f.id);
  if (pe) return `<div class="item pending"><div class="l"><span class="role" style="--c:var(${c})">${esc(f.role)}</span>
      <s>${placeLink(f.pid)} <span class="date">${esc(fmt(f.edtf))}</span></s></div>
      <div class="src">${pe.fix ? "corrected" : "marked wrong"}: ${esc(pe.st)}</div></div>`;
  const subj = withSubject ? (f.k === "a" ? go("artist", f.sid) : f.k === "o" ? go("org", f.sid) : f.k === "w" ? go("work", f.sid) : go("genre", f.sid)) : placeLink(f.pid);
  return `<div class="item"><div class="l"><span class="role" style="--c:var(${c})">${esc(f.role)}</span>${subj}
      ${f.disputed ? `<span class="flag" title="Sources disagree">disputed</span>` : ""}<span class="date">${esc(fmt(f.edtf))}</span></div>
    <button class="srcbtn" data-src="${esc(f.id)}">sources</button>
    <span class="dev-only"><button class="mini" data-dev="wrong" data-fid="${esc(f.id)}">Wrong</button><button class="mini" data-dev="fix" data-fid="${esc(f.id)}">Fix</button></span></div>`;
}
const lifespan = id => { const fs = D.bySubj.get(id) || [];
  const b = fs.find(f => (f.role === "born" || f.role === "formed") && f.edtf), d = fs.find(f => (f.role === "died" || f.role === "dissolved") && f.edtf);
  return b || d ? `${b ? fmt(b.edtf) : "?"} – ${d ? fmt(d.edtf) : ""}` : ""; };
const img = file => file ? `<img class="portrait" alt="" loading="lazy" src="https://commons.wikimedia.org/wiki/Special:FilePath/${encodeURIComponent(file)}?width=480">` : "";
document.addEventListener("error", e => { if (e.target.classList?.contains("portrait")) e.target.remove(); }, true);
const wd = id => id.startsWith("wd:") ? ` · <a href="https://www.wikidata.org/wiki/${id.slice(3)}" target="_blank" rel="noopener">Wikidata</a>` : "";
const order = { born: 0, formed: 0, origin: 1, lived: 2, based: 2, active: 3, studied: 3, performed: 4, recorded: 5, composed: 5, died: 9, dissolved: 9 };
const byDate = (a, b) => (order[a.role] ?? 6) - (order[b.role] ?? 6) || (a.lo ?? 9999) - (b.lo ?? 9999);

// ---------------------------------------------------------------- listening
// listen.json: id -> [player, player id, Spotify, Apple Music, YouTube channel]; player "a": a Deezer artist, "b": a
// Deezer album, "l": all videos of a YouTube channel, "y": one YouTube video, "v": some
// videos of the channel, played one after another (then the Deezer player, if there is one, is the alternative). Nothing is loaded from either service before
// Listen is pressed. Spotify is only linked: its terms don't allow its player beside another service's.
D.L = {}; D.TOP = {};                                    // top_artists.json: the notable musicians of a genre, in order, from published lists
const LINKS = [["Spotify", "https://open.spotify.com/artist/"], ["Apple Music", "https://music.apple.com/artist/"], ["YouTube", "https://www.youtube.com/channel/"]];
function hear(id) {
  const l = D.L[id]; if (!l) return "";
  const links = LINKS.map(([n, u], i) => l[i + 2] ? `<a href="${u}${esc(l[i + 2])}" target="_blank" rel="noopener">${n}</a>` : "").join("");
  return l[0] || links ? `<div class="hear">${l[0] ? `<button class="chip strong" data-hear="${esc(id)}">▶ Listen</button>` : ""}${links}</div>` : "";
}
// the player itself is in player.js
const listenBox = () => { if (!$("#stage")) { $("#listen").innerHTML = `<div class="now" id="nowbar"></div><div id="stage"></div><p id="listennote"></p>`; Player.mount($("#stage"), heard); } };
let NOW = null;                                          // {id, k, other}: what is playing
const isYT = l => "lyv".includes(l?.[0] || "-");
function listen(id, other) { if (FL.on) endFlight(false); play(id, other); }
function play(id, other, x) {
  const l = D.L[id], s = other && l.alt || l, k = s[0];
  listenBox(); NOW = { id, k, other }; $("#listen").hidden = false; $("#info").hidden = false;
  nowBar(); note(); Player.play(k === "v" && x ? "y" : k, x || s[1]);
}
function nowBar() {
  const { id } = NOW;
  $("#nowbar").innerHTML = `<button class="link" data-back="${esc(id)}" title="Show ${esc(nameOf(id))}">♪ ${esc(nameOf(id))}</button>${FL.on
    ? `<button class="chip" id="flynext">✈ Fly on</button>` : ""}<button id="hush" class="icon" aria-label="${FL.on ? "End the flight" : "Stop"}" title="${FL.on ? "End the flight" : "Stop"}">×</button>`;
}
function note(extra = "") {
  const { id, k, other } = NOW, l = D.L[id], yt = "lyv".includes(k);
  const swap = (to, label) => `<button class="link" data-other="${esc(id)}" data-k="${to}">${label}</button> · `;
  $("#listennote").innerHTML = (FL.on && FL.why ? `<b class="leg">${FL.why}</b>` : "") + (extra ? `<b>${extra}</b> ` : "") + (yt
    ? `YouTube's <a href="https://www.youtube.com/t/terms" target="_blank" rel="noopener">terms</a> and <a href="https://policies.google.com/privacy" target="_blank" rel="noopener">Google's privacy policy</a> apply.`
    : Player.mode === "dw" ? "Deezer plays 30 seconds of each piece, or all of it if you are logged in there."
    : `30-second extracts from Deezer. <button class="link" data-full="${esc(id)}">Whole pieces</button> for those logged in there.`)
    + (FL.on ? "" : ` Nothing playing? ${l.alt ? other ? swap("", "YouTube") : swap(1, "Deezer") : ""}<a href="https://www.youtube.com/results?search_query=${encodeURIComponent(nameOf(id) + " music")}" target="_blank" rel="noopener">Search YouTube</a>`);
}
// what the player reports
function heard(what) {
  if (!NOW) return;
  if (what === "blocked") note(Player.mode === "yt" ? "Your browser wants one press on the video. After that, everything plays by itself." : "Press ▶ on a piece.");
  else if (what === "playing" || what === "widget") note();
  else if (what === "error" && !FL.on) note("YouTube doesn't play this one here.");
  if (FL.on) flightHeard(what);
}
function hush() { if (FL.on) endFlight(false); Player.stop(); NOW = null; $("#listen").hidden = true; }
$("#listen").addEventListener("click", e => {
  if (e.target.closest("#hush")) return hush();
  if (e.target.closest("#flynext")) return takeOff();
  const w = e.target.closest("[data-full]"); if (w) { const l = D.L[w.dataset.full], [k, x] = NOW.other && l.alt || l; return Player.widget(k, x); }
  const o = e.target.closest("[data-other]"); if (o) return listen(o.dataset.other, !!o.dataset.k);
  const b = e.target.closest("[data-back]"), v = hist[hist.length - 1];
  if (b) v && v.t === "artist" && v.id === b.dataset.back ? minimise(!FL.on ? false : !minimised()) : open({ t: "artist", id: b.dataset.back });
});

// ---------------------------------------------------------------- flight mode
// A YouTube video from somewhere in the world; then an aeroplane flies to another place, and a musician there is heard.
// "Anywhere" (the usual mode): any musician, the style of music drawn by lot first, so that a genre with one musician
// comes up as often as pop. "Linked": the aeroplane follows one of the musician's connections. Whole videos, five minutes at most; "Fly on" leaves earlier.
const FL = { on: false, seen: new Set(), leg: 0 }, STAY = 5 * 60e3, FAR = 250;
const canFly = id => isYT(D.L[id]) && D.P.has(D.loc.get(id));
const km = (a, b) => { const r = Math.PI / 180; return 12742 * Math.asin(Math.min(1, Math.sqrt(Math.sin((b.lat - a.lat) * r / 2) ** 2 + Math.cos(a.lat * r) * Math.cos(b.lat * r) * Math.sin((b.lon - a.lon) * r / 2) ** 2))); };
const flyMode = () => store.get("flymode", "any");
const any = xs => xs[Math.floor(Math.random() * xs.length)];
const SAID = { taught: ["taught", "studied with"], member_of: ["was a member of", "had as a member"], influenced: ["influenced", "was influenced by"],
  collaborated: ["worked with", "worked with"], played_with: ["played with", "played with"], performed_work: ["performed works by", "was performed by"],
  arranged_work: ["arranged works by", "was arranged by"], text_setting: ["set texts by", "had texts set by"] };
const WENT = { born: "was born in", lived: "lived in", died: "died in", performed: "performed in", studied: "studied in", recorded: "recorded in", composed: "composed in",
  formed: "was formed in", based: "was based in", origin: "came from", active: "was active in" };
const HOME = { born: "was born", formed: "was formed", origin: "", based: "was based", lived: "lived" };
function neighbours(id) {          // [{other, type, out}]
  FL.C ||= D.C.reduce((m, c) => { push(m, c.from, { other: c.to, type: c.type, out: 0 }); push(m, c.to, { other: c.from, type: c.type, out: 1 }); return m; }, new Map());
  return FL.C.get(id) || [];
}
const said = (a, c) => `${esc(nameOf(a))} ${(SAID[c.type] || ["is connected with", "is connected with"])[c.out]} ${esc(nameOf(c.other))}`;
// Which part of the world a place is in, by the nearest of these points: continent, then the language mostly sung there.
// Only coarse, for the flights' variety: no border is drawn from it.
const AREAS = `NA en 45 -75,40 -74,34 -84,30 -90,42 -88,39 -105,34 -118,47 -122,51 -114,61 -150,33.5 -112,32.9 -115.5,32.7 -117.1,35.1 -106.6,29.5 -98.5,27.5 -97.8,26 -81,30 -97,45 -93,37 -95,50 -97,45 -64
NA fr 47 -72
LA es 32.3 -116.6,28 -106,25.7 -101,19 -99,21 -89,15 -90,13 -86,10 -84,9 -79.5,23 -82,20.5 -76,18.8 -70.5,18.2 -66.3,10 -66,8 -72,4.6 -74,10.5 -75,3.4 -76.5,-1 -79,-12 -77,-7 -79,-16 -71,-17 -66,-25 -57,-25 -65,-33 -71,-41 -72,-34 -58,-31 -64,-34.5 -56,-45 -68
LA pt -3 -60,-1.5 -48,-4 -39,-8 -35,-13 -38.5,-16 -49,-20 -44,-23 -43,-23.5 -46.6,-30 -51,-20 -55,-25.5 -50,2.8 -60.7
CA en 18 -77,10.6 -61.3,13 -59.6,13 -61,17 -62,25 -77,6.5 -58,5.5 -55,17.3 -88.5
CA fr 19 -72.5,16.2 -61.5,14.6 -61,5 -52.5
EU en 51.5 -0.1,53.5 -2,55.9 -4,53.3 -6.3,52 -9,51.5 -3.5,57.5 -4
EU es 40.4 -3.7,41.4 2.2,37.4 -6,43.3 -3,43 -8,39.5 -0.4,28 -16
EU pt 38.7 -9.1,41.1 -8.3,37.7 -25.6
EU fr 48.9 2.3,45.7 4.8,43.5 5,44.8 -0.6,48.1 -2,50.5 4.4,42 9
EU de 52.5 13.4,48.1 11.5,50.1 8.7,53.5 10,51.3 7,48.2 16.4,47 15,47.2 8.5,51 13.7
EU nl 52.3 4.9,51.1 4
EU it 41.9 12.5,45.4 9.2,45.5 12,43.8 11.2,40.8 14.3,38 14,39.5 9
EU no 55.7 12.5,59.3 18,59.9 10.7,60.4 5.3,63.5 16,64 -21,62 -7,68 20
EU fi 60.2 25,63 27,59.4 25,57 24,54.9 24
EU pl 52.2 21,50 20,54.3 18.6,51 17,50 14.4,49 17,48.5 19
EU hu 47.5 19,46.8 24,44.4 26,47 28.5,45.8 21.2
EU sr 45.8 16,43.9 18.4,44.8 20.5,42 21.4,41.3 19.8,42.7 23.3,42.5 26,46 14.5
EU el 38 23.7,40.6 23,35.3 25,39 21
EU ru 55.7 37.6,59.9 30,50.4 30.5,49.8 24,48 35,46.5 30.7,53.9 27.5,56.8 60.6,55 83,62 129,52 104,43 132,56 45
ME tr 41 29,39.9 32.9,38.4 27.1,37 37,39 41,40.4 49.8
ME ka 41.7 44.8,40.2 44.5
ME he 32.1 34.8,31.8 35.1
ME ar 30 31.2,24 33,33.9 35.5,33.5 36.3,32 36,33.3 44.4,24.7 46.7,21.5 39.2,15.4 44.2,12.8 45,29.4 48,25.2 55.3,23.6 58.5,26 50.5,15.6 32.5,32.9 13.2,36.8 10.2,36.8 3,35.7 -0.6,34 -6.8,31.6 -8,18 -16
ME fa 35.7 51.4,32.6 51.7,29.6 52.5,36.3 59.6,38 46.3,34.5 69.2,34.3 62.2,38.6 68.8
AS uz 41.3 69.2,39.7 66.9,37.9 58.4,43.2 76.9,42.9 74.6,51 71
AS hi 28.6 77.2,31.5 74.3,24.9 67,33.7 73,26.9 75.8,26.8 81,25.3 83,23 72.6,19 72.8,21 79,27.7 85.3,30 67
AS bn 22.6 88.4,23.8 90.4,26 92,20.3 85.8
AS ta 13 80.2,17.4 78.5,13 77.6,10 76.3,9 78,6.9 79.9
AS zh 39.9 116.4,31.2 121.5,30.6 104,23.1 113.3,22.3 114.2,25 121.5,34.3 109,36 103,45.8 126.6,43.8 87.6
AS bo 29.7 91.1,27.5 89.6,47.9 106.9
AS ja 35.7 139.7,34.7 135.5,43 141,33.6 130.4,26.3 127.8
AS ko 37.6 127,35.2 129,39 125.8
AS th 13.8 100.5,18 102.6,16 104,18.8 99,11.6 104.9,16.8 96.2,21 96
AS vi 21 105.8,16 108,10.8 106.7
AS ms 3.1 101.7,1.3 103.8,-6.2 106.8,-7.6 110.5,-8.6 115.2,-7.3 112.7,3.6 98.7,-5 119.5,-3.7 128.2,1.5 110.3
AS tl 14.6 121,10.3 124,7 125.5
AF ma 12.6 -8,11.5 -5,9.6 -13.6,13.5 -15,16.7 -3
AF wo 14.7 -17.4,11.9 -15.6,15 -23.5
AF yo 6.5 3.4,9 7.5,12 8.5,6.4 2.4,5 7.5
AF ak 5.6 -0.2,6.7 -1.6,5.3 -4,12.4 -1.5,8.5 -13,6.3 -10.8,13.5 2.1
AF ln -4.3 15.3,-11.7 27.5,0.5 25,4 11.5,3.9 9.7,0.4 9.5,4.4 18.6,12.1 15
AF pt -8.8 13.2,-25.9 32.6,-19 35,0.3 6.7
AF sw -6.8 39.3,-1.3 36.8,-4 39.7,0.3 32.6,-2 30,-3.4 29.4,-11.7 43.3
AF am 9 38.7,15.3 38.9,2 45.3,9.6 44
AF mg -18.9 47.5,-23.4 43.7,-20.2 57.5,-21.1 55.5,-4.6 55.5
AF zu -26.2 28,-29.9 31,-33.9 18.4,-17.8 31,-20.1 28.6,-15.4 28.3,-22.6 17.1,-24.6 25.9,-15.8 35,-29.3 27.5
OC en -33.9 151.2,-37.8 145,-27.5 153,-31.9 115.9,-34.9 138.6,-12.5 131,-42.9 147.3,-23.7 133.9,-17 145.8,-36.8 174.8,-41.3 174.8,-43.5 172.6
OC pi 21.3 -157.9,-17.5 -149.6,-13.8 -171.8,-21.1 -175.2,-18.1 178.4,-9.4 147.2,-6 145,-9.4 160,-17.7 168.3,-22.3 166.4,-27.1 -109.4,13.4 144.8,-21.2 -159.8`
  .split("\n").flatMap(l => { const [land, tongue, ...r] = l.split(" "); return r.join(" ").split(",").map(x => { const [lat, lon] = x.split(" ").map(Number); return { land, tongue, lat, lon }; }); });
const areaOf = p => p.area ||= AREAS.reduce((m, a) => { const d = km(p, a); return d < m[0] ? [d, a] : m; }, [Infinity, null])[1];
// how much a flight to a place would be a change: of continent, of language, and away from where the last stops were
function change(p) {
  const a = areaOf(p), last = FL.trail.slice(-8).map(areaOf).reverse(), here = last[0];
  const run = k => { let n = 0; while (last[n] && last[n][k] === a[k]) n++; return n; };
  const lands = last.filter(x => x.land === a.land).length, tongues = last.filter(x => x.tongue === a.tongue).length;
  const w = (a.land !== here?.land ? 4 : 1) * (a.tongue !== here?.tongue ? 2 : 1) / (1 + lands) / (1 + tongues);
  return { w, stuck: run("tongue") >= 2 || run("land") >= 3 };       // a third in a row in one language, a fourth on one continent
}
// the styles the charts are made of: about one stop in four and never two in a row, and musicians who have other styles too come after those who don't
const CHARTS = /\bpop\b|\br&b|hip hop|^(rock|indie|electronic|soul|disco|reggaeton|latin trap|trap|urbano|house|trance|edm|dance|heavy metal|country|new wave|afrobeats)\b/i;
function anywhere() {
  const styles = new Map(), charts = g => g !== "" && CHARTS.test(nameOf(g));
  const before = new Set(store.get("flown", []));                          // nor the last 100 heard, earlier flights included
  for (const x of FL.all) if (!FL.seen.has(x) && !before.has(x)) for (const g of D.A.get(x).genres.length ? D.A.get(x).genres : [""]) push(styles, g, x);
  const chart = !FL.styles.slice(-1).some(charts) && Math.random() < 1 / 3, lots = [...styles.keys()].filter(g => !FL.styles.slice(-30).includes(g) && charts(g) === chart);
  const opts = [];
  for (let i = 0; i < 25 && lots.length; i++) {
    const g = any(lots), xs = styles.get(g), pure = xs.filter(x => !D.A.get(x).genres.some(charts)), x = any(!charts(g) && pure.length ? pure : xs), pid = D.loc.get(x);
    if (!charts(g) && !pure.length && Math.random() < .7) continue;        // only chart musicians in this style
    const c = change(D.P.get(pid)); if (!c.stuck) opts.push([c.w * Math.random(), { to: x, pid, style: g, why: g ? `${esc(nameOf(g))}: ${esc(nameOf(x))}` : `Next: ${esc(nameOf(x))}` }]);
  }
  if (opts.length) return opts.sort((a, b) => b[0] - a[0])[0][1];
  const left = FL.all.filter(x => !FL.seen.has(x)), to = any(left.length ? left : FL.all); return { to, pid: D.loc.get(to), why: `Next: ${esc(nameOf(to))}` };
}
// where to next: {to, pid, why}
function nextStop(id) {
  if (flyMode() === "any") return anywhere();
  const here = D.P.get(FL.at), fresh = x => x !== id && !FL.seen.has(x) && canFly(x);
  const far = pid => { const p = D.P.get(pid); return p && km(here, p) > FAR; };
  const pick = opts => opts.map(o => [o, change(D.P.get(o.pid))]).filter(([, c]) => !c.stuck).map(([o, c]) => [o.w * c.w * Math.random(), o]).sort((a, b) => b[0] - a[0])[0]?.[1];
  let opts = [];
  for (const c of neighbours(id)) if (fresh(c.other) && far(D.loc.get(c.other))) opts.push({ to: c.other, pid: D.loc.get(c.other), why: said(id, c), w: 3 });
  // a place in their own life, and a musician from there
  const been = new Set();
  for (const f of (D.bySubj.get(id) || []).slice().sort(byDate)) if (f.pid && WENT[f.role] && !been.has(f.pid) && far(f.pid)) { been.add(f.pid);
    const xs = (FL.from.get(f.pid) || []).filter(x => fresh(x.id)), o = any(xs);
    if (o) opts.push({ to: o.id, pid: f.pid, why: `${esc(nameOf(id))} ${WENT[f.role]} ${esc(D.P.get(f.pid).name)}, ${o.role === "origin" ? "the home of " + esc(nameOf(o.id)) : `where ${esc(nameOf(o.id))} ${HOME[o.role]}`}`, w: f.role === "performed" ? .6 : 1.5 }); }
  const direct = pick(opts); if (direct) return direct;
  opts = [];                                                                                  // through somebody in between
  for (const c of neighbours(id)) for (const d of neighbours(c.other))
    if (fresh(d.other) && far(D.loc.get(d.other))) opts.push({ to: d.other, pid: D.loc.get(d.other), why: `${said(id, c)}. ${said(c.other, d)}`, w: 1 });
  const via = pick(opts); if (via) return via;
  const mine = new Set(D.A.get(id)?.genres || []);                                             // somebody of the same genre
  opts = []; for (const x of FL.all) if (fresh(x) && far(D.loc.get(x))) { const g = D.A.get(x).genres.find(g => mine.has(g)); if (g) opts.push({ to: x, pid: D.loc.get(x), why: `${esc(nameOf(id))} and ${esc(nameOf(x))} have a genre in common: ${esc(nameOf(g))}`, w: 1 }); }
  const kin = pick(opts); if (kin) return kin;
  const all = FL.all.filter(fresh), to = pick(all.filter(x => far(D.loc.get(x))).map(x => ({ to: x, pid: D.loc.get(x), w: 1 })))?.to || any(all.length ? all : FL.all);
  return { to, pid: D.loc.get(to), why: "No connection left from here, so a flight into the blue" };
}
function startFlight() {
  FL.all = [...D.A.keys()].filter(canFly); if (!FL.all.length) return;
  FL.from = new Map();                           // place -> [{id, role}]: whose home it was
  for (const a of FL.all) { const had = new Set(); for (const f of (D.bySubj.get(a) || []).slice().sort(byDate)) if (HOME[f.role] && f.pid && !had.has(f.pid)) { had.add(f.pid); push(FL.from, f.pid, { id: a, role: f.role }); } }
  const v = hist[hist.length - 1], open1 = v?.t === "artist" && !$("#info").hidden && canFly(v.id) ? v.id : null;
  const pool = S.genre ? FL.all.filter(inGenre) : [];
  Object.assign(FL, { seen: new Set(), trail: [], styles: [] });
  const first = open1 || (pool.length ? any(pool) : flyMode() === "any" ? anywhere().to : any(FL.all));
  Object.assign(FL, { on: true, at: D.loc.get(first), why: "", leg: FL.leg + 1 });
  if (innerWidth < 760) $("#collapse").click();
  flyButton(); arrive({ to: first, pid: FL.at, why: "" }, true);
}
const flyModes = () => { for (const b of document.querySelectorAll("[data-flymode]")) b.setAttribute("aria-pressed", b.dataset.flymode === flyMode()); };
flyModes(); $("#flymodes").addEventListener("click", e => { const b = e.target.closest("[data-flymode]"); if (b) { store.set("flymode", b.dataset.flymode); flyModes(); } });
const flyButton = () => { $("#fly").textContent = FL.on ? "End the flight" : "✈ Take a flight"; $("#fly").classList.toggle("strong", !FL.on); };
// the musician's videos one at a time, in no fixed order
const videosOf = id => { const [k, x] = D.L[id]; return k === "v" ? x.slice().sort(() => Math.random() - .5) : [x]; };
function arrive(stop, first) {
  clearTimeout(FL.timer); clearPlane();
  const p = D.P.get(stop.pid); Object.assign(FL, { id: stop.to, at: stop.pid, why: stop.why, flying: false, heard: false }); FL.seen.add(stop.to); if (FL.seen.size > 100) FL.seen.delete(FL.seen.values().next().value); store.set("flown", [...store.get("flown", []).filter(x => x !== stop.to), stop.to].slice(-100)); FL.trail.push(p); FL.styles.push(stop.style ?? D.A.get(stop.to).genres[0] ?? "");
  open({ t: "artist", id: stop.to }); if (innerWidth < 760) minimise(true);
  if (map.getSource("hl")) { highlight(null); map.getSource("hl").setData({ type: "FeatureCollection", features: [ptFeat(p.id, p.name, css("--brass"))] }); applyVisibility(); }
  FL.videos = videosOf(stop.to); play(stop.to, false, FL.videos[0]);
  setPad(); if (first) map.flyTo({ center: [p.lon, p.lat], zoom: 4, duration: 2500, essential: true });
}
function flightHeard(what) {
  if (FL.flying) return;
  if (what === "playing" && !FL.heard) { FL.heard = true; FL.timer = setTimeout(takeOff, STAY); }
  else if (what === "ended") takeOff();
  else if (what === "error") { FL.videos.shift(); if (FL.videos.length && D.L[FL.id][0] === "v") play(FL.id, false, FL.videos[0]); else takeOff(); }
}
function takeOff() {
  if (!FL.on || FL.flying) return;
  clearTimeout(FL.timer); FL.flying = true; const leg = ++FL.leg;
  const a = D.P.get(FL.at), stop = nextStop(FL.id), b = D.P.get(stop.pid), d = km(a, b);
  FL.why = `${stop.why} · ${esc(a.name)} → ${esc(b.name)}, ${Math.round(d).toLocaleString("en")} km`; note(); minimise(true);
  const ms = matchMedia("(prefers-reduced-motion: reduce)").matches || a === b ? 1200 : Math.min(11000, 4500 + d * .7);
  Player.fade(ms * .9);
  const land = () => { if (FL.on && leg === FL.leg) arrive({ ...stop, why: FL.why }); };
  flyPlane(a, b, ms, () => FL.on && leg === FL.leg, land);
}
function endFlight(tidy = true) {
  FL.on = false; FL.leg++; clearTimeout(FL.timer); clearPlane(); setPad(); flyButton(); applyVisibility(); if (NOW) { nowBar(); note(); }
  if (tidy) hush();
}
// the globe's free part, beside or above the player
const setPad = () => { const w = innerWidth, off = { top: 0, bottom: 0, left: 0, right: 0 }; if (FL.on) Object.assign(off, w < 760 ? { bottom: Math.min(330, innerHeight * .42) } : { right: 400 }); map.setPadding(off); };
let plane = null;
function clearPlane() { plane?.remove(); plane = null; map.getSource("flight")?.setData(empty()); }
const PLANE = `<svg viewBox="0 0 24 24" width="44" height="44" aria-hidden="true"><path d="M12 1.5c.9 0 1.5 1.3 1.5 3v4.6l8.3 5v2.1l-8.3-2.6v4.7l2.6 1.9v1.5L12 20.5l-4.1 1.2v-1.5l2.6-1.9v-4.7l-8.3 2.6v-2.1l8.3-5V4.5c0-1.7.6-3 1.5-3z" fill="#fff" stroke="#070a12" stroke-width="1" stroke-linejoin="round"/></svg>`;
function flyPlane(a, b, ms, still, land) {
  clearPlane(); highlight(null);
  const pts = a === b ? [[a.lon, a.lat], [b.lon, b.lat]] : arc(a, b, 240), n = pts.length - 1, far = km(a, b);
  const at = t => { const x = t * n, i = Math.min(n - 1, Math.floor(x)), f = x - i; return [pts[i][0] + (pts[i + 1][0] - pts[i][0]) * f, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * f]; };
  const head = t => { const i = Math.min(n - 1, Math.floor(t * n)), r = Math.PI / 180, [x1, y1] = pts[i], [x2, y2] = pts[i + 1], dl = (x2 - x1) * r;
    return Math.atan2(Math.sin(dl) * Math.cos(y2 * r), Math.cos(y1 * r) * Math.sin(y2 * r) - Math.sin(y1 * r) * Math.cos(y2 * r) * Math.cos(dl)) / r; };
  const el = document.createElement("div"); el.className = "plane"; el.innerHTML = PLANE;
  plane = new maplibregl.Marker({ element: el, rotationAlignment: "map", pitchAlignment: "map" }).setLngLat(pts[0]).setRotation(head(0)).addTo(map);
  const z0 = map.getZoom(), cruise = Math.max(1.7, Math.min(4.2, 5.4 - Math.log2(1 + far / 700))), [cx, cy] = [map.getCenter().lng, map.getCenter().lat];
  const ease = t => t < .5 ? 2 * t * t : 1 - (2 - 2 * t) ** 2 / 2;
  let t0 = null, drawn = -1, over = false;
  const done = () => { if (!over) { over = true; clearTimeout(guard); if (still()) map.jumpTo({ center: [b.lon, b.lat], zoom: 4 }); land(); } };
  const guard = setTimeout(done, ms + 1500);                 // also when the tab is in the background and draws nothing
  requestAnimationFrame(function step(now) {
    if (over) return; if (!still()) { over = true; clearTimeout(guard); return; }
    t0 ??= now; const u = Math.min(1, (now - t0) / ms), t = ease(u), p = at(t);
    plane?.setLngLat(p).setRotation(head(t));
    const k = Math.min(1, u / .15), zEnd = 4, z = u < .5 ? z0 + (Math.min(cruise, z0) - z0) * ease(Math.min(1, u * 2)) : Math.min(cruise, z0) + (zEnd - Math.min(cruise, z0)) * ease(u * 2 - 1);
    const dx = ((p[0] - cx + 540) % 360 + 360) % 360 - 180;
    map.jumpTo({ center: [cx + dx * k, cy + (p[1] - cy) * k], zoom: z });
    const i = Math.floor(t * n); if (i !== drawn) { drawn = i; map.getSource("flight")?.setData({ type: "Feature", geometry: { type: "LineString", coordinates: [...pts.slice(0, i + 1), p] }, properties: {} }); }
    u < 1 ? requestAnimationFrame(step) : done();
  });
}
$("#fly").addEventListener("click", () => FL.on ? endFlight() : startFlight());

function viewArtist(id) {
  const a = D.A.get(id); if (!a) return `<p class="empty">Unknown artist ${esc(id)}</p>`;
  const fs = (D.bySubj.get(id) || []).slice().sort(byDate);
  const cs = D.C.filter(c => c.from === id || c.to === id);
  const af = D.AF.filter(x => x.aid === id);
  const ev = D.E.filter(e => e.performers.includes(id));
  const ws = [...D.W.values()].filter(w => w.credits.some(([x]) => x === id));
  highlight(id);
  return `${img(a.img)}<h2 class="title">${esc(a.name)}</h2>
    <div class="kicker">${a.kind === "group" ? "Group" : "Musician"}${lifespan(id) ? " · " + esc(lifespan(id)) : ""}${wd(id)}</div>
    <div class="tags">${a.genres.map(g => `<button class="tag" data-genre="${esc(g)}" title="Show this genre">${esc(nameOf(g))}</button>`).join("")}</div>
    ${hear(id)}
    <div class="sect"><h3>Places <span class="dev-only"><button class="mini" data-dev="add" data-id="${esc(id)}">Add fact</button>
      <button class="mini" data-dev="conn" data-id="${esc(id)}">Add connection</button><button class="mini" data-dev="note" data-id="${esc(id)}">Note</button></span></h3>
      ${pendingAdds(id).map(e => `<div class="item pending"><div class="l"><span class="role" style="--c:var(${ROLE_COLOR[e.add.role] || "--dim"})">${esc(e.add.role)}</span>
        ${e.add.pname ? esc(e.add.pname) : ""}<span class="date">${esc(fmt(e.add.edtf))}</span></div><div class="src">added: ${esc(e.st)}</div></div>`).join("")}
      ${fs.length ? fs.map(f => factRow(f)).join("") : pendingAdds(id).length ? "" : `<p class="empty">No places yet.</p>`}</div>
    ${cs.length ? `<div class="sect"><h3>Connections</h3>${cs.map(c => { const out = c.from === id, [o, i, col] = CONN[c.type] || [c.type, c.type, "--other"];
      return `<div class="item"><div class="l"><span class="role" style="--c:var(${col})">${out ? o : i}</span>${go("artist", out ? c.to : c.from)}<span class="date">${esc(fmt(c.edtf))}</span></div>
      <button class="srcbtn" data-src="${esc(c.id)}">sources</button>
      <span class="dev-only"><button class="mini" data-dev="wrongconn" data-cid="${esc(c.id)}" data-id="${esc(id)}">Wrong</button></span></div>`; }).join("")}</div>` : ""}
    ${af.length ? `<div class="sect"><h3>Organisations</h3>${af.map(x => `<div class="item"><div class="l"><span class="role">${esc(x.role.replace("_", " "))}</span>${go("org", x.oid)}<span class="date">${esc(fmt(x.edtf))}</span></div></div>`).join("")}</div>` : ""}
    ${ws.length ? `<div class="sect"><h3>Songs about places</h3>${ws.map(w => `<div class="item"><div class="l">${go("work", w.id, w.title)}</div></div>`).join("")}</div>` : ""}
    ${ev.length ? `<div class="sect"><h3>Gigs</h3>${ev.slice(0, 40).map(e => `<div class="item"><div class="l">${esc(e.title)} · ${placeLink(e.pid)}<span class="date">${esc(fmt(e.edtf))}</span></div></div>`).join("")}</div>` : ""}`;
}
function viewPlace(pid) {
  const p = D.P.get(pid); if (!p) return `<p class="empty">Unknown place.</p>`;
  const here = D.F.filter(f => f.pid === pid);
  const mus = here.filter(f => f.k === "a").sort((a, b) => (a.lo ?? 9999) - (b.lo ?? 9999));
  const gens = here.filter(f => f.k === "g").sort(oldest), gen = gens.filter(shownGenre), org = here.filter(f => f.k === "o"), songs = here.filter(f => f.k === "w");
  const ev = D.E.filter(e => e.pid === pid);
  highlightPlace(p);
  // the card shows what the map shows: the time span, the kinds of fact switched on, the genre
  const shown = mus.filter(f => inGenre(f.sid) && inTime(f.lo, f.hi) && S.sub[f.role] !== false);
  const limits = [S.genre && esc(nameOf(S.genre)), (S.y0 > DEF.y0 || S.y1 < DEF.y1) && `${era(S.y0)}–${era(S.y1)}`].filter(Boolean);
  const filtered = shown.length !== mus.length;
  return `<h2 class="title">${esc(p.name)}</h2><div class="kicker">${esc(p.prec)}${wd(pid)} · <button class="link" data-fly="${esc(pid)}">fly here</button></div>
    ${gens.length ? `<div class="sect"><h3>Genres that originated here <span class="dim">${gen.length < gens.length ? `${gen.length} of ${gens.length}` : gens.length}</span></h3>${gen.map(f => factRow(f, true)).join("")}</div>` : ""}
    <div class="sect"><h3>Musicians <span class="dim">${filtered ? `${limits.length ? "in " + limits.join(", ") + ": " : "shown: "}${shown.length} of ${mus.length}` : mus.length}</span></h3>
      ${shown.length ? shown.slice(0, 400).map(f => factRow(f, true)).join("") : `<p class="empty">None.</p>`}</div>
    ${org.length ? `<div class="sect"><h3>Organisations</h3>${org.map(f => factRow(f, true)).join("")}</div>` : ""}
    ${songs.length ? `<div class="sect"><h3>Songs about ${esc(p.name)}</h3>${songs.map(f => factRow(f, true)).join("")}</div>` : ""}
    ${ev.length ? `<div class="sect"><h3>Gigs</h3>${ev.map(e => `<div class="item"><div class="l">${esc(e.title)}${e.landmark ? ` <span class="flag" style="color:var(--event)">landmark</span>` : ""}<span class="date">${esc(fmt(e.edtf))}</span></div>
      <div class="src">${e.performers.map(a => go("artist", a)).join(", ")}</div></div>`).join("")}</div>` : ""}`;
}
const shownGenre = f => (!S.genre || f.sid === S.genre) && inTime(f.lo, f.hi);
// several places that share one point on the map, each with the genres that began there
function viewNear(ids) {
  const at = ids.split(",").filter(p => D.P.has(p)).map(p => [p, D.F.filter(f => f.pid === p && f.k === "g" && shownGenre(f)).sort(oldest)]).filter(([, fs]) => fs.length);
  highlightFacts(at.map(([, fs]) => fs[0]));
  const n = new Set(at.flatMap(([, fs]) => fs.map(f => f.sid))).size;
  return `<h2 class="title">${n} genre${n === 1 ? "" : "s"}</h2><div class="kicker">from ${at.length} place${at.length === 1 ? "" : "s"} close together</div>
    ${at.map(([p, fs]) => `<div class="sect"><h3>${placeLink(p)}<span class="dim">${fs.length}</span></h3>${fs.map(f => factRow(f, true)).join("")}</div>`).join("")}`;
}
function viewGenre(gid) {
  const g = D.G.get(gid); if (!g) return `<p class="empty">Unknown genre.</p>`;
  const fs = (D.bySubj.get(gid) || []);
  const { top = [], composers = [], performers = [] } = D.TOP[gid.slice(3)] || {}, lead = [...top, ...composers, ...performers], first = new Set(lead.map(x => "wd:" + x.wikidata));
  const notable = (title, xs) => !xs.length ? "" : `<div class="sect"><h3>${title}</h3>${xs.map(x => `<div class="item"><div class="l">${D.A.has("wd:" + x.wikidata) ? go("artist", "wd:" + x.wikidata).replace(">" + esc(nameOf("wd:" + x.wikidata)) + "<", ">" + esc(x.name) + "<") : `<span class="dim" title="Not in Melomundi yet">${esc(x.name)}</span>`}</div></div>`).join("")}</div>`;
  const people = [...D.A.values()].filter(a => a.genres.includes(gid) && !first.has(a.id));
  highlightFacts(fs);
  return `<h2 class="title">${esc(g.name)}</h2><div class="kicker">${esc(g.region || "")}${wd("")}</div>
    <div class="row" style="justify-content:flex-start"><button class="chip ${S.genre === gid ? "on" : ""}" data-genre="${esc(gid)}">${S.genre === gid ? "Showing only this genre · show all" : "Show only this genre"}</button>
      <span class="dev-only"><button class="mini" data-dev="note" data-id="${esc(gid)}">Note</button></span></div>
    <div class="sect"><h3>Originated in <span class="dev-only"><button class="mini" data-dev="add" data-id="${esc(gid)}" data-g="1">Add place</button></span></h3>
      ${pendingAdds(gid).map(e => `<div class="item pending"><div class="l"><span class="role">${esc(e.add.role)}</span>${esc(e.add.pname || "")}<span class="date">${esc(fmt(e.add.edtf))}</span></div><div class="src">added: ${esc(e.st)}</div></div>`).join("")}
      ${fs.length ? fs.map(f => factRow(f)).join("") : pendingAdds(gid).length ? "" : `<p class="empty">Not known yet.</p>`}</div>
    ${notable("Notable musicians", top)}
    ${notable("Notable composers", composers)}
    ${notable("Notable performers", performers)}
    <div class="sect"><h3>${lead.length ? "More musicians" : "Musicians"} <span class="dim">${people.length}</span></h3>${people.sort((a, b) => a.name.localeCompare(b.name)).slice(0, 300)
      .map(a => `<div class="item"><div class="l">${go("artist", a.id)}<span class="date">${esc(lifespan(a.id))}</span></div></div>`).join("")}</div>`;
}
function viewOrg(oid) {
  const o = D.O.get(oid); if (!o) return `<p class="empty">Unknown organisation.</p>`;
  const fs = (D.bySubj.get(oid) || []).slice().sort(byDate);
  const members = D.AF.filter(x => x.oid === oid);
  highlightFacts(fs);
  return `<h2 class="title">${esc(o.name)}</h2><div class="kicker">${esc((o.type || "").replace("_", " "))}${wd(oid)}</div>
    <div class="sect"><h3>Places <span class="dev-only"><button class="mini" data-dev="add" data-id="${esc(oid)}" data-org="1">Add fact</button><button class="mini" data-dev="note" data-id="${esc(oid)}">Note</button></span></h3>
      ${fs.length ? fs.map(f => factRow(f)).join("") : `<p class="empty">No places yet.</p>`}</div>
    ${members.length ? `<div class="sect"><h3>People</h3>${members.map(x => `<div class="item"><div class="l"><span class="role">${esc(x.role.replace("_", " "))}</span>${go("artist", x.aid)}<span class="date">${esc(fmt(x.edtf))}</span></div></div>`).join("")}</div>` : ""}`;
}
function viewWork(wid) {
  const w = D.W.get(wid); if (!w) return `<p class="empty">Unknown work.</p>`;
  const fs = D.bySubj.get(wid) || []; highlightFacts(fs);
  return `<h2 class="title">${esc(w.title)}</h2><div class="kicker">Song${wd(wid)}</div>
    <div class="sect"><h3>About</h3>${fs.map(f => factRow(f)).join("")}</div>
    <div class="sect"><h3>By</h3>${w.credits.map(([a, r]) => `<div class="item"><div class="l"><span class="role">${esc(r)}</span>${go("artist", a)}</div></div>`).join("")}</div>`;
}
function viewConn(cid) {
  const c = D.C.find(x => x.id === cid); if (!c) return "";
  const [o, , col] = CONN[c.type] || [c.type, "", "--other"];
  highlightConn(c);
  return `<h2 class="title">${go("artist", c.from)}</h2><div class="kicker" style="color:var(${col})">${esc(o)}</div><h2 class="title">${go("artist", c.to)}</h2>
    <div class="kicker">${esc(fmt(c.edtf))}</div><button class="srcbtn" style="padding-left:0" data-src="${esc(c.id)}">sources</button>`;
}

const SRC = {};                                  // sources come in 64 shards (pipeline/export_app.py)
const shardOf = id => { let h = 0; for (const ch of String(id)) h = (Math.imul(h, 31) + ch.codePointAt(0)) >>> 0; return h % 64; };
async function showSources(btn) {
  const id = btn.dataset.src, k = shardOf(id);
  btn.textContent = "loading sources…";
  try { SRC[k] = SRC[k] || await getJSON(`data/sources/${k}.json`); } catch { btn.textContent = "sources could not be loaded"; return; }
  const list = SRC[k][id] || [];
  const html = list.length ? list.map(([cit, kind, quote, stance]) => {
    const url = /^https?:/.test(cit) ? cit : null;
    return `<div class="src">${stance === "refutes" ? "<b>against:</b> " : ""}${url ? `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(kind)}</a>` : esc(cit)}${quote ? ` — <q>${esc(quote)}</q>` : ""}</div>`;
  }).join("") : `<div class="src">No source recorded.</div>`;
  btn.insertAdjacentHTML("afterend", html); btn.remove();
}

// ---------------------------------------------------------------- highlight
const ptFeat = (pid, label, color) => { const p = D.P.get(pid); return p && { type: "Feature", geometry: { type: "Point", coordinates: [p.lon, p.lat] }, properties: { label, color } }; };
function highlight(id) {
  if (!map.getSource("hl")) return;
  if (!id) { map.getSource("hl").setData(empty()); map.getSource("hlpath").setData(empty()); map.getSource("hlconn").setData(empty()); selected(); return; }
  const fs = (D.bySubj.get(id) || []).filter(f => f.pid).sort(byDate);
  highlightFacts(fs, true);
  const people = D.C.filter(c => c.from === id || c.to === id).map(c => { const a = D.P.get(D.loc.get(c.from)), b = D.P.get(D.loc.get(c.to));
    return a && b && a !== b && { type: "Feature", geometry: { type: "LineString", coordinates: arc(a, b) }, properties: { type: c.type } }; }).filter(Boolean);
  const lines = [], path = []; for (const f of fs) { const p = D.P.get(f.pid); if (p && (!path.length || path[path.length - 1].id !== p.id)) path.push(p); }
  for (let i = 1; i < path.length; i++) lines.push({ type: "Feature", geometry: { type: "LineString", coordinates: arc(path[i - 1], path[i]) }, properties: {} });
  map.getSource("hlpath").setData({ type: "FeatureCollection", features: lines });
  map.getSource("hlconn").setData({ type: "FeatureCollection", features: people });
  selected({ roles: sel.roles, path: lines.length > 0, conns: [...new Set(people.map(f => f.properties.type))] });
}
function highlightFacts(fs, keepPath) {
  const feats = fs.filter(f => f.pid).map(f => ptFeat(f.pid, `${f.role} · ${D.P.get(f.pid)?.name}`, css(ROLE_COLOR[f.role] || "--other"))).filter(Boolean);
  map.getSource("hl")?.setData({ type: "FeatureCollection", features: feats });
  if (!keepPath) { map.getSource("hlpath")?.setData(empty()); map.getSource("hlconn")?.setData(empty()); }
  selected({ roles: [...new Set(fs.filter(f => D.P.get(f.pid)).map(f => f.role))] });
  fit(feats.map(f => f.geometry.coordinates));
}
// both musicians of a connection, at the places the connection arcs join, with the arc between them
function highlightConn(c) {
  const feats = [c.from, c.to].map(a => D.loc.get(a) && ptFeat(D.loc.get(a), nameOf(a), css("--neutral"))).filter(Boolean);
  map.getSource("hl")?.setData({ type: "FeatureCollection", features: feats });
  const a = D.P.get(D.loc.get(c.from)), b = D.P.get(D.loc.get(c.to));
  map.getSource("hlpath")?.setData(empty());
  map.getSource("hlconn")?.setData(a && b && a !== b ? { type: "FeatureCollection",
    features: [{ type: "Feature", geometry: { type: "LineString", coordinates: arc(a, b) }, properties: { type: c.type } }] } : empty());
  selected({ people: feats.length > 0, conns: a && b && a !== b ? [c.type] : [] });
  fit(feats.map(f => f.geometry.coordinates));
}
function highlightPlace(p) { map.getSource("hl")?.setData({ type: "FeatureCollection", features: [ptFeat(p.id, p.name, css("--neutral"))] }); map.getSource("hlpath")?.setData(empty()); map.getSource("hlconn")?.setData(empty()); selected(); }
function fit(coords) {
  if (!coords.length || FL.on) return;       // in flight the aeroplane leads
  if (coords.length === 1) return map.flyTo({ center: coords[0], zoom: Math.max(map.getZoom(), 4), essential: true });
  const b = coords.reduce((b, c) => b.extend(c), new maplibregl.LngLatBounds(coords[0], coords[0]));
  const w = map.getContainer().clientWidth, h = map.getContainer().clientHeight;
  const pad = w < 800 ? { top: 40, bottom: 40, left: 20, right: 20 }      // a phone: the panel lies over the map
    : { top: 80, bottom: 80, left: $("#side").hidden ? 60 : 340, right: $("#info").hidden || minimised() ? 60 : 420 };
  if (pad.left + pad.right >= w || pad.top + pad.bottom >= h) return map.flyTo({ center: b.getCenter(), zoom: 3, essential: true });
  try { map.fitBounds(b, { padding: pad, maxZoom: 7, duration: 1200 }); }
  catch { map.flyTo({ center: b.getCenter(), zoom: 3, essential: true }); }
}
function flyTo(pid) { const p = D.P.get(pid); if (p) map.flyTo({ center: [p.lon, p.lat], zoom: p.prec === "country" ? 4 : p.prec === "region" ? 6 : 11, essential: true }); }

// ---------------------------------------------------------------- developer mode
const ROLES_A = ["born", "died", "lived", "formed", "dissolved", "origin", "active", "studied", "performed", "recorded", "composed"];
const ROLES_O = ["formed", "based", "dissolved"];
const ROLES_G = ["originated", "scene"];
const CONN_T = { student_of: "student of", teacher_of: "teacher of", member_of: "member of", has_member: "has member",
                 influenced_by: "influenced by", influenced: "influenced", played_with: "played with", accompanied: "accompanied", collaborated: "collaborated with",
                 performed_work_by: "performed works by", work_performed_by: "works performed by",
                 arranged_work_by: "arranged works by", work_arranged_by: "works arranged by",
                 set_text_by: "set texts by", text_set_by: "texts set by" };
const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const EDTF = /^(-?\d{4}(-\d\d(-\d\d)?)?|\d{3}X|\d{2}XX)[~?]?(\/(-?\d{4}(-\d\d(-\d\d)?)?|\.\.))?$/;
const tq = s => JSON.stringify(String(s));          // a TOML basic string

function setDevUI() { document.body.classList.toggle("dev", !!S.dev); $("#devbtn").textContent = S.dev ? "Developer: on" : "Developer"; tray(); }
$("#devbtn").addEventListener("click", async () => {
  let me = null, why = "";
  try { const r = await fetch("api/me", { credentials: "same-origin", redirect: "manual" });
        const j = await r.json().catch(() => ({})); if (r.ok) me = j.email; else why = j.reason || `the server answered ${r.status}`; }
  catch (x) { why = "the server could not be reached"; }
  dialog(`<h3>Developer mode</h3>
    <p>Edits you make here are written into the curation files in the repository, the same files the build reads.
       The map updates after the next build, about ten minutes after you save.</p>
    ${me ? `<p>Logged in as <b>${esc(me)}</b>.</p>` : `<p>Log in first. Editing goes through Melomundi's server, which holds the GitHub key; your browser never sees it.</p>
      <p class="flag">Not logged in for editing: ${esc(why)}</p>`}
    <div class="acts">${S.dev ? `<button class="chip" value="off">Turn off</button>` : ""}<button class="chip" value="cancel">Cancel</button>
      ${me ? `<button class="chip strong" value="on">Turn on</button>` : `<button class="chip strong" value="login">Log in</button>`}</div>`,
    v => {
      if (v === "login") { location.href = "api/login"; return; }
      if (v === "off") { S.dev = null; store.set("mm.dev", null); }
      if (v === "on") { S.dev = { email: me }; store.set("mm.dev", S.dev); }
      setDevUI(); const cur = hist[hist.length - 1]; if (cur) open(cur, false);
    });
});
if (location.hash === "#developer") { history.replaceState(null, "", location.pathname); setTimeout(() => $("#devbtn").click(), 300); }   // back from a login

function dialog(html, onClose) {
  const d = $("#dlg"); $("#dlgform").innerHTML = html;
  d.onclose = null; if (d.open) d.close(); d.showModal();
  $("#dlgform").onsubmit = e => {
    const v = e.submitter?.value;
    if (v && v !== "cancel" && onClose && onClose(v) === false) { e.preventDefault(); return; }
  };
}
function placePicker(id, value) {
  return `<div class="picker"><input id="${id}" type="text" autocomplete="off" placeholder="Type a place name" value="${esc(value ? nameOf(value) : "")}" data-val="${esc(value || "")}">
    <ul id="${id}-hits"></ul></div><p class="note" id="${id}-note">${value ? esc(value) : "Places already on the map come first; others are looked up on Wikidata."}</p>`;
}
function wirePicker(id, kind = "place") {
  const inp = $("#" + id), ul = $("#" + id + "-hits"), note = $("#" + id + "-note"); let t = null;
  inp.addEventListener("input", () => {
    inp.dataset.val = ""; note.textContent = "Not chosen yet."; clearTimeout(t);
    const local = hitsFor(inp.value, [kind], 6).map(([n, , qid]) => `<li data-v="${esc(qid)}">${esc(n)} <small>${kind === "place" ? esc(D.P.get(qid)?.prec || "") : "in Melomundi"}</small></li>`);
    ul.innerHTML = local.join("");
    if (inp.value.trim().length < 2) return;
    t = setTimeout(async () => {
      try {
        const r = await fetch(`https://www.wikidata.org/w/api.php?action=wbsearchentities&format=json&origin=*&limit=8&language=en&uselang=en&search=${encodeURIComponent(inp.value)}`);
        const j = await r.json();
        ul.innerHTML = local.join("") + (j.search || []).filter(s => !local.some(l => l.includes(`"wd:${s.id}"`)))
          .map(s => `<li data-v="wd:${esc(s.id)}" data-label="${esc(s.label || s.id)}">${esc(s.label || s.id)} <small>${esc((s.description || "").slice(0, 48))}</small></li>`).join("");
      } catch {}
    }, 300);
  });
  ul.addEventListener("click", e => { const li = e.target.closest("li"); if (!li) return;
    inp.dataset.val = li.dataset.v; inp.value = li.dataset.label || li.firstChild.textContent.trim(); ul.innerHTML = "";
    note.textContent = li.dataset.v + (li.querySelector("small") ? " · " + li.querySelector("small").textContent : ""); });
}
const sourceFields = (why) => `
  <label for="srcurl">Source (address, book, or “my own knowledge”)</label><input id="srcurl" type="text" placeholder="https://…">
  <label for="quote">${why}</label><textarea id="quote" rows="2"></textarea>`;
const srcToml = () => { const u = $("#srcurl").value.trim(), q = $("#quote").value.trim();
  return `sources = [{ ref = "melomundi-review", locator = ${tq(u || `Melomundi app, ${today()}`)}${q ? `, quote = ${tq(q)}` : ""} }]`; };

function devAction(kind, ds) {
  if (kind === "wrong" || kind === "fix") {
    const f = D.F.find(x => x.id === ds.fid); if (!f) return;
    const isOrg = f.k === "o", isGenre = f.k === "g", roles = isOrg ? ROLES_O : isGenre ? ROLES_G : ROLES_A;
    const what = `${f.role}${f.pid ? " in " + nameOf(f.pid) : ""}${f.edtf ? " " + fmt(f.edtf) : ""}`;
    if (f.k !== "a" && f.k !== "o" && f.k !== "g") return dialog(`<h3>Not editable here yet</h3><p>Song claims are edited in the curation files for now. Use Note instead.</p><div class="acts"><button class="chip" value="cancel">Close</button></div>`);
    dialog(`<h3>${kind === "wrong" ? "Mark as wrong" : "Correct"}: ${esc(nameOf(f.sid))}</h3><p class="dim">${esc(what)}</p>
      ${kind === "fix" ? `<label for="role">Role</label><select id="role">${roles.map(r => `<option ${r === f.role ? "selected" : ""}>${r}</option>`).join("")}</select>
      <label for="pl">Place</label>${placePicker("pl", f.pid)}<label for="dt">Date (EDTF: 1927-01-25, 1927, 192X, 1925/1930, 1925~)</label><input id="dt" type="text" value="${esc(f.edtf || "")}">` : ""}
      ${kind === "wrong" ? `<p class="dim">It leaves the map at the next update, and Claude looks into why it is wrong (a wrong match is put right).</p>
      <label for="quote">Why it is wrong (optional)</label><textarea id="quote" rows="2"></textarea>` : sourceFields("Supporting sentence (optional)")}
      <div class="acts"><button class="chip" value="cancel">Cancel</button><button class="chip strong" value="ok">${kind === "wrong" ? "Wrong" : "Add to edits"}</button></div>`, v => {
        const reason = $("#quote").value.trim() || (kind === "fix" ? "corrected in the Melomundi app" : "marked wrong in the app");
        // exactly this claim: "active in Leipzig" (undated) must not reject "active in Leipzig 1723–1750"
        const rej1 = `\n[[reject]]\nrole = ${tq(f.role)}\n${f.pid ? `place = ${tq(f.pid)}   # ${nameOf(f.pid)}\n` : ""}${f.edtf ? `date = ${tq(f.edtf)}\n` : ""}exact = true\nreason = ${tq(reason)}\n${kind === "wrong" ? "review = true\n" : ""}`;
        if (kind === "wrong") return queue(f.sid, isOrg, rej1, `wrong: ${nameOf(f.sid)} ${what}`, { fid: f.id, genre: isGenre });
        const role = $("#role").value, pl = $("#pl").dataset.val, dt = $("#dt").value.trim();
        if (!pl && !dt) return false;
        if (dt && !EDTF.test(dt)) { $("#dt").focus(); return false; }
        if (pl === f.pid && dt === (f.edtf || "") && role === f.role) return;
        // reject the claim only when something in it is replaced; a date added to an undated claim
        // leaves it (the app then shows only the dated one)
        const rej = (role !== f.role || (f.pid && pl !== f.pid) || (f.edtf && dt !== f.edtf)) ? rej1 : "";
        const add = `\n[[fact]]\nrole = ${tq(role)}\n${pl ? `place = ${tq(pl)}   # ${$("#pl").value}\n` : ""}${dt ? `date = ${tq(dt)}\n` : ""}${srcToml()}\n`;
        queue(f.sid, isOrg, rej + add, `fix: ${nameOf(f.sid)} ${role} ${pl ? $("#pl").value : ""} ${dt}`,
          { fid: rej ? f.id : null, fix: true, genre: isGenre, add: { role, pname: pl ? $("#pl").value : "", edtf: dt } });
      });
    if (kind === "fix") wirePicker("pl");
    return;
  }
  if (kind === "add") {
    const isOrg = !!ds.org, isGenre = !!ds.g, roles = isOrg ? ROLES_O : isGenre ? ROLES_G : ROLES_A;
    dialog(`<h3>Add a fact: ${esc(nameOf(ds.id))}</h3><label for="role">Role</label><select id="role">${roles.map(r => `<option>${r}</option>`).join("")}</select>
      <label for="pl">Place</label>${placePicker("pl")}<label for="dt">Date (EDTF, optional)</label><input id="dt" type="text" placeholder="1927-01-25">
      ${sourceFields("Supporting sentence (optional)")}<div class="acts"><button class="chip" value="cancel">Cancel</button><button class="chip strong" value="ok">Add to edits</button></div>`, () => {
        const role = $("#role").value, pl = $("#pl").dataset.val, dt = $("#dt").value.trim();
        if (!pl && !dt) return false; if (dt && !EDTF.test(dt)) { $("#dt").focus(); return false; }
        queue(ds.id, isOrg, `\n[[fact]]\nrole = ${tq(role)}\n${pl ? `place = ${tq(pl)}   # ${$("#pl").value}\n` : ""}${dt ? `date = ${tq(dt)}\n` : ""}${srcToml()}\n`,
          `add: ${nameOf(ds.id)} ${role} ${pl ? $("#pl").value : ""} ${dt}`, { genre: isGenre, add: { role, pname: pl ? $("#pl").value : "", edtf: dt } });
      });
    wirePicker("pl");
  }
  if (kind === "conn") {
    dialog(`<h3>Add a connection: ${esc(nameOf(ds.id))}</h3><label for="ct">${esc(nameOf(ds.id))} is…</label>
      <select id="ct">${Object.entries(CONN_T).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>
      <label for="ar">…this artist</label>${placePicker("ar").replace("Type a place name", "Type a name").replace(/Places already[^<]*/, "Artists in Melomundi first, then Wikidata.")}
      <label for="dt">Date (optional)</label><input id="dt" type="text" placeholder="1925/1930">
      ${sourceFields("Supporting sentence (optional)")}<div class="acts"><button class="chip" value="cancel">Cancel</button><button class="chip strong" value="ok">Add to edits</button></div>`, () => {
        const other = $("#ar").dataset.val, dt = $("#dt").value.trim(); if (!other) return false; if (dt && !EDTF.test(dt)) return false;
        queue(ds.id, false, `\n[[connection]]\ntype = ${tq($("#ct").value)}\nartist = ${tq(other)}   # ${$("#ar").value}\n${dt ? `date = ${tq(dt)}\n` : ""}${srcToml()}\n`,
          `connection: ${nameOf(ds.id)} ${CONN_T[$("#ct").value]} ${$("#ar").value}`);
      });
    wirePicker("ar", "artist");
  }
  if (kind === "wrongconn") {
    const c = D.C.find(x => x.id === ds.cid); if (!c) return;
    const me = ds.id, other = c.from === me ? c.to : c.from;
    const type = { taught: c.from === me ? "teacher_of" : "student_of", member_of: c.from === me ? "member_of" : "has_member", influenced: c.from === me ? "influenced" : "influenced_by",
                   performed_work: c.from === me ? "performed_work_by" : "work_performed_by",
                   arranged_work: c.from === me ? "arranged_work_by" : "work_arranged_by",
                   text_setting: c.from === me ? "set_text_by" : "text_set_by" }[c.type] || c.type;
    dialog(`<h3>Mark as wrong</h3><p>${esc(nameOf(me))} ${esc(CONN_T[type] || type)} ${esc(nameOf(other))}</p>
      <p class="dim">It leaves the map at the next update, and Claude looks into why it is wrong.</p>
      <label for="quote">Why it is wrong (optional)</label><textarea id="quote" rows="2"></textarea>
      <div class="acts"><button class="chip" value="cancel">Cancel</button><button class="chip strong" value="ok">Wrong</button></div>`, () => {
        const reason = $("#quote").value.trim() || "marked wrong in the app";
        queue(me, false, `\n[[reject_connection]]\ntype = ${tq(type)}\nartist = ${tq(other)}   # ${nameOf(other)}\nreason = ${tq(reason)}\nreview = true\n`, `wrong connection: ${nameOf(me)} – ${nameOf(other)}`);
      });
  }
  if (kind === "note") {
    dialog(`<h3>Note on ${esc(nameOf(ds.id))}</h3><p class="note">Saved to curation/app_notes.md for a later editing session.</p>
      <textarea id="quote" rows="4"></textarea><div class="acts"><button class="chip" value="cancel">Cancel</button><button class="chip strong" value="ok">Add to edits</button></div>`, () => {
        const t = $("#quote").value.trim(); if (!t) return false;
        S.edits.push({ key: key(), note: true, id: ds.id, text: `- ${today()} · ${nameOf(ds.id)} (${ds.id}): ${t.replace(/\n+/g, " ")}\n`, summary: `note: ${nameOf(ds.id)}` }); saveEdits();
      });
  }
}
const key = () => Math.random().toString(36).slice(2, 10);
function queue(id, isOrg, toml, summary, card = {}) {
  S.edits.push({ key: key(), id, org: isOrg, name: nameOf(id), toml, summary, ...card }); saveEdits();
}
function saveEdits() { store.set("mm.edits", S.edits); store.set("mm.saved", S.saved); tray(); redraw(); }
function redraw() { const v = hist[hist.length - 1]; if (v && !$("#info").hidden) { const y = $("#body").scrollTop; open(v, false); $("#body").scrollTop = y; } }
// what the card shows for an edit before the map has it: "unsaved", or "saved" until a build newer than the save
const pendingEdits = () => [...S.edits.map(e => ({ ...e, st: "not saved yet" })),
  ...S.saved.map(e => ({ ...e, st: "saved; on the map after the next build" }))];
function pendingFor(fid) { return pendingEdits().find(e => e.fid === fid); }
function pendingAdds(sid) { return pendingEdits().filter(e => e.add && e.id === sid); }
function tray() { $("#tray").hidden = !S.dev || !S.edits.length; $("#traytext").textContent = `${S.edits.length} edit${S.edits.length === 1 ? "" : "s"} not saved yet`; }
$("#traylist").addEventListener("click", () => dialog(`<h3>Edits to save</h3>${S.edits.map((e, i) => `<div class="item"><div class="l">${esc(e.summary)}
  <button class="mini" value="del${i}" style="margin-left:auto">Remove</button></div></div>`).join("")}
  <div class="acts"><button class="chip" value="cancel">Close</button><button class="chip" value="clear">Discard all</button></div>`, v => {
    if (v === "clear") S.edits = []; else if (v.startsWith("del")) S.edits.splice(+v.slice(3), 1); saveEdits();
  }));

$("#traysave").addEventListener("click", async () => {
  const btn = $("#traysave"); btn.disabled = true;
  for (const e of S.edits) e.key = e.key || key();
  const at = new Date().toISOString();        // before the commits, so any build of them is later
  let res, err = null;
  try {
    const r = await fetch("api/edit", { method: "POST", credentials: "same-origin", redirect: "manual",
      headers: { "content-type": "application/json" }, body: JSON.stringify({ edits: S.edits }) });
    if (r.status === 401 || r.type === "opaqueredirect") throw new Error("your login has expired: open Developer and log in again");
    res = await r.json(); if (!r.ok) throw new Error(res.error || r.status);
  } catch (x) { err = x.message; }
  btn.disabled = false;
  if (err) return dialog(`<h3>Not saved</h3><p class="flag">${esc(err)}</p><p>Your edits are kept here; try again.</p><div class="acts"><button class="chip strong" value="cancel">OK</button></div>`);
  const ok = new Set(res.saved);
  S.saved.push(...S.edits.filter(e => ok.has(e.key)).map(e => ({ ...e, at })));
  S.edits = S.edits.filter(e => !ok.has(e.key)); saveEdits();
  dialog(`<h3>${res.failed.length ? "Some edits were not saved" : "Saved"}</h3>
    <p>${ok.size} edit${ok.size === 1 ? "" : "s"} written to the repository.${ok.size ? " The map updates after the next build, in about ten minutes." : ""}</p>
    ${res.failed.map(f => `<p class="flag">${esc(f.error)}</p>`).join("")}
    <div class="acts"><button class="chip strong" value="cancel">OK</button></div>`);
});

// ---------------------------------------------------------------- start
$("#key").open = store.get("mm.key", innerWidth > 760);
$("#key").addEventListener("toggle", () => store.set("mm.key", $("#key").open));
renderLayers(); $("#undated").checked = S.undated; showYears(); setDevUI();
// progress and any failure show under Play as well, where they are seen on a phone with the panel open
const status = (t, frac) => { $("#stats").innerHTML = frac == null ? esc(t) :
  `${esc(t)}<span class="bar"><span style="width:${Math.round(frac * 100)}%"></span></span>`; };
status("Loading the atlas…", 0);
getJSON("data/core.json", (n, total) => {
  $("#loadbytes").textContent = `${(n / 1048576).toFixed(1)} MB`;
  status(`Loading the atlas… ${(n / 1048576).toFixed(1)}${total && n <= total ? " of " + (total / 1048576).toFixed(1) : ""} MB`, total && n <= total ? n / total : null);
}).then(core => {
  status("Drawing the map…");
  index(core); firstYear(); $("#loading").remove();
  // the map works without these; data/listen_yt.json: a video for musicians without a player (listen/youtube.py),
  // data/listen_ch.json: videos from the musicians' own channels, looked over (listen/channels.py)
  const quiet = u => getJSON(u).catch(() => ({}));
  Promise.all([quiet("listen.json"), quiet("data/listen_yt.json"), quiet("data/listen_ch.json"), quiet("top_artists.json")]).then(([l, y, c, t]) => {
    D.TOP = t.genres || {};
    for (const [q, x] of Object.entries(y)) { const id = "wd:" + q; o = l[id] || []; if (x.v) { l[id] = ["y", x.v, ...o.slice(2)]; if (o[0] && o[0] !== "l") l[id].alt = o.slice(0, 2); } }
    for (const [q, v] of Object.entries(c)) { const id = "wd:" + q, o = l[id] || []; l[id] = ["v", v, ...o.slice(2)]; if (o[0] && o[0] !== "l") l[id].alt = o.slice(0, 2); }
    D.L = l; redraw(); $("#fly").disabled = false;
  });
  // saved edits the map now has: drop them (a build that started after the save includes it)
  if (core.built_at) { S.saved = S.saved.filter(e => Date.parse(e.at) > Date.parse(core.built_at)); store.set("mm.saved", S.saved); }
  if (S.genre && !D.G.has(S.genre)) S.genre = null; setGenre(S.genre);
  const start = () => { try { addLayers(); stats(); if (S.genre) fitGenre(); route(); } catch (e) { status("The map could not be drawn: " + e.message); } };
  if (mapLoaded) start(); else map.once("load", start);
}).catch(err => { const m = "The atlas could not load: " + err.message; status(m); const l = $("#loading"); if (l) l.textContent = m; });
function route() { const m = location.hash.match(/^#(artist|genre|org|place|near|work|conn):(.+)$/); if (m) open({ t: m[1], id: decodeURIComponent(m[2]) }); }
window.addEventListener("hashchange", () => { const v = hist[hist.length - 1]; if (!v || location.hash !== "#" + v.t + ":" + v.id) route(); });
}
