"""Find sentences in Wikipedia articles that say where someone was born or lived, or who
they studied or played with, and work out which linked page each statement points at.

Deliberately rule-based: the output is a list of candidates for a person to review, each
with the sentence it came from, so precision matters more than recall."""
from __future__ import annotations

import re

import wikitext

# kind -> pattern, per language. Kinds: born, lived (places); student_of, teacher_of,
# played_with (people).
PATTERNS = {
    "pt": {
        "born": r"\bnasc(eu|ido|ida|imento)\b|\bnatural d[eoa]s?\b|\bd(ar|eu|ando) à luz\b",
        "died": r"\bmorreu\b|\bfaleceu\b|\bfalecid[oa]\b|\bfalecimento\b|\bveio a falecer\b",
        "lived": r"\bmor(ou|ava|aram|avam|ador|adora)\b|\bresid(iu|ia|ente|ência)\b|\bcri(ou|ado|ada)-se\b|"
                 r"\bfoi criad[oa]\b|\bcresceu\b|\bviveu\b(?! (o|a|os|as|um|uma|momentos?|dias?|anos de) )|\bmud(ou|aram)-se\b|\binfância\b|\bradic(ou|ado)\b",
        "student_of": r"\balun[oa]s? d[eoa]s?\b|\bestudou (\w+ )?com\b|\baprendeu (\w+ )?com\b|"
                      r"\baulas (\w+ )?com\b|\bsob (a )?orientação d[eoa]\b|\b(seu|sua) (professor|professora|mestre)\b",
        "disciple": r"\bdiscípul[oa]s? d[eoa]s?\b",
        "teacher_of": r"\bprofessor[a]? d[eoa]s?\b|\bensinou\b|\bfoi mestre d[eoa]\b(?! cerimônias?| obras)",
        "played_with": r"\btoc(ou|ava) com\b|\bacompanh(ou|ava)\b",
        "member_of": r"\b(integrante|membro|componente) d[eoa]s?\b|\bintegrou o\b|\bentrou (para|no|na) o?\b|\bfundou o\b",
        "collaborated": r"\bem parceria com\b|\bparceir[oa] d[eoa]s?\b|\bparceria d[eoa]s?\b",
    },
    "es": {
        "born": r"\bnaci(ó|do|da|miento)\b|\boriund[oa] de\b|\bd(ar|io|ió) a luz\b",
        "died": r"\bmuri(ó|endo)\b|\bfalleci(ó|do|da|miento)\b",
        "lived": r"\bvivi(ó|a)\b|\bresidi(ó|a)\b|\bse cri(ó|aron)\b|\bcreci(ó|eron)\b|\bse mud(ó|aron)\b|"
                 r"\bse radic(ó|aron)\b|\bse traslad(ó|aron)\b|\binfancia\b",
        "student_of": r"\balumn[oa] de\b|\bestudi(ó|aba) (\w+ )?con\b|\baprendi(ó|a) (\w+ )?(con|de)\b|"
                      r"\bclases (\w+ )?con\b",
        "disciple": r"\bdiscípul[oa]s? de\b",
        "teacher_of": r"\bmaestro de\b(?! ceremonias?| capilla| obras)|\bprofesor[a]? de\b|\benseñ(ó|aba) a\b",
        "played_with": r"\btoc(ó|aba) con\b|\bacompañ(ó|aba) a\b",
        "member_of": r"\b(integrante|miembro|componente) de\b|\bintegr(ó|aba)\b|\bingres(ó|a) (a|en)\b|\bfund(ó|a)\b",
        "collaborated": r"\ben colaboración con\b|\bjunto a\b|\bcompuso con\b",
    },
    "en": {
        "born": r"\bborn\b|\bgave birth\b",
        "died": r"\bdied\b|\bpassed away\b",
        "lived": r"\bgrew up\b|\blived\b|\bmoved to\b|\braised in\b|\bresided\b|\bsettled in\b|\brelocated\b|"
                 r"\bchildhood\b",
        "disciple": r"\bdisciples? of\b",
        "student_of": r"\bstudied (\w+ ){0,2}(with|under)\b|\bstudent of\b|\bpupil of\b|\btaught by\b|"
                      r"\blessons (with|from)\b|\btrained (with|under)\b|\bshagird\b|\bmentored by\b",
        "teacher_of": r"\bteacher of\b|\btaught\b(?! by| at| in)|\bmentor(ed)? (of|to)\b|\bmaster of\b(?! ceremonies)",
        "played_with": r"\bplayed with\b|\baccompanied\b|\bperformed with\b|\brecorded with\b|\bduo with\b",
        "member_of": r"\b(a |founding |original )?member of\b|\bjoined\b|\bco-?founded\b|\bformed the\b",
        "collaborated": r"\bco-?wrote\b|\bin collaboration with\b|\bcollaborated with\b|\bwith lyricist\b",
    },
    "el": {
        "born": r"γεννήθηκε|γέννηση",
        "lived": r"μεγάλωσε|έζησε|εγκαταστάθηκε|μετακόμισε|διέμενε|κατοικούσε|παιδικ",
        "student_of": r"μαθητής του|μαθήτρια του|μαθήτευσε|μαθήματα",
        "teacher_of": r"δάσκαλος του|δίδαξε",
        "played_with": r"έπαιξε με|συνόδευσε",
        "collaborated": r"συνεργάστηκε",
    },
    "ja": {
        "born": r"生まれ|出身",
        "lived": r"育ち|育つ|移り住|在住|転居|上京",
        "student_of": r"師事|に弟子入り|の(内)?弟子(と|に)な|門下(生)?(と|に|で|出身)",
        "teacher_of": r"を(内)?弟子(と|に)",
        "played_with": r"共演|伴奏",
        "collaborated": r"共作",
    },
}
PATTERNS = {lang: {k: re.compile(rx, re.I) for k, rx in kinds.items()} for lang, kinds in PATTERNS.items()}
PLACE_KINDS = {"born", "lived", "died"}
PERSON_KINDS = {"student_of", "teacher_of", "played_with", "collaborated", "disciple", "member_of"}
NEAR = 120          # a link belongs to a phrase that precedes it within this many characters
NEAR_JA = 15
CLAUSE = re.compile(r";|\b(que|which|who|whom|where|onde|donde|cuyo|cuja|cujo|quien|quando|when|while|enquanto)\b", re.I)        # in Japanese the verb follows: 東京生まれ, 古賀政男に師事

ABBREV = re.compile(r"(\b(Dr|Dra|Sr|Sra|St|Sta|Av|Mr|Mrs|Ms|Jr|Prof|Profa|Vol|nº|ca|c|Rev|Gen|Cel|Pe|Fr)\.|\b[A-Z]\.)$")
# version 2 (articles read from 24 Dec 2026): also "Nr. 15", "Op. 37", "Nos. 4 & 5", German dates ("am 27. Februar"),
# a lowercase word after the full stop, and the Indic full stop "।"
ABBREV2 = re.compile(r"(\b(Dr|Dra|Sr|Sra|St|Sta|Sto|Ste|Av|Mr|Mrs|Ms|Mme|Mlle|MM|Jr|Prof|Profa|Vol|Vols|vol|nº|ca|c|Rev|Gen|"
                     r"Cel|Pe|Fr|Nr|nr|No|no|Nos|nos|Op|op|Opp|pp|p|Hrsg|hrsg|bzw|vgl|geb|gest|verh|Jh|Jhs|Bd|Bde|Mt|Ft|"
                     r"núm|Núm|Abb|usw|Ing|Dipl|Pfr|Hl|hl|Sp|Anm|Sig|Sgra|Dott|Avv|Arq|Dña|Lic|Mons|Mgr)\.|\b[A-Z]\.)$")
