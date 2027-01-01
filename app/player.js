// Melomundi's player: YouTube videos in YouTube's own player, Deezer's 30-second extracts in an <audio> element of ours.
//
// Why it is built like this: Safari, and every browser on an iPhone, doesn't pass a press on Listen on to a player of
// another site, so a fresh YouTube frame waits there for a press of its own. Therefore
//  - there is one YouTube frame, made at the first Listen and kept: once it has been pressed, every later video starts by itself;
//  - Deezer's extracts play in our own <audio>, for which the press on Listen counts.
// The frame is steered with the messages YouTube's iframe API uses (enablejsapi=1), so that no script of theirs runs in this page.
// Nothing is loaded from either service before Listen is pressed.
const Player = (() => {
  const YTO = "https://www.youtube-nocookie.com";
  const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
  let box = null, cb = () => {}, frame = null, ready = false, hello = null, watch = null, wait = null, fading = null;
  let mode = null, run = 0, pressed = false, started = false, ids = [], left = 0;
  const audio = new Audio(); audio.preload = "auto";
  let tracks = [], at = 0;
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

  // ------------------------------------------------------------ YouTube
  const say = m => frame?.contentWindow?.postMessage(JSON.stringify({ id: "mm", channel: "widget", ...m }), YTO);
  const tell = (func, ...args) => say({ event: "command", func, args });
  function makeFrame(src) {
    frame = el("iframe"); frame.title = "YouTube player"; frame.allowFullscreen = true;
    frame.allow = "autoplay; encrypted-media; fullscreen; picture-in-picture; clipboard-write";
    frame.referrerPolicy = "strict-origin-when-cross-origin"; frame.src = src; ready = false;
    frame.addEventListener("load", () => { clearInterval(hello); let n = 0; hello = setInterval(() => { if (ready || ++n > 40) return clearInterval(hello); say({ event: "listening" }); }, 250); });
    box.append(frame);
  }
  addEventListener("message", e => {
    if (e.origin !== YTO || !frame || e.source !== frame.contentWindow) return;
    let m; try { m = typeof e.data === "string" ? JSON.parse(e.data) : e.data; } catch { return; }
    if (!ready && (m.event === "onReady" || m.event === "initialDelivery")) {
      ready = true; clearInterval(hello);
      tell("addEventListener", "onStateChange"); tell("addEventListener", "onError");
      if (watch) { const w = watch; watch = null; w(); }
    }
    if (mode !== "yt") return;
    const state = m.event === "onStateChange" ? m.info : m.event === "infoDelivery" ? m.info?.playerState : undefined;
    if (state === 1) { clearTimeout(wait); if (!started) { started = pressed = true; cb("playing"); } }
    else if (state === 0 && started) { started = false; cb("ended"); }
    if (m.event === "onError") { clearTimeout(wait); if (left > 0) { left--; tell("nextVideo"); expect(); } else cb("error", m.info); }
  });
  // not playing after a while: the browser wants a press in the player itself (this once)
  const expect = () => { clearTimeout(wait); const r = run; wait = setTimeout(() => { if (r === run && !started) cb("blocked"); }, 4500); };
  function youtube(kind, x) {               // "v": [videos], "y": a video, "l": a list of videos
    stopAudio(); mode = "yt"; run++; started = false; clearInterval(fading);
    ids = kind === "l" ? [] : [].concat(x); left = kind === "l" ? 3 : ids.length - 1;     // videos to skip to when one can't be played here
    const q = new URLSearchParams({ autoplay: 1, playsinline: 1, enablejsapi: 1, rel: 0, origin: location.origin });
    if (!frame) {
      if (kind === "l") q.set("list", x); else if (ids.length > 1) q.set("playlist", ids.slice(1).join(","));
      makeFrame(`${YTO}/embed/${kind === "l" ? "videoseries" : encodeURIComponent(ids[0])}?${q}`);
    } else {
      const go = () => { tell("setVolume", 100);
        kind === "l" ? tell("loadPlaylist", { list: x, listType: "playlist" }) : ids.length > 1 ? tell("loadPlaylist", ids) : tell("loadVideoById", ids[0]); };
      ready ? go() : watch = go;
    }
    show("yt"); expect();
  }
  // turn the sound down over some time (an iPhone keeps its own volume); then(): when it is down
  function fade(ms, then) {
    clearInterval(fading); const r = run; let v = 100; const step = 100 / Math.max(1, ms / 100);
    fading = setInterval(() => { if (r !== run) return clearInterval(fading);
      v = Math.max(0, v - step); tell("setVolume", Math.round(v)); if (!v) { clearInterval(fading); tell("pauseVideo"); then?.(); } }, 100);
  }

  // ------------------------------------------------------------ Deezer
  let dz = null;
  function stopAudio() { audio.pause(); tracks = []; }
  async function deezer(kind, id) {         // "a": an artist, "b": an album
    if (frame && mode === "yt") { started = false; clearTimeout(wait); tell("pauseVideo"); }
    mode = "dz"; const r = ++run; stopAudio(); clearInterval(fading);
    audio.src = SILENCE; audio.play().catch(() => {});             // in the press itself: from now on this element may play
    dz = dz || box.appendChild(el("div", "dz")); dz.replaceChildren(el("p", "empty", "Asking Deezer…")); show("dz");
    let list = [];
    try { const a = await fetch(`/listen/deezer/${kind === "b" ? "album" : "artist"}/${encodeURIComponent(id)}`); if (a.ok) list = (await a.json()).tracks || []; } catch {}
    if (r !== run) return;
    if (!list.length) return widget(kind, id);
    tracks = list; at = 0;
    dz.replaceChildren(...tracks.map((t, i) => { const b = el("button", "track"); b.type = "button"; b.dataset.i = i;
      b.append(el("span", "ic"), el("span", "tt", t.title), el("span", "dim by", t.artist || "")); return b; }));
    start(0);
  }
  function start(i) {
    at = i; const r = run; audio.src = tracks[i].preview;
    audio.play().then(() => { if (r === run && !started) { started = true; cb("playing"); } }).catch(() => { if (r === run) { mark(); cb("blocked"); } });
    mark();
  }
  function mark() {
    if (!dz) return;
    for (const b of dz.querySelectorAll(".track")) { const on = +b.dataset.i === at; b.classList.toggle("on", on);
      b.querySelector(".ic").textContent = on && !audio.paused ? "❚❚" : "▶"; b.setAttribute("aria-label", `${on && !audio.paused ? "Pause" : "Play"} ${tracks[+b.dataset.i]?.title}`); }
  }
  audio.addEventListener("play", mark); audio.addEventListener("pause", mark);
  audio.addEventListener("ended", () => { if (mode !== "dz" || !tracks.length) return; at + 1 < tracks.length ? start(at + 1) : (mark(), cb("ended")); });
  audio.addEventListener("error", () => { if (mode === "dz" && tracks.length && at + 1 < tracks.length) start(at + 1); });
  // Deezer's own player: for those who are logged in there, and when the extracts can't be had
  function widget(kind, id) {
    mode = "dw"; run++; stopAudio(); if (frame) { clearTimeout(wait); tell("pauseVideo"); }
    dz = dz || box.appendChild(el("div", "dz"));
    const f = el("iframe"); f.title = "Deezer player"; f.allow = "autoplay; encrypted-media; clipboard-write";
    f.src = `https://widget.deezer.com/widget/dark/${kind === "b" ? "album" : "artist"}/${encodeURIComponent(id)}${kind === "b" ? "" : "/top_tracks"}?autoplay=true&radius=true&tracklist=true`;
    dz.replaceChildren(f); show("dz"); cb("widget");
  }

  function show(k) { if (frame) frame.hidden = k !== "yt"; if (dz) { dz.hidden = k !== "dz"; if (k !== "dz") dz.replaceChildren(); } box.hidden = false; }
  function stop() {
    run++; started = false; clearTimeout(wait); clearInterval(fading); stopAudio(); watch = null;
    if (frame) { if (ready) tell("stopVideo"); else { frame.remove(); frame = null; } }      // a frame that never answered goes
    dz?.replaceChildren(); mode = null;
  }
  return {
    mount(node, callback) { box = node; cb = callback;
      box.addEventListener("click", e => { const b = e.target.closest(".track"); if (!b) return; const i = +b.dataset.i;
        i !== at ? start(i) : audio.paused ? audio.play().catch(() => {}) : audio.pause(); }); },
    play(kind, x) { "lyv".includes(kind) ? youtube(kind, x) : deezer(kind, x); },
    widget, stop, fade, get pressed() { return pressed; }, get mode() { return mode; },
  };
})();
