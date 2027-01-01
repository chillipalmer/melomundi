// Melomundi on Cloudflare: serves the app (static assets) and the developer API.
//
//   GET  /api/me     who is logged in (through Cloudflare Access), or 401
//   GET  /api/login  Access sends you through its login first; then back to the app
//   POST /api/edit   {edits: [...]} -> appended to curation files in the GitHub repo
//   GET  /listen/deezer/artist/123, /listen/deezer/album/123   the 30-second extracts Deezer's public API gives
//                    (it can't be asked from the page itself); open to everyone, like the app
//
// Settings (Workers & Pages -> melomundi -> Settings -> Variables and secrets):
//   GITHUB_TOKEN        secret: fine-grained token for the repo, Contents read and write
//   ACCESS_TEAM_DOMAIN  e.g. "yourteam.cloudflareaccess.com"
//   ACCESS_AUD          optional: the Application Audience (AUD) tag of the Access application; when set,
//                       only logins for that application are accepted (useful with several applications)
//   ALLOWED_EMAILS      comma-separated emails allowed to edit
//   GITHUB_REPO         optional, default "chillipalmer/melomundi"
//   GITHUB_BRANCH       optional, default "main"
// Every /api request is checked here against the Access token, so a mistake in the Access
// setup cannot open the API: without a valid token for an allowed email, nothing is written.

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const dz = url.pathname.match(/^\/listen\/deezer\/(artist|album)\/(\d{1,12})$/);
    if (dz) return request.method === "GET" ? extracts(dz[1], dz[2]) : json({ error: "not allowed" }, 405);
    if (!url.pathname.startsWith("/api/")) return secure(await env.ASSETS.fetch(request));
    try {
      const { email: who, reason } = await identity(request, env);
      if (url.pathname === "/api/login") {
        if (who) return Response.redirect(new URL("/#developer", url).toString(), 302);
        return new Response(`Not logged in for editing: ${reason}`, { status: 401, headers: { "content-type": "text/plain; charset=utf-8" } });
      }
      if (!who) return json({ error: "not logged in", reason }, 401);
      if (url.pathname === "/api/me") return json({ email: who });
      if (url.pathname === "/api/edit" && request.method === "POST") {
        if (request.headers.get("Origin") !== url.origin) return json({ error: "wrong origin" }, 403);
        return json(await saveEdits(await request.json(), who, env));
      }
      return json({ error: "not found" }, 404);
    } catch (e) {
      return json({ error: String(e.message || e) }, 500);
    }
  },
};

async function extracts(kind, id) {
  try {
    const r = await fetch(`https://api.deezer.com/${kind}/${id}/${kind === "artist" ? "top?limit=15" : "tracks?limit=30"}`, { signal: AbortSignal.timeout(6000) });
    const d = await r.json();
    const tracks = (d.data || []).filter(t => /^https:\/\/[\w.-]+\.dzcdn\.net\//.test(t.preview || "")).slice(0, 15)
      .map(t => ({ title: String(t.title), artist: String(t.artist?.name || ""), preview: t.preview }));
    return new Response(JSON.stringify({ tracks }), { headers: { "content-type": "application/json", "cache-control": "private, max-age=120" } });   // the addresses of the extracts expire
  } catch { return json({ tracks: [] }, 502); }
}

// the page may run only its own scripts; it may reach only the map tiles, Wikidata's search
// and, in a frame, the Deezer and YouTube players; sound only from Deezer's extracts (data: a moment of silence)
const CSP = "default-src 'self'; script-src 'self'; worker-src 'self' blob:; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; " +
  "font-src https://fonts.gstatic.com; img-src 'self' data: blob: https://commons.wikimedia.org https://upload.wikimedia.org; " +
  "connect-src 'self' https://tiles.openfreemap.org https://www.wikidata.org; media-src data: https://*.dzcdn.net; frame-src https://widget.deezer.com https://www.youtube-nocookie.com; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'";
function secure(res) {
  const r = new Response(res.body, res);
  r.headers.set("Content-Security-Policy", CSP);
  r.headers.set("X-Content-Type-Options", "nosniff");
  r.headers.set("Referrer-Policy", "strict-origin-when-cross-origin");
  return r;
}

const json = (x, status = 200) => new Response(JSON.stringify(x), { status, headers: { "content-type": "application/json", "cache-control": "no-store" } });

// ---------------------------------------------------------------- Cloudflare Access
let JWKS = null, JWKS_AT = 0;
const b64url = s => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), c => c.charCodeAt(0));

