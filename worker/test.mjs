// Offline test of the Worker: Access token checks and edits to GitHub (fetch is mocked).  node worker/test.mjs
import worker from "./src/index.js";
const { subtle } = crypto;
const kp = await subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1,0,1]), hash: "SHA-256" }, true, ["sign","verify"]);
const jwk = { ...(await subtle.exportKey("jwk", kp.publicKey)), kid: "k1", alg: "RS256" };
const b64u = b => Buffer.from(b).toString("base64url");
async function jwt(claims, key = kp.privateKey) {
  const h = b64u(JSON.stringify({ alg: "RS256", kid: "k1" })), p = b64u(JSON.stringify(claims));
  const s = await subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(`${h}.${p}`));
  return `${h}.${p}.${b64u(new Uint8Array(s))}`;
}
const env = { ACCESS_TEAM_DOMAIN: "https://team.cloudflareaccess.com/", ACCESS_AUD: "aud1", ALLOWED_EMAILS: "noah@example.com", GITHUB_TOKEN: "x",
  ASSETS: { fetch: () => new Response("asset") } };
const files = { "curation/artists/pixinguinha--Q281086.toml": '# Pixinguinha\nartist = "wd:Q281086"\n',
  "curation/genres.toml": '[afrobeat]\nname = "Afrobeat"\n' };
const puts = [];
globalThis.fetch = async (url, opt = {}) => {
  url = String(url);
  if (url.endsWith("/cdn-cgi/access/certs")) return new Response(JSON.stringify({ keys: [jwk] }));
  if (url.startsWith("https://api.deezer.com/")) return new Response(JSON.stringify({ data: [{ title: "A", artist: { name: "B" }, preview: "https://cdnt-preview.dzcdn.net/x.mp3" }, { title: "C", preview: "" }, { title: "D", preview: "https://evil.example/x.mp3" }] }));
  const m = url.match(/contents\/(.*?)(\?|$)/);
  if (opt.method === "PUT") { puts.push([m[1], JSON.parse(opt.body)]); return new Response("{}"); }
  if (m[1] === "curation/artists") return new Response(JSON.stringify(Object.keys(files).map(p => ({ name: p.split("/").pop(), path: p }))));
  if (files[m[1]]) return new Response(JSON.stringify({ content: Buffer.from(files[m[1]]).toString("base64"), sha: "s1" }));
  return new Response("", { status: 404 });
};
const now = Math.floor(Date.now() / 1000);
const good = await jwt({ aud: ["aud1"], iss: "https://team.cloudflareaccess.com", exp: now + 3600, email: "Noah@example.com" });
const other = await jwt({ aud: ["aud1"], iss: "https://team.cloudflareaccess.com", exp: now + 3600, email: "eve@example.com" });
const wrongAud = await jwt({ aud: ["zzz"], iss: "https://team.cloudflareaccess.com", exp: now + 3600, email: "noah@example.com" });
const expired = await jwt({ aud: ["aud1"], iss: "https://team.cloudflareaccess.com", exp: now - 10, email: "noah@example.com" });
const evilKey = (await subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1,0,1]), hash: "SHA-256" }, true, ["sign","verify"])).privateKey;
const forged = await jwt({ aud: ["aud1"], iss: "https://team.cloudflareaccess.com", exp: now + 3600, email: "noah@example.com" }, evilKey);
const req = (path, tok, init = {}) => new Request("https://mm.example.workers.dev" + path, { ...init, headers: { ...(tok ? { Cookie: `CF_Authorization=${tok}` } : {}), ...(init.headers || {}) } });
for (const [n, t] of [["none", null], ["good", good], ["other email", other], ["wrong aud", wrongAud], ["expired", expired], ["forged", forged]])
  console.log(n, (await worker.fetch(req("/api/me", t), env)).status);
const edits = [
  { key: "a", id: "wd:Q281086", name: "Pixinguinha", toml: '\n[[fact]]\nrole = "lived"\nplace = "wd:Q1751889"   # Catumbi\nsources = [{ ref = "melomundi-review", locator = "app" }]\n', summary: "add" },
  { key: "b", id: "wd:Q999", name: "New Person", toml: '\n[[reject]]\nrole = "born"\ndate = "1900"\nreason = "no"\n', summary: "rej" },
  { key: "c", id: "../../etc", name: "x", toml: '\n[[fact]]\nrole = "born"\n', summary: "bad id" },
  { key: "d", id: "wd:Q5", name: "y", toml: '\n[[fact]]\n[ids]\n', summary: "bad toml" },
  { key: "e", note: true, id: "mm:samba", text: "- 2026-12-11 · Samba: check origins\n", summary: "note" },
  { key: "f", genre: true, id: "mm:afrobeat", name: "Afrobeat", toml: '\n[[reject]]\nrole = "originated"\nplace = "wd:Q117"\nexact = true\nreason = "no"\n', summary: "genre rej" },
  { key: "g", genre: true, id: "mm:nosuch", name: "x", toml: '\n[[reject]]\nrole = "originated"\ndate = "1900"\nreason = "no"\n', summary: "unknown genre" },
];
const r = await worker.fetch(req("/api/edit", good, { method: "POST", body: JSON.stringify({ edits }), headers: { Origin: "https://mm.example.workers.dev" } }), env);
console.log(r.status, await r.text());
const noAud = { ...env, ACCESS_AUD: "" };
console.log("no ACCESS_AUD: good", (await worker.fetch(req("/api/me", good), noAud)).status, "wrong aud", (await worker.fetch(req("/api/me", wrongAud), noAud)).status,
  "other email", (await worker.fetch(req("/api/me", other), noAud)).status, "forged", (await worker.fetch(req("/api/me", forged), noAud)).status);
const r2 = await worker.fetch(req("/api/edit", good, { method: "POST", body: JSON.stringify({ edits }), headers: { Origin: "https://evil.example" } }), env);
console.log("cross-origin", r2.status);
for (const [p, b] of puts) console.log("PUT", p, b.sha || "(new)", JSON.stringify(Buffer.from(b.content, "base64").toString()).slice(0, 160));

const dz = await worker.fetch(req("/listen/deezer/artist/27"), env); console.log("deezer", dz.status, JSON.stringify(await dz.json()),
  "| bad id", await (await worker.fetch(req("/listen/deezer/artist/27/../x"), env)).text(), "| post", (await worker.fetch(req("/listen/deezer/album/1", null, { method: "POST" }), env)).status);
