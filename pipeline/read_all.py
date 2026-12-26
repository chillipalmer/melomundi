"""Read the queue batch after batch in one run, while Wikidata matching and the site update run alongside.

    python pipeline/read_all.py [batch size, default 30] [max batches, default 99]

Each batch: download and pin the articles (read_prepare.py), store them on branch articles, have Claude
read them (claude -p, on the Claude plan token), keep and commit the readings. After each commit,
pipeline/publish.sh (identify, build, publish, deploy) starts in the background unless one is already
running; one more runs at the end. Stops when the queue is empty, when a batch reads nothing (a usage
limit), when the plan's 7-day usage reaches reading/usage_cap (0-1, read again from the branch after every
batch; usage that can't be read also stops the run), or when reading/stop is on the branch (pushed by hand
to stop the run after the current batch).
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAILED = []
BRANCH = os.environ.get("READ_BRANCH", "pilot/llm-readings")
PROMPT = """Read reading/INSTRUCTIONS.md and follow it exactly for every file in reading/in/.
For each reading/in/<name>.txt write reading/out/<name>.jsonl. Read every sentence of every
file with the Read tool, in chunks of about 200 lines; never use scripts or keyword searches
to find facts. You may hand files to subagents (Task tool) to read several articles at once;
give each one the instructions file and its file names. When all files are done, check each
output parses as JSON lines with python3 and stop."""
TOOLS = "Read,Write,Edit,Glob,Task,Bash(python3:*),Bash(ls:*),Bash(mkdir:*),Bash(wc:*),Bash(cat:*)"


def sh(cmd, cwd=ROOT, check=True):
    print("$", cmd, flush=True)
    return subprocess.run(cmd, shell=True, cwd=cwd, check=check, text=True)


def git(*a, cwd=ROOT):
    auth = subprocess.run(["git", "config", "--get", "http.https://github.com/.extraheader"], cwd=ROOT,
                          capture_output=True, text=True).stdout.strip()
    return subprocess.run(["git", "-c", f"http.extraheader={auth}", *a], cwd=cwd, text=True)


def stop_requested():
    git("fetch", "-q", "origin", BRANCH)
    return subprocess.run(["git", "cat-file", "-e", f"FETCH_HEAD:reading/stop"], cwd=ROOT,
                          capture_output=True).returncode == 0


def usage_cap():
    """The cap on the branch now, so it can be changed while a run is going; None if there is none."""
    git("fetch", "-q", "origin", BRANCH)
    r = subprocess.run(["git", "show", "FETCH_HEAD:reading/usage_cap"], cwd=ROOT, capture_output=True, text=True)
    return float(r.stdout.split()[0]) if r.returncode == 0 and r.stdout.strip() else None


def over_cap(log):
    """Whether the plan usage reported in Claude's log has reached the cap."""
    week, hours, status = subprocess.run([sys.executable, os.path.join(ROOT, "pipeline", "usage.py"), log],
                                         capture_output=True, text=True, check=True).stdout.split()
    cap = usage_cap()
    print(f"plan usage: 7-day {week}, 5-hour {hours}, {status}; cap {cap}", flush=True)
    return cap is not None and (float(week) < 0 or float(week) >= cap or status == "rejected")


def keep():
    """Readings that parse go to curation/core_claude; articles not read go back in the queue."""
    rp = os.path.join(ROOT, "curation", "core_claude", "revisions.json")
    rev = json.load(open(rp, encoding="utf-8"))
    kept = 0
    for src in glob.glob(os.path.join(ROOT, "reading", "in", "*.txt")):
        name = os.path.basename(src)[:-4]
        out = os.path.join(ROOT, "reading", "out", name + ".jsonl")
        try:
            rows = [json.loads(l) for l in open(out, encoding="utf-8") if l.strip()]
            assert all(isinstance(r.get("n"), int) and r.get("kind") in ("place", "person") for r in rows)
        except Exception as e:
            print(f"  {name}: not read ({e.__class__.__name__}); back in the queue", flush=True)
            rev.pop(name, None)
            continue
        shutil.copy(out, os.path.join(ROOT, "curation", "core_claude", name + ".jsonl"))
        kept += 1
    tmp = rp + ".tmp"
    json.dump(rev, open(tmp, "w", encoding="utf-8"), indent=0, sort_keys=True)
    os.replace(tmp, rp)
    return kept