_DAY = re.compile(r"\b\d{1,2}\.$")
_MONTH = re.compile(r"(Jänner|Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\b")


def _joins(cur: str, nxt: str) -> bool:
    """Version 2: the full stop ending cur does not end the sentence."""
    if ABBREV2.search(cur):
        return True
    if _DAY.search(cur) and (_MONTH.match(nxt) or nxt[:1].islower()):
        return True                               # "am 27. Februar 1854"
    return cur.endswith(".") and nxt[:1].islower() and "|" not in nxt[:40]


def clean(text: str) -> str:
    """Article wikitext without references, comments, files, tables, templates and headings."""
    v = wikitext.strip_files(text)
    v = re.sub(r"<!--.*?-->", "", v, flags=re.S)
    v = re.sub(r"<ref[^>]*/>", "", v)
    v = re.sub(r"<ref[^>]*>.*?</ref>", "", v, flags=re.S)
    v = re.sub(r"\{\|.*?\|\}", "", v, flags=re.S)
    while True:
        nv = re.sub(r"\{\{[^{}]*\}\}", "", v)
        if nv == v:
            break
        v = nv
    v = re.sub(r"^=+.*?=+\s*$", "\n", v, flags=re.M)
    v = re.sub(r"<[^>]+>", " ", v)
    return v


def sentences(text: str, v: int = 1) -> list[str]:
    """Split cleaned wikitext into sentences, not breaking inside [[links]] or after
    common abbreviations. Version 1 is kept for articles read with it: sentence numbers refer to it."""
    out = []
    for para in re.split(r"\n\s*\n|\n(?=[*#:;])", text):
        para = para.strip()
        if not para:
            continue
        pieces = re.split(r"(?<=[.!?])\s+(?=\S)|(?<=。)", para) if v == 1 else \
            re.split(r"(?<=[.!?])\s+(?=\S)|(?<=[。।॥])", para)
        cur = ""
        for k, p in enumerate(pieces):
            cur = cur + p if not cur or (v == 2 and cur.endswith(("।", "॥", "。"))) else f"{cur} {p}".strip()
            if cur.count("[[") > cur.count("]]") or (ABBREV.search(cur) if v == 1 else
                                                      pieces[k + 1:k + 2] and _joins(cur, pieces[k + 1])):
                continue
            out.append(cur)
            cur = ""
        if cur:
            out.append(cur)
    return out


def fragment(s: str, nxt: str) -> bool:
    """A version-1 sentence cut short at an abbreviation ("… (heute Nr.") or before a lowercase word."""
    return _joins(s.rstrip(), nxt)


# "Afissos, a fishing village near Volos": Volos is a reference point, not where it happened
NEAR_WORD = re.compile(r"\b(near|nearby|close to|outside|just outside|on the outskirts of|not far from|a few (miles|"
                       r"kilometres|kilometers) from|perto d[eoa]s?|próximo (a|à|ao|de)|próxima (a|à|ao|de)|"
                       r"nos arredores d[eoa]s?|na periferia d[eoa]s?|cerca de|en las afueras de|a las afueras de|"
                       r"en las inmediaciones de(l)?|nas imediações d[eoa]s?|in the vicinity of|"
                       r"a pocos kilómetros de|no lejos de|κοντά σ\w*)\s+(the\s+|o\s+|a\s+|el\s+|la\s+)?"
                       r"((city|town|village|hamlet|ciudad|cidade|vila|pueblo|localidad) (of|de|da|do)\s+)?$", re.I)
# the place named before it: "Afissos, a fishing village near" -> "Afissos"; "Battersea Rise, near" -> "Battersea Rise"
_CAPSEQ = re.compile(r"[A-ZÀ-ÝΑ-Ω][\w'’.-]*(?:[ -](?:de |do |da |del |of |la |el )?[A-ZÀ-ÝΑ-Ω][\w'’.-]*){0,3}")
_NEAR_TAIL = re.compile(r"(?:\s+(?:area|district|neighbourhood|neighborhood|village|quarter|bairro|barrio))?"
                        r"(?:,[^,;.]{0,45})?,?\s*")


def near_of(text):
    """The name closest before a "near" word: "…in Battersea Rise, near" -> "Battersea Rise"."""
    for c in reversed(list(_CAPSEQ.finditer(text))):
        if _NEAR_TAIL.fullmatch(text[c.end():]):
            return c.group(0)
        if len(text) - c.end() > 60:
            break
    return None


# a street address named in the sentence: "171 Bunnerong Road", "Rua Visconde de Pirajá", "la calle de Silva",
# "11 Fifth Avenue", "rue de la Pompe"; kept as written and placed later from OpenStreetMap
_STREET_WORDS = (r"Rua|Rue|Calle|Avenida|Avenue|Av\.|Travessa|Ladeira|Largo|Praça|Plaza|Paseo|Jirón|Pasaje|Strasse|Straße|"
                 r"Via|Viale|Boulevard|Bd|Odos|Οδός|Calzada|Camino|Estrada|Beco|Alameda")
ADDRESS = re.compile(
    r"(?:(?P<num>\d+[A-Za-z]?)\s*,?\s+)?(?P<street>(?:(?i:" + _STREET_WORDS + r")\s+(?:d[aeo]s?\s+|del\s+|de\s+la\s+|de\s+)?"
    r"[A-ZÀ-Ý0-9][\w'’.-]*(?:\s+(?:d[aeo]s?|del|de|la|el|y|e)?\s*[A-ZÀ-Ý0-9][\w'’.-]*){0,4})|"
    r"(?:(?:[A-Z][\w'’.-]*\s+){1,3}(?:Street|Road|Avenue|Lane|Boulevard|Drive|Place|Square|Terrace|Crescent|Way|Row)\b))"
    r"(?:,?\s*(?i:n\.?º|nº|no\.?|número|nr\.?)\s*(?P<num2>\d+))?")


def addresses(plain, place_links):
    """Street addresses in a sentence that are not themselves linked: [{street, number, text, pos, end,
    near_place}] where near_place is the title of the closest place link (the street is looked for in it)."""
    out = []
    linked = [(l["pos"], l["end"]) for l in place_links if "pos" in l]
    for m in ADDRESS.finditer(plain):
        if any(a <= m.start("street") < b or a < m.end("street") <= b for a, b in linked):
            continue
        street = m.group("street").strip().rstrip(".,")
        number = m.group("num") or m.group("num2")
        tail = re.search(r"\s+(\d+[A-Za-z]?)$", street)       # "calle Cabrera 2937": the number comes after
        if tail:
            street, number = street[:tail.start()], number or tail.group(1)
        if len(street.split()) < 2:
            continue
        near = sorted(place_links, key=lambda l: abs(l.get("pos", 10 ** 6) - m.end()))
        out.append({"street": street, "number": number, "text": m.group(0).strip(),
                    "pos": m.start(), "end": m.end(), "near_place": near[0]["title"] if near else None})
    return out


