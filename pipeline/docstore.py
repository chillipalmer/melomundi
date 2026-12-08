"""Full source documents: the text the pipeline reads, kept so that any rule can be re-run
in the build without downloading anything again.

A document is a JSON object:
  id        stable id: "wp:<lang>:<pageid>" for a Wikipedia article; later e.g. "book:<slug>"
  source    "wikipedia", "book", "web", …
  lang, title, url
  version   the revision (Wikipedia revid), edition or file hash: a new version replaces the old
  format    "wikitext", "text", …
  license   e.g. "CC BY-SA 4.0"; texts that may not be republished belong in a private store
  text      the full text
  meta      anything else about it (categories, page numbers, …)

Files live under <root>/<source>/<lang>/<bucket>/<key>.json.gz, written deterministically, so
an unchanged document is byte-for-byte the same file and costs nothing in a new snapshot.
Reading looks through several roots in order (this run's downloads first, then the stored
snapshot, then any private store), writing goes to one."""
from __future__ import annotations

import glob
import gzip
import json
import os
import re

SOURCES = {"wp": "wikipedia"}


def _path(root, doc_id):
    prefix, rest = doc_id.split(":", 1)
    parts = rest.split(":")
    key = re.sub(r"[^\w.-]", "_", parts[-1])
    sub = parts[:-1]
    tail = re.sub(r"\D", "", key)
    bucket = tail[-2:].rjust(2, "0") if tail else key[:2].lower()
    return os.path.join(root, prefix, *sub, bucket, key + ".json.gz")


class DocStore:
    def __init__(self, read_roots=(), write_root=None):
        self.write_root = write_root
        self.read_roots = [r for r in ([write_root] if write_root else []) + list(read_roots) if r]
        self.written = 0

    def get(self, doc_id):
        for root in self.read_roots:
            p = _path(root, doc_id)
            if os.path.exists(p):
                with gzip.open(p, "rb") as fh:
                    return json.loads(fh.read())
        return None

    def put(self, doc):
        if not self.write_root:
            raise RuntimeError("this document store is read-only")
        p = _path(self.write_root, doc["id"])
        os.makedirs(os.path.dirname(p), exist_ok=True)
        raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        with open(p + ".tmp", "wb") as fh:
            with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
                gz.write(raw)
        os.replace(p + ".tmp", p)
        self.written += 1
        return doc

    def ids(self, prefix=""):
        """Every document id in the store (all roots), optionally under a prefix such as "wp:pt"."""
        out = set()
        for root in self.read_roots:
            for p in glob.glob(os.path.join(root, "**", "*.json.gz"), recursive=True):
                with gzip.open(p, "rb") as fh:
                    i = json.loads(fh.read())["id"]
                if i.startswith(prefix):
                    out.add(i)
        return sorted(out)


def roots_from(dirs):
    """The docs/ folders inside the given harvest folders (and their sub-folders, as downloaded
    artifacts arrive one folder per job), earliest first; plus PRIVATE_DOCS if set."""
    out = []
    for d in dirs:
        if not d:
            continue
        for cand in [os.path.join(d, "docs")] + sorted(glob.glob(os.path.join(d, "*", "docs"))):
            if os.path.isdir(cand):
                out.append(cand)
    if os.environ.get("PRIVATE_DOCS"):
        out.append(os.environ["PRIVATE_DOCS"])
    return out
