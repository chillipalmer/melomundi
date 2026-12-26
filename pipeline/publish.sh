#!/usr/bin/env bash
# Identify every reading so far in Wikidata, build the database and the web app's data, keep them on
# branches identified and site-data, and deploy the site (when the Cloudflare secrets are present).
# Run from the repository root of a checkout of the readings (reading workflow, pipeline/read_all.py);
# it works on a snapshot of that commit, so readings arriving meanwhile wait for the next run.
set -euo pipefail
WS="$(pwd)"
AUTH="$(git config --get http.https://github.com/.extraheader || true)"
G() { git -c http.extraheader="$AUTH" "$@"; }
SNAP="$(mktemp -d)"
git worktree add -q --detach "$SNAP/w" HEAD
mkdir -p "$SNAP/w/output"
ln -s "$WS/output/core_docs" "$SNAP/w/output/core_docs"
[ -f "$WS/output/core_identify_cache.json" ] && cp "$WS/output/core_identify_cache.json" "$SNAP/w/output/"
cd "$SNAP/w"
echo "== identify $(git log -1 --format=%h) at $(date -u +%H:%M)"
# lookups so far, copied out every two minutes: a run stopped mid-matching keeps them (read.yml saves both files)
( while sleep 120; do cp -f output/core_identify_cache.json "$WS/output/core_identify_cache.publish.json" 2>/dev/null; done ) &
COPIER=$!
python -u pipeline/core_claude.py 2>&1 | grep --line-buffered -E "^  [0-9]+/[0-9]+$|Searching|names done|not musicians|facts from|busy|identified|Traceback|Error" | sed -u 's/^/   /'
kill $COPIER 2>/dev/null || true
cp output/core_identify_cache.json "$WS/output/core_identify_cache.json"     # lookups kept for the next run
rm -f "$WS/output/core_identify_cache.publish.json"
python pipeline/build_v2.py output/build
python pipeline/export_app.py output/build/melomundi.sqlite output/build/app-data

R="$SNAP/res"; mkdir -p "$R"; cd "$R"
git init -q && git remote add origin "$(git -C "$WS" remote get-url origin)"
git config user.name "chillipalmer"; git config user.email "chillipalmer@users.noreply.github.com"
G fetch -q --depth 1 origin identified && git checkout -q FETCH_HEAD || git checkout -q --orphan identified
for f in core_identified.json core_dropped.jsonl core_facts.jsonl; do gzip -9 -c "$SNAP/w/output/$f" > "$f.gz"; done
gzip -9 -c "$SNAP/w/output/build/melomundi.sqlite" > melomundi.sqlite.gz
rm -rf app-data && cp -r "$SNAP/w/output/build/app-data" app-data
# flag checks: facts no check has seen that look suspicious (a list to look at: it never holds up the site)
if [ -f flags.json ]; then cp flags.json "$SNAP/w/output/build/flags-before.json"; fi
(cd "$SNAP/w" && python pipeline/db_sweep.py flags output/build) || echo "== flag checks failed"
for f in flags.md flags.json; do if [ -f "$SNAP/w/output/build/$f" ]; then cp "$SNAP/w/output/build/$f" .; fi; done
git add -A && { git commit -qm "Identified facts ($(date -u "+%F %H:%M"))" && G push -q origin HEAD:identified; } || true

git checkout -q --orphan site-data-tmp
git rm -rfq --cached . 2>/dev/null || true
find . -mindepth 1 -maxdepth 1 ! -name .git ! -name app-data -exec rm -rf {} +
git add -A && git commit -qm "Web app data (readings, $(date -u "+%F %H:%M"))" && G push -qf origin HEAD:site-data

if [ -n "${CLOUDFLARE_API_TOKEN:-}" ]; then                    # deploy: the app from main, this data
  cd "$SNAP"; G fetch -q --depth 1 origin main 2>/dev/null || true
  git -C "$WS" worktree add -q --detach "$SNAP/site" origin/main 2>/dev/null || {
    G -C "$WS" fetch -q --depth 1 origin main && git -C "$WS" worktree add -q --detach "$SNAP/site" FETCH_HEAD; }
  mkdir -p "$SNAP/site/app/data" && cp -r "$SNAP/w/output/build/app-data/." "$SNAP/site/app/data/"
  (cd "$SNAP/site/worker" && npx --yes wrangler@4 deploy >/dev/null 2>&1 && echo "== site deployed") || echo "== site deploy failed"
fi
cd "$WS"; git worktree remove --force "$SNAP/w" 2>/dev/null || true; git worktree remove --force "$SNAP/site" 2>/dev/null || true
echo "== published at $(date -u +%H:%M)"