def analyse(sentence: str, lang: str):
    """For one sentence: plain text, and each link with the statement kind it belongs to
    (the nearest preceding matching phrase, else the nearest following one)."""
    pats = PATTERNS.get(lang)
    if not pats:
        return None
    plain = wikitext.plain(sentence)
    hits = [(m.start(), kind) for kind, rx in pats.items() for m in rx.finditer(plain)]
    if not hits:
        return None
    hits.sort()
    found = []
    pos_from = 0
    for m in wikitext.LINK.finditer(sentence):
        title = m.group(1).strip().replace("_", " ")
        if not title or ":" in title:
            continue
        title = title[:1].upper() + title[1:]
        shown = wikitext.plain(m.group(0))
        pos = plain.find(shown, pos_from) if shown else -1
        if pos < 0:
            pos = plain.find(shown) if shown else 0
        else:
            pos_from = pos + len(shown)
        end = pos + len(shown or "")
        if lang == "ja":
            after = [k for p, k in hits if end <= p <= end + NEAR_JA]
            kind = after[0] if after else None
        else:
            before = [(p, k) for p, k in hits if p <= pos and pos - p <= NEAR]
            kind = None
            if before:
                p, k = before[-1]
                # a relative clause between the phrase and the link starts a new statement
                if not CLAUSE.search(plain[p:pos]):
                    kind = k
        if kind == "born" and lang != "ja":
            # a birthplace sits right after its phrase: "Nació en el barrio de Abasto y tenía 4 años cuando la
            # familia se muda al de La Paternal" does not make La Paternal the birthplace
            p0 = before[-1][0]
            m0 = next((mm for rx in [pats["born"]] for mm in rx.finditer(plain) if mm.start() == p0), None)
            gap = plain[(m0.end() if m0 else p0):pos]
            if re.search(r"\b(when|cuando|quando|while|mientras|enquanto|until|hasta|até)\b", gap, re.I) or any(
                    (m0 is None or mm.start() >= m0.end()) and mm.start() < pos
                    for k_, rx in pats.items() if k_ != "born" for mm in rx.finditer(plain)):
                kind = None
        if kind:
            lk = {"title": title, "kind": kind}
            if kind in PLACE_KINDS:
                lk["pos"], lk["end"] = pos, end
                if lang != "ja":
                    lk["ppos"] = before[-1][0]           # where the phrase starts (whose statement it is)
                nw = NEAR_WORD.search(plain[max(0, pos - 40):pos])
                if nw:
                    lk["near"] = True
                    x = near_of(plain[max(0, pos - 160):max(0, pos - 40) + nw.start()])
                    if x and x.lower() not in ("he", "she", "they", "the", "his", "her", "in", "em", "en"):
                        lk["near_of"] = x
            found.append(lk)
    if not found:
        return None
    years = re.findall(r"\b(1[6-9]\d\d|20[0-4]\d)\b", plain)
    rec = {"text": plain[:1500], "links": found, "years": sorted(set(years))}
    places = [l for l in found if l["kind"] in PLACE_KINDS]
    if places:
        adr = addresses(plain, places)
        if adr:
            rec["addresses"] = adr
    if any(k in PERSON_KINDS for _, k in hits):
        rec["spans"] = spans(sentence, plain)
    return rec


def extract(text: str, lang: str, limit=40000) -> list[dict]:
    """Sentences of an article that make a born/lived/teacher/played-with statement
    and link to something."""
    out = []
    for n, s in enumerate(sentences(clean(text[:limit]))):
        a = analyse(s, lang)
        if a:
            a["n"] = n                    # the sentence's place in the article: the lead comes first
            out.append(a)
    return out


# ------------------------------------------------------------------ who did what to whom
def spans(sentence: str, plain: str) -> list[dict]:
    """Every link in a sentence with where it sits in the plain text."""
    out, pos_from = [], 0
    for m in wikitext.LINK.finditer(sentence):
        title = m.group(1).strip().replace("_", " ")
        if not title or ":" in title:
            continue
        shown = wikitext.plain(m.group(0))
        pos = plain.find(shown, pos_from) if shown else -1
        if pos < 0:
            continue
        pos_from = pos + len(shown)
        out.append({"title": title[:1].upper() + title[1:], "pos": pos, "end": pos + len(shown)})
    return out


SELF = {"en": r"\b(taught|teaching|teach) (himself|herself|themselves)\b|\bself-taught\b|\bautodidact",
        "pt": r"\bautodidata\b|\bsozinh[oa]\b|\bensinou a si\b|\bpor conta própria\b",
        "es": r"\bautodidacta\b|\bpor su cuenta\b|\bpor sí mism[oa]\b",
        "el": r"αυτοδίδακτ", "ja": r"独学"}
# a statement that is denied, wished for or hearsay: "never had lessons with", "tried to be a pupil of"
NEG = {"en": r"\b(never|not|n't|tried to|wanted to|hoped to|legend|rumou?red|future)\b",
       "pt": r"\b(nunca|não|nem|tentou|quis|lenda)\b",
       "es": r"\b(nunca|no|jamás|intentó|quiso|leyenda)\b", "el": r"(ποτέ|δεν)",
       "ja": r"(懇願|頼み込|志願|断られ|希望し)"}
# the statement is about a relative of the subject: "her father was a student of", "married a pupil of"
KIN = {"en": r"\b(father|mother|wife|husband|brother|sister|son|daughter|uncle|aunt|grand(father|mother)|"
             r"parents?|married|whose|cousin|nephew|niece|family|roots|lineage|ancestors?|descend\w*)\b",
       "pt": r"\b(pai|mãe|esposa|marido|irmã[o]?|filh[oa]|ti[oa]|av[ôó]|casou|cuj[oa]|prim[oa]|sobrinh[oa]|família|linhagem|descend\w*)\b",
       "es": r"\b(padre|madre|esposa|esposo|marido|herman[oa]|hij[oa]|tí[oa]|abuel[oa]|cas[óo]|cuy[oa]|prim[oa]|sobrin[oa]|familia|linaje|descend\w*)\b",
       "el": r"(πατέρα|μητέρα|σύζυγ|αδελφ|γιος|κόρη)", "ja": r"(父|母|妻|夫|兄|姉|弟|妹|息子|娘)"}
# "studied with him were …": the people named are the subject's students, not teachers
PRON_OBJ = {"en": r"\b(him|her|them)\b", "pt": r"\b(ele|ela|eles|elas)\b", "es": r"\b(él|ella|ellos|ellas)\b"}
# the phrase names a role ("a former student of", "también maestro de"), so it can describe whoever
# is named just before it: "István Thomán, a former student of Franz Liszt"
ROLE_NOUN = re.compile(r"\b(student|pupil|disciple|teacher|mentor|member)s? (of|to)\b|alun|alumn|discípul|professor|profesor|"
                       r"maestr|mestre|μαθητ|δάσκαλ|integrante|membro|miembro|componente", re.I)
# a role phrase right after a comma describes whoever was just named: "Neil Murray, formerly founder-member of",
# "David Byrne, ex-membro da banda"; without a linked name there, it is not about the subject
APPOSITIVE_NP = re.compile(r",\s*(a|an|the|um|uma|un|una|el|la|o)\s[^,;()]{0,50}$", re.I)
APPOSITIVE = re.compile(r",\s*((a|an|the|o|um|uma|el|la|un|una|his|her|its|their|formerly|former|future|later|then|"
                        r"also|longtime|long-time|founding|founder|ex|ex-|antigo|antiga|futuro|futura|exintegrante|"
                        r"mais|tarde|más|then-)[\s-]*)*$", re.I)