def main(size=30, most=99):
    publisher = None
    pending = False
    for b in range(1, most + 1):
        if stop_requested():
            print("reading/stop is on the branch: stopping", flush=True)
            break
        shutil.rmtree(os.path.join(ROOT, "reading", "in"), ignore_errors=True)
        shutil.rmtree(os.path.join(ROOT, "reading", "out"), ignore_errors=True)
        os.makedirs(os.path.join(ROOT, "reading", "out"))
        sh(f"python pipeline/read_prepare.py {size}")
        files = glob.glob(os.path.join(ROOT, "reading", "in", "*.txt"))
        if not files:
            print("the queue is empty", flush=True)
            break
        docs = os.path.join(ROOT, "output", "core_docs")
        sh("git add -A && (git commit -qm 'Articles for the next reading batch' || true)", cwd=docs)
        git("push", "-q", "origin", "HEAD:articles", cwd=docs)
        t = time.time()
        log = os.path.join(ROOT, "output", "read_run.jsonl")
        sh(f'claude -p "$(cat <<\'EOF\'\n{PROMPT}\nEOF\n)" --model sonnet --max-turns 600 --allowedTools "{TOOLS}" '
           f'--output-format stream-json --verbose > "{log}"', check=False)
        kept = keep()
        print(f"batch {b}: {kept} of {len(files)} articles read in {int(time.time() - t)} s", flush=True)
        sh("git add curation/core_claude && (git commit -qm 'Readings: next batch' || true)")
        for _ in range(3):
            if git("pull", "-q", "--rebase", "origin", BRANCH).returncode == 0 and \
                    git("push", "-q", "origin", f"HEAD:{BRANCH}").returncode == 0:
                break
            time.sleep(10)
        if publisher and publisher.poll() not in (None, 0):
            FAILED.append(publisher.returncode)
        if publisher and publisher.poll() is None:
            pending = True                       # one is running: another follows it
        else:
            publisher = subprocess.Popen(["bash", "pipeline/publish.sh"], cwd=ROOT)
            pending = False
        if kept == 0:
            print("nothing read in this batch (usage limit?): stopping", flush=True)
            break
        if over_cap(log):
            print("the usage cap is reached, or usage can't be read: stopping", flush=True)
            break
    if publisher and publisher.wait():
        FAILED.append(publisher.returncode)
    if pending or not publisher:
        FAILED.append(subprocess.run(["bash", "pipeline/publish.sh"], cwd=ROOT).returncode)
    # Claude's check of a finished stage, its Wrong marks reviewed — only on a fresh build of the stage
    if not (FAILED and FAILED[-1]) and check_stages():
        FAILED.append(subprocess.run(["bash", "pipeline/publish.sh"], cwd=ROOT).returncode)
    if any(FAILED):                              # the readings are kept; the run shows red so it is seen
        raise SystemExit(f"site update failed {sum(1 for x in FAILED if x)} time(s): see the log above")


def check_stages():
    """Every stage of the queue read to the end and not yet checked: Claude checks it (auto_check.py),
    reviews the facts it finds wrong (review_wrong.py), and the marks and the report are committed."""
    q = json.load(open(os.path.join(ROOT, "curation", "reading_queue.json"), encoding="utf-8"))["queue"]
    rev = json.load(open(os.path.join(ROOT, "curation", "core_claude", "revisions.json"), encoding="utf-8"))
    skp = os.path.join(ROOT, "curation", "core_claude", "skipped.json")
    skipped = json.load(open(skp, encoding="utf-8")) if os.path.exists(skp) else {}
    stages = {}
    for m in q:
        if m.get("stage"):
            done = m["qid"] in skipped or all(f"{m['qid']}_{l}" in rev for l in m["langs"])
            n, k = stages.get(m["stage"], (0, 0))
            stages[m["stage"]] = (n + 1, k + done)
    # a stage is finished when 97% of it is read: a few articles the reader keeps failing on stay behind
    # from full_check_from on, a stage gets Claude's full check instead (curation/stages.json, db_sweep.py)
    full = json.load(open(os.path.join(ROOT, "curation", "stages.json"), encoding="utf-8"))["full_check_from"]
    todo = [s for s, (n, k) in sorted(stages.items()) if k >= 0.97 * n and s < full and
            not os.path.exists(os.path.join(ROOT, "reports", f"stage-{s}-check.md"))]
    if not todo:
        return False
    git("fetch", "-q", "origin", "identified")
    for s in todo:
        print(f"== Claude checks stage {s}", flush=True)
        sh(f"python pipeline/auto_check.py run {s}", check=False)
    sh("python pipeline/review_wrong.py prepare", check=False)
    if os.listdir(os.path.join(ROOT, "reading", "review", "in")) if os.path.isdir(os.path.join(ROOT, "reading", "review", "in")) else []:
        sh('claude -p "Read reading/REVIEW.md and follow it exactly for every file in reading/review/in/. Write one '
           'reading/review/out/<n>.json for each. When all are done, check each output parses as JSON with python3 '
           'and stop." --model sonnet --max-turns 300 --allowedTools "Read,Write,Glob,Bash(python3:*),Bash(python:*),Bash(ls:*)"', check=False)
        sh("python pipeline/review_wrong.py apply", check=False)
    sh("git add curation/artists curation/core_claude/checked.json curation/core_claude/reviews.json "
       "curation/corrections.json reports && (git commit -qm \"Claude's check of stage " + ", ".join(map(str, todo)) +
       "\" || true)")
    for _ in range(5):
        if git("pull", "-q", "--rebase", "origin", BRANCH).returncode == 0 and \
                git("push", "-q", "origin", f"HEAD:{BRANCH}").returncode == 0:
            break
        time.sleep(10)
    return True


if __name__ == "__main__":
    main(*(int(x) for x in sys.argv[1:3]))
