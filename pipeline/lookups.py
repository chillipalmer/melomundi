"""Wikidata lookups (output/core_identify_cache.json) kept on the branch lookups, so that no run starts
without the ones before it (the Actions cache did not always hand over the newest).

  python pipeline/lookups.py get    the branch's copy, merged into the local file (each keeps what it has)
  python pipeline/lookups.py put    the local file (and a stopped site update's copy) to the branch
"""
import gzip
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "output", "core_identify_cache.json")
SIDE = CACHE.replace(".json", ".publish.json")


def git(*a, **k):
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, **k)


def load(p):
    try:
        return json.load(open(p, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict):
            a.setdefault(k, {})
            for x, y in v.items():
                a[k].setdefault(x, y)
        else:
            a.setdefault(k, v)
    return a


def size(c):
    return sum(len(v) for v in c.values() if isinstance(v, dict))


def get():
    git("fetch", "-q", "origin", "lookups")
    raw = git("show", "origin/lookups:cache.json.gz").stdout
    local = load(CACHE)
    if raw:
        merge(local, json.loads(gzip.decompress(raw)))
    merge(local, load(SIDE))
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    json.dump(local, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"lookups: {size(local)} entries", flush=True)


def put():
    c = merge(load(CACHE), load(SIDE))
    if not c:
        return
    tmp = tempfile.mktemp(suffix=".gz")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(c, f, ensure_ascii=False)
    blob = git("hash-object", "-w", tmp, text=True).stdout.strip()
    tree = git("mktree", input=f"100644 blob {blob}\tcache.json.gz\n", text=True).stdout.strip()
    env = dict(os.environ, GIT_AUTHOR_NAME="chillipalmer", GIT_AUTHOR_EMAIL="chillipalmer@users.noreply.github.com",
               GIT_COMMITTER_NAME="chillipalmer", GIT_COMMITTER_EMAIL="chillipalmer@users.noreply.github.com")
    commit = subprocess.run(["git", "commit-tree", tree, "-m", f"Wikidata lookups ({size(c)} entries)"], cwd=ROOT,
                            capture_output=True, text=True, env=env).stdout.strip()
    r = git("push", "-qf", "origin", f"{commit}:refs/heads/lookups", text=True)   # one commit, replaced each time
    print(f"lookups kept on branch lookups: {size(c)} entries" if r.returncode == 0 else r.stderr, flush=True)
    os.remove(tmp)

if __name__ == "__main__":
    {"get": get, "put": put}[sys.argv[1]]()