CONJ = {"and", "e", "y", "et", "και"}
RELATIVE = re.compile(r"\b(who|whom|que|quien|quem|qui|which|o qual|a qual|el cual|la cual|οποίος|που)\b", re.I)
# words that can sit between a subject and the phrase: "Stampone became a pupil of", "También estudió con"
AUX = {"was", "is", "were", "are", "had", "has", "have", "also", "later", "became", "becomes", "a", "an", "the",
       "then", "often", "briefly", "and", "first", "subsequently", "eventually", "formally", "privately",
       "foi", "era", "se", "tornou", "também", "depois", "mais", "tarde", "e", "o", "a", "um", "uma", "ainda",
       "fue", "era", "es", "se", "convirtió", "también", "luego", "más", "adelante", "y", "el", "la", "un", "una",
       "después", "posteriormente", "allí", "there", "where", "ali",
       "lo", "los", "las", "le", "les", "me", "te", "nos", "os", "lhe", "lhes"}
SUBJECT_PRON = {"he", "she", "they", "ele", "ela", "eles", "elas", "él", "ella", "ellos", "ellas", "i", "eu", "yo"}
LIST_GAP = re.compile(r"^\s*(,|;)?\s*((and|e|y|et|&|ou|or|o|και)\s+)?$", re.I)
TEACH_CUE = re.compile(r"\b(lessons?|taught|tutelage|guru|ustad|pandit|gharana|aulas|clases|initiated|talim|"
                       r"ganda|shagird|gurukul|studied|estudou|estudió)\b", re.I)
FLIP = {"student_of": "teacher_of", "teacher_of": "student_of"}
GUEST = re.compile(r"\b(on ?stage|in concert|live|for (a|the|one|their|his|her) (concert|show|gig|performance|tour|song|"
                   r"session|recording|album)|as a guest|guests?|to perform|em show|no palco|ao vivo|convidad[oa]s?|"
                   r"en (el )?escenario|en concierto|en vivo|invitad[oa]s?)\b", re.I)
MEMBER_OF_BAND = re.compile(r"^\s*(['’]s\s+)?(\w+\s+)?(drummers?|guitarists?|bassists?|singers?|vocalists?|pianists?|"
                            r"keyboardists?|percussionists?|members?|trumpeters?|saxophonists?|founders?|leaders?|"
                            r"frontman|frontwoman|violinists?|cellists?|co-?founders?)\s*,?\s*$", re.I)
# objects that are pieces of music, not people taught: "taught deLucía music by Bach and Villa-Lobos"
WORKS_BY = re.compile(r"\b(music|works?|pieces?|songs?|compositions?|repertoire|obras?|músicas?|piezas?|canciones|"
                      r"composiciones|repertório|repertorio)\s+(by|of|de|do|da|del)\b", re.I)
# a relative clause about someone unnamed or unlinked: "con Numa Rossotti, que había sido discípulo de",
# "un húngaro al que Piazzolla le atribuyó la condición de alumno de"
REL_CLAUSE = re.compile(r"(,|\b(al|el|la|lo|o|a))\s*(who|whom|que|quien|quem|qui|which|cuyo|cuja|cujo)\b[^,;]*$", re.I)
# for teaching and membership, any relative clause ("um produtor do Rio que havia sido integrante do",
# "paulista que viveu … e foi aluno de"), except "que" after a verb of saying ("Cuenta X que estudiaba con")
REL_ANY = re.compile(r"(?<!\bcuenta )(?<!\bdijo )(?<!\bcontó )(?<!\bafirmó )(?<!\brecuerda )(?<!\bdisse )"
                     r"(?<!\bconta )(?<!\bafirma )(?<!\blembra )(?<!\bsaid )"
                     r"\b(who|whom|que|quien|quem|qui|which|cuyo|cuja|cujo)\b[^,;.]*$", re.I)
SPEECH = re.compile(r"\b(cuenta|dijo|contó|afirmó|recuerda|explicó|disse|conta|contou|afirma|lembra|said|says|recalls)\b"
                    r"[^,;.]{0,40}\bque\b[^,;.]*$", re.I)


def _rx(table, lang):
    return re.compile(table[lang], re.I) if lang in table else None