// {email} when the request carries a valid Access token for an allowed email, else {reason}
async function identity(request, env) {
  const team = String(env.ACCESS_TEAM_DOMAIN || "").trim().replace(/^https?:\/\//, "").replace(/\/.*$/, "");
  const audTag = String(env.ACCESS_AUD || "").trim();
  const missing = [["ACCESS_TEAM_DOMAIN", team], ["ALLOWED_EMAILS", env.ALLOWED_EMAILS], ["GITHUB_TOKEN", env.GITHUB_TOKEN]]
    .filter(([, v]) => !v).map(([k]) => k);
  if (missing.length) return { reason: `the Worker setting${missing.length > 1 ? "s" : ""} ${missing.join(", ")} ${missing.length > 1 ? "are" : "is"} missing` };
  const cookie = (request.headers.get("Cookie") || "").match(/(?:^|;\s*)CF_Authorization=([^;]+)/);
  const token = request.headers.get("Cf-Access-Jwt-Assertion") || (cookie && cookie[1]);
  if (!token) return { reason: "no Cloudflare Access login reached the Worker (is Access turned on for it?)" };
  const [h, p, sig] = token.split(".");
  if (!sig) return { reason: "the Access token is malformed" };
  const header = JSON.parse(new TextDecoder().decode(b64url(h)));
  const claims = JSON.parse(new TextDecoder().decode(b64url(p)));
  if (header.alg !== "RS256") return { reason: "the Access token is not RS256" };
  if (claims.iss !== `https://${team}`) return { reason: `the login comes from ${claims.iss}, but ACCESS_TEAM_DOMAIN is ${team}` };
  const aud = [].concat(claims.aud || []);
  if (audTag && !aud.includes(audTag)) return { reason: `ACCESS_AUD does not match this Access application (its tag starts ${String(aud[0] || "").slice(0, 8)}…)` };
  if (Date.now() - JWKS_AT > 3600e3 || !JWKS) {
    const r = await fetch(`https://${team}/cdn-cgi/access/certs`);
    if (!r.ok) return { reason: `could not read the signing keys from ${team} (${r.status})` };
    JWKS = (await r.json()).keys; JWKS_AT = Date.now();
  }
  const jwk = JWKS.find(k => k.kid === header.kid);
  if (!jwk) return { reason: "the Access token was signed with an unknown key" };
  const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
  const ok = await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, b64url(sig), new TextEncoder().encode(`${h}.${p}`));
  if (!ok) return { reason: "the Access token's signature is not valid" };
  if (claims.exp * 1000 < Date.now()) return { reason: "the login has expired; reload the page" };
  const allowed = String(env.ALLOWED_EMAILS).split(",").map(s => s.trim().toLowerCase());
  const email = String(claims.email || "").toLowerCase();
  if (!email) return { reason: "the login carries no email address" };
  return allowed.includes(email) ? { email } : { reason: `${email} is not in ALLOWED_EMAILS` };
}

// ---------------------------------------------------------------- GitHub
const ID = /^(wd:Q\d+|mm:[a-z0-9-]+)$/;
const BLOCK = /^\[\[(fact|reject|connection|reject_connection)\]\]$/;

