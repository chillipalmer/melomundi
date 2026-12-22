"""Turn the books in a private texts folder into numbered sentences for Claude to read.

Layout of the texts folder (the private repository chillipalmer/melomundi-texts, never this public one):
  books/<slug>/book.epub  (or book.txt; .azw3/.azw/.mobi are unpacked to epub; removed once split: only the sentences are kept)
  books/<slug>/meta.json   {"title", "author", "year", "lang", "subject": "Q…" for a biography, else null}
Writes, in the same folder:
  books/<slug>/sentences.jsonl   {"n", "chapter", "text"} for every sentence
  reading/in/<slug>__<part>.txt   about 500 numbered sentences each, for parts not read yet
Usage: python pipeline/book_prepare.py <texts folder>
"""
import html.parser
import json
import os
import posixpath
import re
import sys
import unicodedata
import zipfile

PART = 500
BLOCK = {"p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "blockquote", "section", "td"}


class Text(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.skip, self.heading, self.h = [], 0, None, False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        if tag in BLOCK:
            self.out.append("\n")
        if tag in ("h1", "h2", "h3") and self.heading is None:
            self.h = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip -= 1
        if tag in BLOCK:
            self.out.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.h = False

    def handle_data(self, data):
        if self.skip:
            return
        self.out.append(data)
        if self.h:
            self.heading = ((self.heading or "") + data).strip() or None


def epub_chapters(path):
    """(chapter title, text) in reading order."""
    z = zipfile.ZipFile(path)
    container = z.read("META-INF/container.xml").decode("utf-8", "replace")
    opf = re.search(r'full-path="([^"]+)"', container).group(1)
    base = posixpath.dirname(opf)
    o = z.read(opf).decode("utf-8", "replace")
    manifest = {m.group(1): m.group(2) for m in
                re.finditer(r'<item\b[^>]*\bid="([^"]+)"[^>]*\bhref="([^"]+)"', o)}
    manifest.update({m.group(2): m.group(1) for m in
                     re.finditer(r'<item\b[^>]*\bhref="([^"]+)"[^>]*\bid="([^"]+)"', o)})
    out = []
    for idref in re.findall(r'<itemref\b[^>]*\bidref="([^"]+)"', o):
        href = manifest.get(idref)
        if not href:
            continue
        p = posixpath.normpath(posixpath.join(base, href.split("#")[0]))
        try:
            doc = z.read(p).decode("utf-8", "replace")
        except KeyError:
            continue
        t = Text()
        t.feed(doc)
        text = "".join(t.out)
        if text.strip():
            out.append((t.heading or "", text))
    return out


ABBR = r"(?:Mr|Mrs|Ms|Dr|Prof|St|Sr|Sra|Jr|Sta|Sto|Dom|Dona|Mme|Mlle|Fr|Pe|No|Nr|nº|vol|pp|p|ca|cf|etc|i\.e|e\.g|op|Op)"
END = re.compile(r"(?<=[.!?…»”\"')\]])\s+(?=[\"“‘«(¿¡]?[A-ZÀ-ÖØ-ÞĀ-Ž0-9])|(?<=[。！？])")


SKIP = re.compile(r"^\s*(notes?|endnotes|index|bibliography|select(ed)? bibliography|sources|references|"
                  r"acknowledge?ments?|contents|table of contents|copyright|about the author|also by|"
                  r"permissions|credits|picture credits|illustrations?|list of illustrations|further reading)\b", re.I)
INDEX_LINE = re.compile(r"^[^.]{2,80},\s*[\divxl]+(?:[-–]\d+)?(?:,\s*[\divxl]+(?:[-–]\d+)?)*\.?$")


def sentences(text):
    out = []
    for para in re.split(r"\n\s*\n|\n", text):
        para = re.sub(r"\s+", " ", para).strip()
        if not para:
            continue
        parts, cur = END.split(para), ""
        for s in parts:
            cur = f"{cur} {s}".strip() if cur else s
            if re.search(rf"\b{ABBR}\.$", cur) or re.search(r"\b[A-Z]\.$", cur):
                continue                              # "Dr. Silva", "J. S. Bach": not an ending
            out.append(cur)
            cur = ""
        if cur:
            out.append(cur)
    cjk = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
    return [s for s in out if (len(s) >= 15 or (cjk.search(s) and len(s) >= 6)) and re.search(r"\w{3}", s)]


def slugify(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "book"


KINDLE = (".azw3", ".azw", ".mobi")


def kindle_to_epub(path):
    """Unpack a Kindle file (without DRM) with the mobi package; returns the path of an epub. An old
    Kindle format that unpacks only to html is wrapped as a one-chapter epub."""
    import mobi                                            # pip install mobi
    tmp, out = mobi.extract(path)
    os.remove(path)
    if out.endswith(".epub"):
        return out
    epub = os.path.join(tmp, "book.epub")
    with zipfile.ZipFile(epub, "w") as z:
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="content.opf"/></rootfiles></container>')
        z.writestr("content.opf", '<package><manifest><item id="b" href="book.html"/></manifest><spine><itemref idref="b"/></spine></package>')
        z.write(out, "book.html")
    return epub


def file_loose_books(root):
    """An .epub or .txt dropped straight into books/ gets its own folder and a meta.json read from the
    epub's own details (title, author, language)."""
    books = os.path.join(root, "books")
    for f in sorted(os.listdir(books)):
        src = os.path.join(books, f)
        ext = os.path.splitext(f)[1].lower()
        if not os.path.isfile(src) or ext not in (".epub", ".txt") + KINDLE:
            continue
        slug = slugify(os.path.splitext(f)[0])
        d = os.path.join(books, slug)
        os.makedirs(d, exist_ok=True)
        if ext in KINDLE:                                  # Kindle: unpack to epub (or html) first
            try:
                src, ext = kindle_to_epub(src), ".epub"
            except Exception as e:
                print(f"{f}: could not be unpacked ({e}); a Kindle book with DRM can't be read", flush=True)
                os.rmdir(d)
                continue
        os.replace(src, os.path.join(d, "book" + ext))
        meta = {"title": os.path.splitext(f)[0], "author": "", "year": None, "lang": "en",
                "subject": None, "subject_name": None}
        if ext == ".epub":
            try:
                z = zipfile.ZipFile(os.path.join(d, "book.epub"))
                opf = re.search(r'full-path="([^"]+)"', z.read("META-INF/container.xml").decode("utf-8", "replace")).group(1)
                o = z.read(opf).decode("utf-8", "replace")
                get = lambda tag: (re.search(rf"<dc:{tag}[^>]*>([^<]+)</dc:{tag}>", o) or [None, None])[1]
                meta["title"] = (get("title") or meta["title"]).strip()
                meta["author"] = (get("creator") or "").strip()
                meta["lang"] = (get("language") or "en").strip().split("-")[0].lower()
                y = re.search(r"\d{4}", get("date") or "")
                meta["year"] = int(y.group()) if y else None
            except Exception as e:
                print(f"{f}: could not read its details ({e}); check {slug}/meta.json", flush=True)
        json.dump(meta, open(os.path.join(d, "meta.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"{f} -> books/{slug}/ ({meta['title']}, {meta['author']}, {meta['lang']})", flush=True)


def main(root):
    file_loose_books(root)
    rin = os.path.join(root, "reading", "in")
    os.makedirs(rin, exist_ok=True)
    for slug in sorted(os.listdir(os.path.join(root, "books"))):
        d = os.path.join(root, "books", slug)
        if not os.path.isfile(os.path.join(d, "meta.json")):
            continue
        meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8"))
        sp = os.path.join(d, "sentences.jsonl")
        if not os.path.exists(sp):
            if os.path.exists(os.path.join(d, "book.epub")):
                chapters = epub_chapters(os.path.join(d, "book.epub"))
            else:
                chapters = [("", open(os.path.join(d, "book.txt"), encoding="utf-8").read())]
            rows, n = [], 0
            for i, (title, text) in enumerate(chapters, 1):
                if SKIP.search(title or ""):
                    continue                               # notes, index, bibliography: nothing to read
                for s in sentences(text):
                    if INDEX_LINE.match(s):
                        continue
                    rows.append({"n": n, "chapter": title or f"part {i}", "text": s})
                    n += 1
            with open(sp, "w", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(f"{slug}: {len(rows)} sentences in {len(chapters)} chapters", flush=True)
            for f in ("book.epub", "book.txt"):            # the text is all that is needed: drop the
                if os.path.exists(os.path.join(d, f)):     # file with its pictures and layout
                    os.remove(os.path.join(d, f))
        rows = [json.loads(l) for l in open(sp, encoding="utf-8")]
        about = f"a biography of {meta['subject_name']}" if meta.get("subject_name") else "a book about music"
        for k in range(0, len(rows), PART):
            name = f"{slug}__{k // PART + 1:03d}"
            if os.path.exists(os.path.join(root, "readings", name + ".jsonl")):
                continue
            with open(os.path.join(rin, name + ".txt"), "w", encoding="utf-8") as fh:
                fh.write(f"# {meta['title']} — {meta.get('author', '')}, {about} ({meta['lang']})"
                         f" — sentences {k}–{min(k + PART, len(rows)) - 1}\n\n")
                last = None
                for r in rows[k:k + PART]:
                    if r["chapter"] != last:
                        fh.write(f"\n## {r['chapter']}\n")
                        last = r["chapter"]
                    fh.write(f"[{r['n']}] {r['text']}\n")


if __name__ == "__main__":
    main(sys.argv[1])