def _fold(w):
    """Lowercase without accents, keeping every script: 'Sérgio' -> 'sergio', 'Μίκης' -> 'μικης'."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", w) if not unicodedata.combining(c)).lower()


def about_subject(plain: str, ppos: int, lang: str, subject_names, kind: str) -> bool:
    """Is the place statement starting at ppos about the article's subject? Not when someone else is
    its subject ("Moon grew up in Wembley" in The Who's article; "Dark nasceu em Abolição" in Marcelo D2's,
    about his father; "su padre nació en"). The subject is the run of names right before the phrase
    ("Chiquinha and João Batista moved"): it is the article's when any of them is the artist's name."""
    pre = plain[:ppos]
    pre = pre[max(pre.rfind(";"), pre.rfind("("), 0):]
    kin = _rx(KIN, lang)
    words = list(re.finditer(r"[\w'’-]+", pre))
    if kind == "born" and kin and any(kin.fullmatch(w.group(0)) for w in words[-2:]) \
            and not re.search(r"\b(famil\w*|family|descend\w*)\b", " ".join(w.group(0) for w in words[-2:]), re.I):
        return False                  # "seu pai nasceu", "her mother was born"
    tokens = {_fold(w) for n in subject_names for w in re.findall(r"\w+", n or "") if len(w) > 1}
    own = lambda w: any(p_ in tokens or any(p_.startswith(t) for t in tokens if len(t) > 3)
                        for p_ in (_fold(x) for x in re.findall(r"\w+", w)) if len(p_) > 1)
    lead = {"having", "after", "before", "since", "while", "when", "once", "later", "there", "then", "soon",
            "depois", "después", "luego", "pouco", "poco", "tras", "após", "pronto", "entonces", "assim", "así",
            "however", "sin", "embargo", "contudo", "porém", "in", "en", "em", "at", "no", "na", "el", "la", "the",
            "durante", "during", "desde", "until", "hasta", "até"}
    run, i = [], len(words) - 1
    while i >= 0:
        w = words[i]
        lw = w.group(0).lower()
        gap = pre[w.end():(run[-1].start() if run else len(pre))]
        if "," in gap or ")" in gap or "–" in gap or "—" in gap:
            break                     # "Nascido no bairro de Ramos, morou": the subject is left out
        if lw in CONJ:
            if not run:
                return True           # "was born in Hanover and grew up in Siegen": the same subject
            i -= 1
            continue
        if (lw in AUX or lw in lead) and not run:
            i -= 1
            continue
        if w.group(0)[:1].isupper() and not re.match(r"\d", w.group(0)) and lw not in SUBJECT_PRON:
            run.append(w)
            i -= 1
            continue
        break
    if not run:
        return True
    return any(own(w.group(0)) for w in run) or all(w.group(0).lower() in lead for w in run)


def relations(rec: dict, lang: str, subject_names=None) -> list[dict]:
    """Person statements in one sentence: [{"agent": title or None (the article's subject),
    "kind", "target": title}]. kind "disciple" is left for the caller to read as student_of or
    influenced_by. subject_names: the subject's names, to tell "Stampone became a pupil of"
    from "Atkins taught May"; None skips that test."""
    plain, sp = rec["text"], rec.get("spans") or []
    pats = PATTERNS.get(lang)
    if not pats or not sp:
        return []
    selfs = [m.span() for m in _rx(SELF, lang).finditer(plain)] if lang in SELF else []
    neg, kin, pron = _rx(NEG, lang), _rx(KIN, lang), _rx(PRON_OBJ, lang)
    tokens = None
    if subject_names is not None:
        tokens = {w.lower() for n in subject_names for w in re.findall(r"\w+", n or "") if len(w) > 1}
    out = []
    for kind, rx in pats.items():
        if kind not in PERSON_KINDS:
            continue
        for m in rx.finditer(plain):
            a, b = m.span()
            if any(s0 - 2 <= a <= s1 + 2 or s0 <= b <= s1 for s0, s1 in selfs):
                continue                                  # "taught himself", "self-taught"
            if kind == "student_of" and re.search(r"\b(la|lo|las|los|a|o|as|os)\s+$", plain[max(0, a - 6):a]) \
                    and re.match(r"estud", m.group(0), re.I):
                continue                                  # "la estudió con": worked on a piece with
            win = plain[max(0, a - 35):a]
            if a > 35:
                win = re.sub(r"^\S*\s?", "", win)        # not the tail of a cut word ("pia|no")
            if neg and neg.search(win):
                continue
            if lang == "ja":                              # 古賀政男に師事: the name comes first
                # the name sits right before ("船村徹門下出身", "古賀政男に師事"), or before に and a verb
                # ("細川たかしに見出され師事"); not when it is the sentence's subject ("横山やすし等も初代門下で")
                before = [s for s in sp if s["end"] <= a and a - s["end"] <= 8]
                gap = plain[before[-1]["end"]:a] if before else ""
                near = len(gap) <= 2 or (m.group(0) == "師事" and gap[:1] == "に" and not re.search(r"[、。]", gap))
                if before and near and not re.search(r"[もらは等が]", gap) and not (neg and neg.search(plain[a:a + 12])) \
                        and not (kin and kin.search(plain[max(0, before[-1]["pos"] - 12):before[-1]["pos"]])):
                    out.append({"agent": None, "kind": kind, "target": before[-1]["title"]})
                continue
            # who is acted on: the link right after the phrase, and any list that continues it
            after = [s for s in sp if s["pos"] >= b]
            if not after:
                continue
            gap = plain[b:after[0]["pos"]]
            if len(gap) > 30 or re.search(r"[,;:.()\"“”«»]", gap) or WORKS_BY.search(gap):
                continue                                  # "taught [him] to understand … Brahms"
            k = kind
            if pron and pron.search(gap):
                k = FLIP.get(kind, kind)                  # "among those who studied with him were …"
            # "taught Grateful Dead drummers Mickey Hart": a band named only to say which drummer
            nxt_of = {id(x): y for x, y in zip(after, after[1:])}
            def person(t):
                if kind != "collaborated" and re.match(r"\s*['’]s?\b", plain[t["end"]:t["end"] + 3]):
                    return None                           # "Tochuken's disciples": the person is someone else
                y = nxt_of.get(id(t))
                if y and MEMBER_OF_BAND.match(plain[t["end"]:y["pos"]]):
                    return y
                if MEMBER_OF_BAND.match(re.split(r"(?<=\w)\s+(?=[A-Z])", plain[t["end"]:t["end"] + 40], maxsplit=1)[0]):
                    return None                           # the person after the band isn't linked
                return t
            first = person(after[0]) or after[0]
            targets = [person(after[0])]
            for prev, nxt in zip(after[after.index(first):], after[after.index(first) + 1:]):
                if not LIST_GAP.match(plain[prev["end"]:nxt["pos"]]):
                    break
                targets.append(person(nxt))
            targets = [t for t in targets if t]
            if kind == "member_of" and (GUEST.search(plain[targets[-1]["end"]:targets[-1]["end"] + 45] if targets else "")
                                        or GUEST.search(plain[max(0, a - 80):a])):
                continue                                  # "joined the Doors on stage": a guest, not a member
            # who acts: someone named just before a role phrase or a relative clause, else the subject
            agent = None
            prior = [s for s in sp if s["end"] <= a]
            if prior:
                between = plain[prior[-1]["end"]:a]
                if (len(between) <= 45 and re.match(r"\s*[,(]", between)
                        and not re.search(r"\b(" + "|".join(SUBJECT_PRON) + r")\b", between, re.I)
                        and (ROLE_NOUN.search(m.group(0)) or RELATIVE.search(between))
                        and not (kin and kin.search(between))):
                    agent = prior[-1]["title"]
            if agent is None:
                pre = plain[:a]
                pre = pre[max(pre.rfind(";"), 0):]
                rel_rx = REL_ANY if kind in ("student_of", "teacher_of", "disciple", "member_of") else REL_CLAUSE
                if rel_rx.search(pre[-80:]) and not SPEECH.search(pre[-80:]) and k == kind:   # not "those who studied with him"
                    continue                              # about someone in a relative clause, not the subject
                ap = (APPOSITIVE.search(pre[-60:]) or APPOSITIVE_NP.search(pre[-60:])) if ROLE_NOUN.search(m.group(0)) else None
                if ap:
                    named = re.findall(r"[\w'’-]+", pre[:len(pre) - len(pre[-60:]) + ap.start()])[-1:]
                    if tokens is None or not named or named[0].lower() not in tokens:
                        continue                          # describes someone named just before, not the subject
                if kin and kin.search(pre[-60:]):
                    continue                              # "her father was a student of"
                if tokens is not None:
                    words = [w for w in re.findall(r"[\w'’-]+", pre)][::-1]
                    first = None
                    for w in words:
                        if w.lower() in CONJ:
                            break                         # "… y estudió con": same subject as before
                        if w.lower() not in AUX:
                            first = w
                            break
                    if (first and first[0].isupper() and first.lower() not in SUBJECT_PRON
                            and first.lower() not in tokens and not re.match(r"\d", first)):
                        continue                          # "Atkins taught May": someone else did it
            for t in targets:
                if t["title"] != agent:
                    out.append({"agent": agent, "kind": k, "target": t["title"]})
    return out


# ------------------------------------------------------------------ where a genre began
# Read from the genre's own article: the infobox's "cultural origins" field, and sentences in the
# lead and in history/origin sections that say where it originated or emerged. Every place linked
# after the phrase is a candidate; the build keeps those that are places on Wikidata.
ORIGIN = {
    "en": r"\b(originat(ed|es|ing)|origins?|emerg(ed|es|ing)|aros?e|developed|evolved|took shape|was born|"
          r"birthplace|cradle|roots? (is|are|was|were|lie|lies) in|rooted in|first appeared|was created|came from|"
          r"comes from)\b",
    "pt": r"\b(surg(iu|ido|ida|e)|nasc(eu|ido|ida|e)|origin(ou|ário|ária|ada|ado)|origem|berço|"
          r"desenvolv(eu|ido|ida)(-se)?|cria(do|da) n[oa]s?|apareceu|teve início|tem raízes)\b",
    "es": r"\b(surgi(ó|do|da)|naci(ó|do|da)|origin(ó|ario|aria|ado|ada)|origen|cuna|"
          r"desarroll(ó|ado|ada)|cread[oa] en|apareci(ó|do)|tiene (sus )?raíces)\b",
    "fr": r"\b(né|née|naît|apparu|apparaît|origin(e|aire)|berceau|développ(é|ée)|émerg(é|e))\b",
    "ja": r"発祥|起源|生まれ|誕生|始ま",
}
ORIGIN = {lang: re.compile(rx, re.I) for lang, rx in ORIGIN.items()}
ORIGIN_FIELD = re.compile(r"^(cultural[_ ]origins?|origens?[_ ]culturais|origem[_ ]cultural|contexto[_ ]cultural|"
                          r"or[ií]gen(es)?[_ ]cultural(es)?|origines?[_ ]culturelles?|起源|発祥|文化的起源)$", re.I)
ORIGIN_SECTION = re.compile(r"histor|origin|origem|origen|histoire|histór|起源|歴史|発祥|etymolog|beginnings|roots", re.I)
GENRE_BOX = ("Infobox", "Info/", "Info ", "Ficha de", "Ficha ")
DECADE = re.compile(r"\b(1[5-9]\d|20[0-2])0s\b|\bdécadas? de (1[5-9]\d|20[0-2])0\b|"
                    r"\b(?:años|anos|années) (1[5-9]\d|20[0-2])0\b|(1[5-9]\d|20[0-2])0年代|"
                    r"\b(?:años|anos|années|década de) ([2-9])0\b|\b(?:the )?'?([2-9])0s\b", re.I)
YEAR = re.compile(r"\b(1[5-9]\d\d|20[0-2]\d)\b|(?<!\d)(1[5-9]\d\d|20[0-2]\d)年")
CENTURY = re.compile(r"\b(1[5-9]|20)(th|st|nd|rd) century\b|\bséculo (XV|XVI|XVII|XVIII|XIX|XX)\b|"
                     r"\bsiglo (XV|XVI|XVII|XVIII|XIX|XX)\b|\b(XV|XVI|XVII|XVIII|XIX|XX)e siècle\b|(1[5-9]|20)世紀")
ROMAN = {"XV": 15, "XVI": 16, "XVII": 17, "XVIII": 18, "XIX": 19, "XX": 20}


def origin_date(text: str) -> str | None:
    """The earliest time a statement names, as EDTF: a decade ("1960s" -> 196X), a year, or a century
    ("19th century" -> 18XX)."""
    found = []
    for m in DECADE.finditer(text):
        d = next(g for g in m.groups() if g)
        d = d if len(d) == 3 else "19" + d             # "años 60", "the 60s": the 1960s
        found.append((int(d) * 10, f"{d}X"))
    for m in YEAR.finditer(text):
        y = next(g for g in m.groups() if g)
        if not any(int(y) // 10 * 10 == f[0] for f in found):
            found.append((int(y), y))
    for m in CENTURY.finditer(text):
        g = [x for x in m.groups() if x]
        c = ROMAN[g[0]] if g[0] in ROMAN else int(g[0])
        found.append(((c - 1) * 100, f"{c - 1:02d}XX"))
    return min(found)[1] if found else None


def _origin_sections(text: str) -> list[str]:
    """The lead and the sections about the genre's history or origins (headings of any level)."""
    parts = re.split(r"^(=+)\s*(.*?)\s*=+\s*$", text, flags=re.M)
    out = [parts[0]]
    keep_level = None
    for i in range(1, len(parts) - 2, 3):
        level, title, body = len(parts[i]), parts[i + 1], parts[i + 2]
        if keep_level is not None and level > keep_level:
            out.append(body)                      # a subsection of a history section
            continue
        keep_level = level if ORIGIN_SECTION.search(title) else None
        if keep_level is not None:
            out.append(body)
    return out


ORIGIN_GAP = 70        # a place belongs to the origin phrase only if it follows within this many characters
ETYMOLOGY = re.compile(r"\b(word|term|name|etymolog\w*|palavra|termo|nome|palabra|término|nombre|mot|terme|nom)\b|語源|言葉", re.I)
SEGMENT = re.compile(r"\s*(?:;|\s[−–-]\s|\.\s)\s*")


def _segment_dates(plain: str, links: list[dict]) -> None:
    """Infobox values can list several origins with their own times ("Années 1920, Ghana ; années 1970,
    Nigeria"): each link takes the date of its own segment, else of the whole value."""
    whole = origin_date(plain)
    start = 0
    for m in list(SEGMENT.finditer(plain)) + [None]:
        end = m.start() if m else len(plain)
        seg = plain[start:end]
        for lk in links:
            if start <= lk["pos"] < end:
                lk["date"] = origin_date(seg) or whole
        start = m.end() if m else len(plain)


def genre_origins(text: str, lang: str, limit=60000) -> list[dict]:
    """Statements in a genre's article about where it began: {"text", "links": [{title, pos, end, date}],
    "date", "where": "infobox" | "text"}. Sentences are read from the lead only, without etymology,
    and a link counts only shortly after the origin phrase."""
    rx = ORIGIN.get(lang)
    if not rx:
        return []
    text = text[:limit]
    out = []
    box = wikitext.infobox(text, GENRE_BOX)
    if box:
        for k, v in box[1].items():
            if ORIGIN_FIELD.match(k.replace("-", "_")):
                plain = wikitext.plain(v)
                lks = spans(v, plain)
                if lks:
                    _segment_dates(plain, lks)
                    out.append({"text": plain[:600], "links": lks, "date": origin_date(plain), "where": "infobox"})
    lead = re.split(r"^=+.*?=+\s*$", text, maxsplit=1, flags=re.M)[0]
    for s in sentences(clean(lead)):
        plain = wikitext.plain(s)
        if ETYMOLOGY.search(plain):
            continue
        lks = []
        for m in rx.finditer(plain):
            lks += [lk for lk in spans(s, plain) if m.end() <= lk["pos"] <= m.end() + ORIGIN_GAP
                    and not CLAUSE.search(plain[m.end():lk["pos"]]) and lk not in lks]
        if lks:
            date = origin_date(plain)
            for lk in lks:
                lk["date"] = date
            out.append({"text": plain[:1000], "links": lks, "date": date, "where": "text"})
    return out


# ------------------------------------------------------------------ infobox birth and death places
INFOBOX_PLACE = {
    "born": re.compile(r"^(birth_?place|place_of_birth|nascimento_(local|cidade)|local_(de_)?nascimento|localidaden|"
                       r"lugar[ _]de[ _]nacimiento|lieu[ _]de[ _]naissance|出生地|出生)$", re.I),
    "died": re.compile(r"^(death_?place|place_of_death|morte_local|local_(de_)?morte|falecimento_local|"
                       r"lugar[ _]de[ _](fallecimiento|muerte|defunci[oó]n)|lieu[ _]de[ _]d[ée]c[èe]s|死没地|死没)$", re.I),
}
PERSON_BOX = ("Infobox", "Info/", "Info ", "Ficha", "Biografia", "Biografía")


def infobox_places(text: str) -> dict:
    """The places an article's infobox (Wikipedia's 'Quick facts') gives for birth and death, in
    order, with the field as written: {"born": {"titles": [...], "text": "..."}, ...}."""
    box = wikitext.infobox(text[:60000], PERSON_BOX)
    out = {}
    if not box:
        return out
    for k, v in box[1].items():
        for role, rx in INFOBOX_PLACE.items():
            if role in out or not rx.match(k.strip().replace("-", "_")):
                continue
            plain = wikitext.plain(v)
            titles = [lk["title"] for lk in spans(v, plain)]
            if titles:
                out[role] = {"titles": titles, "text": plain[:300]}
    return out


# ------------------------------------------------------------------ infobox birth and death dates
INFOBOX_DATE = {
    "born": re.compile(r"^(birth_?date|data_?(de_)?nascimento|nascimento_data|nascimento|fecha[ _]de[ _]nacimiento|"
                       r"date[ _]de[ _]naissance|生年月日|生誕)$", re.I),
    "died": re.compile(r"^(death_?date|data_?(de_)?morte|morte_data|falecimento|morte|fecha[ _]de[ _](fallecimiento|"
                       r"muerte|defunci[oó]n)|date[ _]de[ _]d[ée]c[èe]s|没年月日|死没)$", re.I),
}
MONTHS = {m: i + 1 for i, ms in enumerate([
    "january janeiro enero janvier", "february fevereiro febrero février", "march março marzo mars",
    "april abril abril avril", "may maio mayo mai", "june junho junio juin", "july julho julio juillet",
    "august agosto agosto août", "september setembro septiembre septembre", "october outubro octubre octobre",
    "november novembro noviembre novembre", "december dezembro diciembre décembre"]) for m in ms.split()}


def date_in(value: str, role: str) -> str | None:
    """The date an infobox field gives, as EDTF: templates ({{birth date|1897|4|23}}, {{dni|23|4|1897}},
    {{morte|17|2|1973|...}}) or text ('23 de abril de 1897', 'April 23, 1897'). For a death template
    that also holds the birth date, the first date is the death."""
    for m in re.finditer(r"\{\{([^{}]*)\}\}", value):
        nums = [int(x) for x in re.findall(r"\|\s*(\d{1,4})\s*(?=\||$)", m.group(1) + "|")]
        if len(nums) >= 3:
            if nums[0] > 31:                       # year first: {{birth date|1897|4|23}}
                y, mo, d = nums[0], nums[1], nums[2]
            elif nums[2] > 31:                     # day first: {{dni|23|4|1897}}
                d, mo, y = nums[0], nums[1], nums[2]
            else:
                continue
            if 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
    plain = wikitext.plain(value).lower()
    m = re.search(r"\b(\d{1,2})(?:º|°)?\s*(?:de\s+)?([a-zçéû]+)\s*(?:de\s+)?(\d{4})\b", plain)
    if m and m.group(2) in MONTHS:
        return f"{int(m.group(3)):04d}-{MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"\b([a-zçéû]+)\s+(\d{1,2}),?\s+(\d{4})\b", plain)
    if m and m.group(1) in MONTHS:
        return f"{int(m.group(3)):04d}-{MONTHS[m.group(1)]:02d}-{int(m.group(2)):02d}"
    m = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", value)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None


def infobox_dates(text: str) -> dict:
    """{"born": "1897-04-23", "died": "1973-02-17"} from an article's infobox."""
    box = wikitext.infobox(text[:60000], PERSON_BOX)
    out = {}
    if not box:
        return out
    for k, v in box[1].items():
        for role, rx in INFOBOX_DATE.items():
            if role not in out and rx.match(k.strip().replace("-", "_")):
                d = date_in(v, role)
                if d:
                    out[role] = d
    return out


# ------------------------------------------------------------------ careers: where and when, from the whole article
# Sentences in the biography sections that put the subject in a place in a year: posts, moves, studies.
# "In 1723 Bach was appointed Thomaskantor in Leipzig" -> active, Leipzig, 1723.
END_SECTIONS = re.compile(r"^(legacy|works?|compositions?|music|style|musical style|reception|influence|"
                          r"recordings?|discography|bibliography|filmography|references|notes|sources|citations|"
                          r"further reading|external links|see also|honou?rs|awards|memorials?|commemoration|"
                          r"portraits?|in popular culture|editions?|catalogues?|list of works|posthumous|"
                          r"personality|personal life|family|descendants|religion|selected works)\b", re.I)
CAREER_VERBS = [
    ("active", r"\b(appointed|hired|engaged|employed|became|took up|accepted (a|the|an)|was (made|named)|worked|working|"
               r"served|serving|held the post|succeeded|entered the service|was organist|was kapellmeister|"
               r"was director|took (a|the) (post|position|job)|taught|teaching|was (a )?professor|lectured)\b"),
    ("lived", r"\b(moved|moving|settled|settling|returned|returning|relocated|lived|living|resided|residing|"
              r"spent (his|her|their) (last|final|remaining|early|childhood|youth)|took up residence|emigrated|fled|"
              r"arrived|arriving|came to|went to|headed to|left for|stayed|staying|"
              r"spent (the )?(summers?|winters?|years?|months?))\b"),
    ("studied", r"\b(studied|studying|enrolled|attended (the )?([A-Z]\w+ )*(school|university|conservatory|conservatoire|"
                r"gymnasium|academy|college|lyceum|seminary)|entered the|matriculated|was educated|went to school|"
                r"took lessons|was sent to|graduated|was admitted|admitted to)\b"),
    ("performed", r"\b(premiered|led the premiere|conducted|performed|gave (a|his|her|their|the)( \w+)? (concert|recital|debut|premiere)|"
                  r"debut\w*|toured)\b"),
]
CAREER_NOT = re.compile(r"\b(honorary|declined|refused|rejected|turned down|offered|applied|apply|hoped|hoping|planned|"
                        r"intended|considered|failed|unsuccessful|would have|never|not|wanted|tried|sought|"
                        r"invitation|invited|proposed|rumou?r|legend|allegedly|said to have|may have|might have|"
                        r"possibly|perhaps|probably|unclear|uncertain)\b", re.I)
AFTER_DEATH = re.compile(r"\b(remains|buried|burial|grave|exhumed|reburied|funeral|tomb|posthumous\w*|memorial)\b", re.I)
LEFT = re.compile(r"\b(left|leaving|leave|departed|from|away from|out of)\s+(the\s+)?$", re.I)
YEAR_RANGE = re.compile(r"\b(1[0-9]{3})\s*(?:–|-|—|to|until|till)\s*(1[0-9]{3}|[0-9]{2})\b")
FROM_TO = re.compile(r"\bfrom (1[0-9]{3}) (?:to|until|till) (1[0-9]{3})\b|\bbetween (1[0-9]{3}) and (1[0-9]{3})\b")
UNTIL = re.compile(r"\b(?:until|till|up to) (1[0-9]{3})\b")
YEAR = re.compile(r"\b(1[0-9]{3})\b")
# the words just before the place: "in", "at", "to", "near", "the city of", "court of"
AT_PLACE = re.compile(r"\b(in|at|to|near|of|for)( the( (city|town|court|village|church|cathedral|abbey|university|conservatory|school) of)?)?\s*$", re.I)


def _career_date(plain):
    """The years a sentence gives for the subject, leaving out years in brackets (lifespans of
    others: "Johann Christoph Bach (1671–1721)")."""
    p = re.sub(r"\([^()]*\)", " ", plain)
    m = FROM_TO.search(p)
    if m:
        a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return f"{a}/{b}" if int(b) >= int(a) else a
    m = YEAR_RANGE.search(p)
    if m:
        a, b = m.group(1), m.group(2)
        b = a[:2] + b if len(b) == 2 else b
        return f"{a}/{b}" if int(b) >= int(a) else a
    years = YEAR.findall(p)
    if not years:
        return None
    u = UNTIL.search(p)
    if u and int(u.group(1)) > int(years[0]):
        return f"{years[0]}/{u.group(1)}"
    return years[0]


def careers(text: str, subject: str, lang: str = "en") -> list[dict]:
    """Career statements in the biography part of an English article: [{kind, title, date, quote, n}].
    `subject` is the article's title. Two sources:
    - section headings that name a place and years: "Return to Weimar (1708–1717)" -> active, Weimar, 1708/1717;
    - sentences about the subject (their surname, not preceded by another first name, or opening with
      he/she/they) where a career verb comes before a place ("in", "at", "to" … right before it), with no
      negation, offer or hearsay. A place counts when it is linked there or linked anywhere in the article
      (Wikipedia links a place only the first time: "returned to Weimar" later is plain text).
    Titles are not checked to be places here; the build keeps those that are."""
    if lang != "en":
        return []
    names = [w for w in re.sub(r"\(.*?\)", "", subject).split() if w[:1].isupper()]
    if not names:
        return []
    surname, given = names[-1], set(names[:-1])
    local, shown_as = {}, {}                     # a name as written -> the linked title, from the whole article
    for m in wikitext.LINK.finditer(text):
        title = m.group(1).strip().replace("_", " ")
        if not title or ":" in title:
            continue
        title = title[:1].upper() + title[1:]
        base = re.sub(r"\s*\(.*?\)$", "", title)
        if len(base) >= 4:
            local[base] = title if base not in local or local[base] != base else local[base]   # "Köthen" -> Köthen (Anhalt)
        shown = wikitext.plain(m.group(0)).strip()
        shown_as.setdefault(shown, title)
    for nm, title in shown_as.items():             # "Weimar" shown for a link to Saxe-Weimar counts only if no
        if len(nm) >= 4 and nm[:1].isupper():      # page is itself called Weimar
            local.setdefault(nm, title)
    name_rx = re.compile(r"\b(" + "|".join(sorted(map(re.escape, local), key=len, reverse=True)) + r")\b") if local else None

    def mentions(plain):
        found = []
        for m in name_rx.finditer(plain) if name_rx else ():
            found.append({"title": local[m.group(1)], "pos": m.start(), "end": m.end()})
        return found

    out, n = [], 0
    for title, body in _sections(text):
        if title and END_SECTIONS.match(title):
            continue
        if title:                                   # the heading itself: "Köthen (1717–1723)"
            ht = wikitext.plain(title)
            date = _career_date(ht.replace("(", " ").replace(")", " "))
            hm = mentions(ht)
            if date and len({mm["title"] for mm in hm}) == 1:     # "Arnstadt and Mühlhausen (1703–1708)": whose years?
                for mm in hm:
                    out.append({"kind": "active", "title": mm["title"], "date": date, "quote": f"Section: {ht}", "n": n})
        for s in sentences(clean(body)):
            n += 1
            plain = wikitext.plain(s)
            if len(plain) > 400 or CAREER_NOT.search(plain) or AFTER_DEATH.search(plain):
                continue
            about = bool(re.match(r"^([A-Z][^,]{1,50}, )?([Hh]e|[Ss]he|[Tt]hey)\b", plain))     # "By 1723, he was hired"
            sent = re.search(rf"\b(sent|took|brought)\s+({re.escape(surname)}|him|her)\b", plain)   # "they sent Tchaikovsky to"
            about = about or bool(sent)
            for m in re.finditer(rf"\b{re.escape(surname)}\b", plain):
                prev = re.findall(r"(\w+)\W*$", plain[:m.start()])
                if not prev or not prev[0][:1].isupper() or prev[0] in given or prev[0] in ("In", "By", "After", "When", "Then"):
                    about = True
                    break
            if not about:
                continue
            places = sorted({(x["pos"], x["end"], x["title"]) for x in spans(s, plain) + mentions(plain)})
            date = _career_date(plain)
            verbs = [(kind, vm) for kind, rx in CAREER_VERBS for vm in re.finditer(rx, plain, re.I)]
            if sent:
                verbs.append(("lived", sent))
            for kind, vm in verbs:
                if True:
                    if re.search(KIN["en"], plain[:vm.start()], re.I) and not re.search(r"\b(he|she)\s+\S*\s*$", plain[:vm.start()]):
                        continue                    # "the grandson of …, a musician from Mechelen who moved to Bonn"
                    last = None
                    for pos, end, t in places:
                        if pos < vm.start() or (pos < vm.end() and end > vm.end()):
                            continue
                        if pos < vm.end():          # "attended the Warsaw Lyceum": the place is inside the verb phrase
                            inner = [local[nm] for nm in local if nm in plain[pos:end] and len(nm) < end - pos]
                            out.append({"kind": kind, "title": t, "alt": inner, "date": date, "quote": plain[:300], "n": n})
                            continue
                        gap = plain[vm.end():pos]
                        chained = last is not None and re.fullmatch(r"\s*(,|and|,\s*and|or)\s*", plain[last:pos])
                        at = AT_PLACE.search(gap) or (re.search(r"\b(to|in|at)$", vm.group(0)) and re.fullmatch(r"\s*(the\s+)?", gap))
                        if not chained and (len(gap) > 90 or LEFT.search(gap) or re.search(r"[;:]", gap) or not at):
                            continue
                        # "the Moscow Conservatory": if the title is not a place, the town named inside it may be
                        inner = [local[nm] for nm in local if nm in plain[pos:end] and len(nm) < end - pos and nm[:1].isupper()]
                        # the years of the clause the place is in ("…; Pulcinella, which premiered in Paris in May 1920");
                        # the second of "in Arnstadt and Mühlhausen" in 1703 gets none: the year may be the first's only
                        a_ = max(plain.rfind(";", 0, pos), plain.rfind(":", 0, pos)) + 1
                        b_ = min([i for i in (plain.find(";", end), plain.find(":", end)) if i >= 0] or [len(plain)])
                        d_ = _career_date(plain[a_:b_]) or (date if a_ == 0 and b_ == len(plain) else None)
                        if chained and not re.match(r"\s*(in|from|between)\s+1[0-9]{3}", plain[end:]):
                            d_ = None
                        out.append({"kind": kind, "title": t, "alt": inner, "date": d_, "quote": plain[:300], "n": n})
                        last = end
    studied = {(c["title"], c["n"]) for c in out if c["kind"] == "studied"}
    seen, uniq = set(), []
    for c in out:
        if c["kind"] == "active" and (c["title"], c["n"]) in studied:
            continue                                # "admitted to the Conservatoire": a student, not a post
        k = (c["kind"], c["title"], c["date"], c["n"])
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return uniq


def _sections(text):
    parts = re.split(r"^==+\s*(.*?)\s*==+\s*$", text, flags=re.M)
    yield None, parts[0]
    for i in range(1, len(parts) - 1, 2):
        yield parts[i], parts[i + 1]