function checkToml(text) {
  // only whole [[fact]] / [[reject]] / [[connection]] / [[reject_connection]] blocks of key = value lines
  if (text.length > 4000) throw new Error("edit too long");
  for (const line of text.split("\n")) {
    const l = line.trim();
    if (!l || l.startsWith("#") || BLOCK.test(l) || /^[a-z_]+ = /.test(l)) continue;
    throw new Error(`unexpected line: ${l.slice(0, 60)}`);
  }
  if (!/^\s*\[\[/.test(text)) throw new Error("an edit must start with a [[block]]");
}

async function saveEdits(body, who, env) {
  const repo = env.GITHUB_REPO || "chillipalmer/melomundi", branch = env.GITHUB_BRANCH || "main";
  const gh = async (path, opt = {}) => {
    const r = await fetch(`https://api.github.com/repos/${repo}/${path}`, { ...opt, headers: {
      Accept: "application/vnd.github+json", Authorization: `Bearer ${env.GITHUB_TOKEN}`, "User-Agent": "melomundi-worker",
      "X-GitHub-Api-Version": "2022-11-28", ...(opt.headers || {}) } });
    if (r.status === 404) return null;
    if (!r.ok) throw new Error(`GitHub ${r.status}: ${((await r.json().catch(() => ({}))).message || "").slice(0, 120)}`);
    return r.json();
  };
  const edits = Array.isArray(body.edits) ? body.edits.slice(0, 50) : [];
  const groups = new Map();
  for (const e of edits) {
    const k = e.note ? "notes" : `${e.genre ? "g" : e.org ? "o" : "a"}:${e.id}`;
    (groups.get(k) || groups.set(k, []).get(k)).push(e);
  }
  const dirs = {}, saved = [], failed = [];
  for (const [k, es] of groups) {
    try {
      let path, head, gkey = null;
      if (k === "notes") {
        path = "curation/app_notes.md";
        head = "# Notes made in the Melomundi app\n\nFor a later editing session; the build does not read this file.\n\n";
        for (const e of es) if (typeof e.text !== "string" || e.text.length > 2000 || !e.text.startsWith("- ")) throw new Error("bad note");
      } else if (k.startsWith("g:")) {
        // a genre's facts live in curation/genres.toml as [[<key>.fact]] / [[<key>.reject]]
        const gk = es[0].id.slice(3);
        if (!es[0].id.startsWith("mm:") || !/^[a-z0-9-]+$/.test(gk)) throw new Error(`cannot edit ${es[0].id}`);
        for (const e of es) {
          checkToml(e.toml);
          if (/^\s*\[\[(connection|reject_connection)\]\]/m.test(e.toml)) throw new Error("genres have no connections");
          e.toml = e.toml.replace(/^(\s*)\[\[(fact|reject)\]\]/gm, `$1[[${gk}.$2]]`);
        }
        path = "curation/genres.toml"; head = null; gkey = gk;
      } else {
        const id = es[0].id, isOrg = k.startsWith("o:"), dir = isOrg ? "curation/organisations" : "curation/artists";
        if (!ID.test(id)) throw new Error(`cannot edit ${id}`);
        for (const e of es) checkToml(e.toml);
        dirs[dir] = dirs[dir] || await gh(`contents/${dir}?ref=${branch}`) || [];
        const tail = `--${id.slice(3)}.toml`;
        const hit = dirs[dir].find(f => f.name.endsWith(tail));
        const slug = String(es[0].name || "item").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase()
          .replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "item";
        path = hit ? hit.path : `${dir}/${slug}${tail}`;
        head = `# ${String(es[0].name || id).replace(/\n/g, " ")}\n${isOrg ? "organisation" : "artist"} = ${JSON.stringify(id)}\n`;
      }
      const cur = await gh(`contents/${path}?ref=${branch}`);
      if (!cur && head === null) throw new Error(`${path} not found`);
      const old = cur ? new TextDecoder().decode(Uint8Array.from(atob(cur.content.replace(/\n/g, "")), c => c.charCodeAt(0))) : head;
      if (gkey && !new RegExp(`(^|\\n)\\[${gkey}\\]\\s*\\n`).test(old)) throw new Error(`genre ${gkey} is not in genres.toml`);
      const text = old.replace(/\n*$/, "\n") + es.map(e => e.note ? e.text : e.toml).join("");
      const bytes = new TextEncoder().encode(text);
      let bin = ""; for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      const summary = es.length === 1 ? es[0].summary : `${es.length} edits for ${es[0].name || "notes"}`;
      await gh(`contents/${path}`, { method: "PUT", body: JSON.stringify({
        message: `App edit: ${String(summary).slice(0, 120)}\n\nMade in the Melomundi app by ${who}.`,
        content: btoa(bin), branch, ...(cur ? { sha: cur.sha } : {}) }) });
      saved.push(...es.map(e => e.key));
    } catch (err) {
      failed.push({ keys: es.map(e => e.key), error: err.message });
    }
  }
  return { saved, failed };
}
