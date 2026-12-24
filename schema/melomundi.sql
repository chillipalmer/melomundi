-- Melomundi core schema, v2 (SQLite; ports to Postgres/PostGIS without structural change)
--
-- Design rules
-- 1. Stable identifiers. Every entity id is TEXT and survives rebuilds:
--      wd:Q381843            entity that exists in Wikidata
--      mb:place:<uuid>       MusicBrainz place / mb:area:<uuid> MusicBrainz area
--      mm:<slug>             created by Melomundi curation (not in any outside database)
--    The database is rebuilt from two layers: harvested data (disposable, re-fetched)
--    and curated files in curation/ (permanent, edited by hand, versioned in git).
-- 2. Every claim is a row in `fact`: subject + role + place + dates. A fact can have
--    many sources (fact_source), and a status: accepted, disputed or rejected.
--    Rejected claims are kept, so a wrong date that circulates is recorded as wrong
--    rather than silently dropped.
-- 3. Connections between artists (teacher, influence, membership, played with) are
--    claims too, with the same sources/status mechanics, and can carry a place and date.
-- 3a. Organisations (escolas de samba, gharanas, academies, radio stations, labels…)
--    have their own located facts; artists link to them through dated affiliations.
-- 3b. Life dates live on facts (born / died / formed / dissolved), not on the artist row.
-- 4. Every place has a precision level and a radius, and its position in the
--    administrative hierarchy is dated (place_parent), so the map can show a city's
--    state or country as it was at the time.
-- 5. Dates are EDTF strings (Library of Congress Extended Date/Time Format), e.g.
--    1897-04-23, 1897, 189X, 1925~, 1925/1930, 1931/.. , with computed earliest/latest
--    ISO bounds for filtering on the timeline.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- sources
-- id: 'wd:Q123' (a Wikidata item), 'mb:artist:<uuid>', 'src:<key>' (curation/sources.toml)
CREATE TABLE source (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN
                    ('wikidata','wikipedia','musicbrainz','discogs','openstreetmap','setlistfm','manual',
                     'publication','archive','interview','liner_notes','web','recording')),
    citation      TEXT NOT NULL,
    retrieved_at  TEXT,
    note          TEXT
);

-- ---------------------------------------------------------------- places
-- precision: site < neighbourhood < locality < region < country
--   site          building, venue, studio, street, hospital
--   neighbourhood sub-city unit: bairro, barrio, quarter, suburb, ward, favela
--   locality      city, town, village, municipality
--   region        state, province, county, island
--   country       sovereign or historical country
CREATE TABLE place (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL,
    precision        TEXT NOT NULL CHECK (precision IN
                       ('site','neighbourhood','locality','region','country','unknown')),
    precision_origin TEXT NOT NULL DEFAULT 'auto' CHECK (precision_origin IN ('auto','curated','source')),
    place_class      TEXT,            -- source class that drove the classification
    lat              REAL,            -- representative point (WGS84)
    lon              REAL,
    radius_m         REAL,            -- approximate extent, for drawing uncertainty
    exists_edtf      TEXT,            -- when the place existed, e.g. '1811/1942' for a demolished square
    exists_earliest  TEXT,
    exists_latest    TEXT,
    note             TEXT
);

-- Dated administrative hierarchy. relation 'admin' = inside this administrative unit;
-- 'country' = belongs to this country. Several rows per place over time.
CREATE TABLE place_parent (
    place_id      TEXT NOT NULL REFERENCES place(id),
    parent_id     TEXT NOT NULL REFERENCES place(id),
    relation      TEXT NOT NULL CHECK (relation IN ('admin','country')),
    date_edtf     TEXT,                -- validity interval, NULL = undated
    date_earliest TEXT,
    date_latest   TEXT,
    source_id     TEXT REFERENCES source(id),
    PRIMARY KEY (place_id, parent_id, relation)
);
CREATE INDEX place_parent_parent ON place_parent(parent_id);

CREATE TABLE place_name (
    place_id      TEXT NOT NULL REFERENCES place(id),
    name          TEXT NOT NULL,
    lang          TEXT,
    date_edtf     TEXT,
    source_id     TEXT REFERENCES source(id),
    UNIQUE (place_id, name, lang)
);

CREATE TABLE place_geometry (
    place_id      TEXT NOT NULL REFERENCES place(id),
    geojson       TEXT NOT NULL,
    date_edtf     TEXT,
    source_id     TEXT REFERENCES source(id)
);

-- ---------------------------------------------------------------- artists
CREATE TABLE artist (
    id            TEXT PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('person','group','other')),
    display_name  TEXT NOT NULL,
    sort_name     TEXT,
    note          TEXT
);

CREATE TABLE artist_name (
    artist_id     TEXT NOT NULL REFERENCES artist(id),
    name          TEXT NOT NULL,
    lang          TEXT,
    name_type     TEXT NOT NULL CHECK (name_type IN
                    ('primary','alias','pseudonym','nickname','native','legal','sort')),
    date_edtf     TEXT,                -- when the name was in use
    source_id     TEXT REFERENCES source(id),
    UNIQUE (artist_id, name, lang, name_type)
);
CREATE INDEX artist_name_name ON artist_name(name);

-- ---------------------------------------------------------------- vocabularies
-- Genres from two schemes: 'melomundi' (curation/genres.toml, id mm:<key>) and 'wikidata'
-- (the artist's own P136 tags, id wd:Q…). An artist can have any number of either.
CREATE TABLE genre (
    id      TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    scheme  TEXT NOT NULL DEFAULT 'wikidata' CHECK (scheme IN ('melomundi','wikidata')),
    region  TEXT,
    origin  TEXT,
    wikidata TEXT,          -- melomundi genres: the Wikidata item(s) matched, ';'-separated
    match_status TEXT       -- confirmed (pinned), ok, inexact, partial (some parts unmatched), unresolved
);
CREATE TABLE instrument (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE language   (id TEXT PRIMARY KEY, name TEXT NOT NULL);

CREATE TABLE artist_genre (
    artist_id TEXT NOT NULL REFERENCES artist(id),
    genre_id  TEXT NOT NULL REFERENCES genre(id),
    source_id TEXT REFERENCES source(id),
    PRIMARY KEY (artist_id, genre_id)
);
CREATE TABLE artist_instrument (
    artist_id     TEXT NOT NULL REFERENCES artist(id),
    instrument_id TEXT NOT NULL REFERENCES instrument(id),
    source_id     TEXT REFERENCES source(id),
    PRIMARY KEY (artist_id, instrument_id)
);
CREATE TABLE artist_language (
    artist_id   TEXT NOT NULL REFERENCES artist(id),
    language_id TEXT NOT NULL REFERENCES language(id),
    usage       TEXT NOT NULL DEFAULT 'unknown' CHECK (usage IN ('native','spoken','sung','unknown')),
    source_id   TEXT REFERENCES source(id),
    PRIMARY KEY (artist_id, language_id, usage)
);

-- ---------------------------------------------------------------- connections between artists
-- Directed types (from -> to):
--   taught        teacher -> student
--   influenced    influence -> influenced artist
--   member_of     member -> group
--   accompanied   accompanist -> the artist accompanied
--   performed_work performer -> the author whose work they performed or recorded
--   arranged_work  arranger or orchestrator -> the author whose work they arranged (may be long after
--                  the author's death, so not a collaboration)
--   text_setting   composer -> the poet or writer whose text they set to music without the writer
--                  taking part (a lyricist working with the composer is collaborated)
-- Symmetric types (stored with from_id < to_id):
--   played_with   performed together without a shared credit (stage, tour, band, orchestra, session)
--   collaborated  worked on the same work together, both credited (co-wrote, lyricist and composer,
--                 produced, a recorded duet or credited featured artist)
--   related       family
-- Same mechanics as facts: hashed stable id, many sources, accepted/disputed/rejected,
-- optional place and EDTF date ("taught in Estácio, 1925/1930").
CREATE TABLE connection (
    id             TEXT PRIMARY KEY,
    type           TEXT NOT NULL CHECK (type IN
                     ('taught','influenced','member_of','accompanied','performed_work','arranged_work','text_setting','played_with',
                      'collaborated','related')),
    from_id        TEXT NOT NULL REFERENCES artist(id),
    to_id          TEXT NOT NULL REFERENCES artist(id),
    place_id       TEXT REFERENCES place(id),
    date_edtf      TEXT,
    date_earliest  TEXT,
    date_latest    TEXT,
    status         TEXT NOT NULL DEFAULT 'accepted'
                     CHECK (status IN ('accepted','disputed','rejected')),
    origin         TEXT NOT NULL CHECK (origin IN ('harvest','curated','both')),
    note           TEXT
);
CREATE INDEX connection_from ON connection(from_id);
CREATE INDEX connection_to   ON connection(to_id);

CREATE TABLE connection_source (
    connection_id TEXT NOT NULL REFERENCES connection(id),
    source_id     TEXT NOT NULL REFERENCES source(id),
    locator       TEXT NOT NULL DEFAULT '',
    quote         TEXT,
    stance        TEXT NOT NULL DEFAULT 'supports' CHECK (stance IN ('supports','refutes')),
    PRIMARY KEY (connection_id, source_id, locator)
);

-- ---------------------------------------------------------------- organisations
-- Escolas de samba, gharanas, academies and conservatories, radio stations, record
-- labels, orchestras, clubs (blocos, ranchos, sociedades). Their own located facts use
-- fact.subject_kind = 'organisation': formed (founding place/date), based (headquarters,
-- quadra, studio; dated, can move), dissolved. A gharana's 'formed' place is its town
-- of origin.
CREATE TABLE organisation (
    id      TEXT PRIMARY KEY,
    type    TEXT NOT NULL CHECK (type IN
              ('samba_school','gharana','academy','radio_station','record_label',
               'orchestra','club','other')),
    name    TEXT NOT NULL,
    note    TEXT
);
CREATE TABLE organisation_name (
    organisation_id TEXT NOT NULL REFERENCES organisation(id),
    name            TEXT NOT NULL,
    lang            TEXT,
    date_edtf       TEXT,
    source_id       TEXT REFERENCES source(id),
    UNIQUE (organisation_id, name, lang)
);

-- Artist <-> organisation, with a role:
--   member, founder, director, president, composer (e.g. ala de compositores), puxador,
--   mestre_de_bateria, passista, belongs_to (gharana), studied_at, taught_at,
--   employee (radio staff, orchestra), performer (radio cast, resident), signed_to
--   (record label), associated, other
CREATE TABLE affiliation (
    id               TEXT PRIMARY KEY,
    role             TEXT NOT NULL CHECK (role IN
                       ('member','founder','director','president','composer','puxador',
                        'mestre_de_bateria','passista','belongs_to','studied_at','taught_at',
                        'employee','performer','signed_to','associated','other')),
    artist_id        TEXT NOT NULL REFERENCES artist(id),
    organisation_id  TEXT NOT NULL REFERENCES organisation(id),
    place_id         TEXT REFERENCES place(id),
    date_edtf        TEXT,
    date_earliest    TEXT,
    date_latest      TEXT,
    status           TEXT NOT NULL DEFAULT 'accepted' CHECK (status IN ('accepted','disputed','rejected')),
    origin           TEXT NOT NULL CHECK (origin IN ('harvest','curated','both')),
    note             TEXT
);
CREATE INDEX affiliation_artist ON affiliation(artist_id);
CREATE INDEX affiliation_org    ON affiliation(organisation_id);
CREATE TABLE affiliation_source (
    affiliation_id TEXT NOT NULL REFERENCES affiliation(id),
    source_id      TEXT NOT NULL REFERENCES source(id),
    locator        TEXT NOT NULL DEFAULT '',
    quote          TEXT,
    stance         TEXT NOT NULL DEFAULT 'supports' CHECK (stance IN ('supports','refutes')),
    PRIMARY KEY (affiliation_id, source_id, locator)
);

-- Organisation -> organisation: part_of (a branch, a sub-gharana, a label imprint),
-- successor_of (an escola formed from an older bloco or rancho), split_from,
-- godchild_of (an escola and its escola-madrinha), offshoot_of (its escola-mãe).
CREATE TABLE organisation_link (
    id             TEXT PRIMARY KEY,
    type           TEXT NOT NULL CHECK (type IN ('part_of','successor_of','split_from','godchild_of','offshoot_of')),
    from_id        TEXT NOT NULL REFERENCES organisation(id),
    to_id          TEXT NOT NULL REFERENCES organisation(id),
    place_id       TEXT REFERENCES place(id),
    date_edtf      TEXT,
    date_earliest  TEXT,
    date_latest    TEXT,
    status         TEXT NOT NULL DEFAULT 'accepted' CHECK (status IN ('accepted','disputed','rejected')),
    origin         TEXT NOT NULL CHECK (origin IN ('harvest','curated','both')),
    note           TEXT
);
CREATE TABLE organisation_link_source (
    organisation_link_id TEXT NOT NULL REFERENCES organisation_link(id),
    source_id            TEXT NOT NULL REFERENCES source(id),
    locator              TEXT NOT NULL DEFAULT '',
    quote                TEXT,
    stance               TEXT NOT NULL DEFAULT 'supports' CHECK (stance IN ('supports','refutes')),
    PRIMARY KEY (organisation_link_id, source_id, locator)
);

-- ---------------------------------------------------------------- seed list
-- Popularity is not stored here: the app counts how often each artist is opened, in its own
-- store keyed by the stable artist id (wd:Q…, mm:…), so counts survive every rebuild of this database.

-- Musicians listed in curation/seed_musicians.csv and how each name was matched.
CREATE TABLE seed_musician (
    name         TEXT PRIMARY KEY,
    genres       TEXT,                    -- melomundi genre keys, ';'-separated
    artist_id    TEXT REFERENCES artist(id),
    status       TEXT NOT NULL,           -- confirmed, ok, ambiguous, inexact, unverified, unresolved, pending (not harvested yet)
    label        TEXT,
    description  TEXT,
    sitelinks    INTEGER,
    alternatives TEXT
);

-- ---------------------------------------------------------------- works and recordings
CREATE TABLE work      (id TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE recording (id TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE credit (
    subject_kind TEXT NOT NULL CHECK (subject_kind IN ('work','recording')),
    subject_id   TEXT NOT NULL,
    artist_id    TEXT NOT NULL REFERENCES artist(id),
    role         TEXT NOT NULL,       -- composer, lyricist, performer, an instrument, producer...
    source_id    TEXT REFERENCES source(id),
    PRIMARY KEY (subject_kind, subject_id, artist_id, role)
);

-- ---------------------------------------------------------------- the core: facts
-- One row per distinct claim. The id is a hash of (subject, role, place, date), so the
-- same claim from Wikidata, MusicBrainz and a curated file becomes one fact with three
-- sources. Conflicting claims about a single-valued role (two birth years, two
-- unrelated birthplaces) are marked 'disputed' automatically at build time.
CREATE TABLE fact (
    id             TEXT PRIMARY KEY,
    subject_kind   TEXT NOT NULL CHECK (subject_kind IN ('artist','organisation','work','recording','genre')),
    subject_id     TEXT NOT NULL,
    role           TEXT NOT NULL CHECK (role IN
                     ('born','died','formed','dissolved','origin','lived','active','based',
                      'studied','performed','recorded','composed','citizenship',
                      'originated','scene',        -- genres: where born; later key places
                      'about')),                   -- works: set in, about or named after the place
    place_id       TEXT REFERENCES place(id),      -- NULL = date known, place not
    date_edtf      TEXT,                           -- point or interval
    date_earliest  TEXT,
    date_latest    TEXT,
    status         TEXT NOT NULL DEFAULT 'accepted'
                     CHECK (status IN ('accepted','disputed','rejected')),
    origin         TEXT NOT NULL CHECK (origin IN ('harvest','curated','both')),
    note           TEXT
);
CREATE INDEX fact_subject ON fact(subject_kind, subject_id);
CREATE INDEX fact_place   ON fact(place_id);
CREATE INDEX fact_time    ON fact(date_earliest, date_latest);

CREATE TABLE fact_source (
    fact_id    TEXT NOT NULL REFERENCES fact(id),
    source_id  TEXT NOT NULL REFERENCES source(id),
    locator    TEXT NOT NULL DEFAULT '',    -- page, timestamp, URL fragment, property id
    quote      TEXT,                        -- supporting sentence, in the original language
    stance     TEXT NOT NULL DEFAULT 'supports' CHECK (stance IN ('supports','refutes')),
    PRIMARY KEY (fact_id, source_id, locator)
);

-- ---------------------------------------------------------------- external links
-- Photos, discographies and listening links come from outside; we store the keys.
CREATE TABLE external_id (
    entity_kind TEXT NOT NULL CHECK (entity_kind IN
                  ('artist','organisation','place','work','recording','genre','instrument','language')),
    entity_id   TEXT NOT NULL,
    authority   TEXT NOT NULL,   -- wikidata, musicbrainz, discogs, spotify, apple_music, deezer,
                                 -- youtube, commons_image, cravo_albin, ...
    value       TEXT NOT NULL,
    PRIMARY KEY (entity_kind, entity_id, authority, value)
);
CREATE INDEX external_id_lookup ON external_id(authority, value);

-- ---------------------------------------------------------------- views
-- Current administrative parent of each place: among undated or still-valid links,
-- the most specific parent (a state before the country it is also linked to).
CREATE VIEW place_current_parent AS
SELECT place_id, parent_id FROM (
    SELECT pp.place_id, pp.parent_id,
           ROW_NUMBER() OVER (PARTITION BY pp.place_id ORDER BY
               CASE p.precision WHEN 'site' THEN 0 WHEN 'neighbourhood' THEN 1 WHEN 'locality' THEN 2
                    WHEN 'region' THEN 3 WHEN 'country' THEN 4 ELSE 5 END,
               pp.date_earliest DESC, pp.parent_id) AS n
      FROM place_parent pp JOIN place p ON p.id = pp.parent_id
     WHERE pp.relation = 'admin' AND (pp.date_latest IS NULL OR pp.date_latest >= date('now'))
) WHERE n = 1;

-- Facts to draw: accepted or disputed, with a point (own coordinates or the nearest
-- ancestor's; coord_from_ancestor > 0 means the point is borrowed) and a radius.
CREATE VIEW fact_map AS
SELECT f.*, p.name AS place_name, p.precision,
       COALESCE(p.lat, p1.lat, p2.lat, p3.lat) AS lat,
       COALESCE(p.lon, p1.lon, p2.lon, p3.lon) AS lon,
       COALESCE(p.radius_m, p1.radius_m, p2.radius_m, p3.radius_m) AS radius_m,
       CASE WHEN p.lat  IS NOT NULL THEN 0 WHEN p1.lat IS NOT NULL THEN 1
            WHEN p2.lat IS NOT NULL THEN 2 WHEN p3.lat IS NOT NULL THEN 3 END AS coord_from_ancestor
  FROM fact f
  JOIN place p ON p.id = f.place_id
  LEFT JOIN place_current_parent c1 ON c1.place_id = p.id   LEFT JOIN place p1 ON p1.id = c1.parent_id
  LEFT JOIN place_current_parent c2 ON c2.place_id = p1.id  LEFT JOIN place p2 ON p2.id = c2.parent_id
  LEFT JOIN place_current_parent c3 ON c3.place_id = p2.id  LEFT JOIN place p3 ON p3.id = c3.parent_id
 WHERE f.status IN ('accepted','disputed');

-- Life dates derived from facts: the most precise non-rejected value, accepted before disputed.
CREATE VIEW artist_life AS
SELECT a.id AS artist_id, a.display_name,
       (SELECT date_edtf FROM fact WHERE subject_kind='artist' AND subject_id=a.id
          AND role IN ('born','formed') AND date_edtf IS NOT NULL AND status!='rejected'
        ORDER BY status='disputed', julianday(date_latest)-julianday(date_earliest) LIMIT 1) AS start_edtf,
       (SELECT date_edtf FROM fact WHERE subject_kind='artist' AND subject_id=a.id
          AND role IN ('died','dissolved') AND date_edtf IS NOT NULL AND status!='rejected'
        ORDER BY status='disputed', julianday(date_latest)-julianday(date_earliest) LIMIT 1) AS end_edtf
  FROM artist a;

-- An anchor point for each artist: the most precise accepted birth/formation place
-- that has a point (own or borrowed from a parent).
CREATE VIEW artist_anchor AS
SELECT subject_id AS artist_id, place_id, place_name, precision, lat, lon FROM (
    SELECT fm.*, ROW_NUMBER() OVER (PARTITION BY fm.subject_id ORDER BY
               CASE fm.precision WHEN 'site' THEN 0 WHEN 'neighbourhood' THEN 1 WHEN 'locality' THEN 2
                    WHEN 'region' THEN 3 WHEN 'country' THEN 4 ELSE 5 END,
               fm.status = 'disputed', fm.id) AS n
      FROM fact_map fm
     WHERE fm.subject_kind = 'artist' AND fm.role IN ('born','formed') AND fm.lat IS NOT NULL
) WHERE n = 1;

-- Connections to draw: the connection's own place if it has one, otherwise an arc
-- between the two artists' anchors.
CREATE VIEW connection_map AS
SELECT c.*, a1.display_name AS from_name, a2.display_name AS to_name,
       p.name AS place_name, p.lat AS place_lat, p.lon AS place_lon,
       f.lat AS from_lat, f.lon AS from_lon, t.lat AS to_lat, t.lon AS to_lon
  FROM connection c
  JOIN artist a1 ON a1.id = c.from_id
  JOIN artist a2 ON a2.id = c.to_id
  LEFT JOIN place p ON p.id = c.place_id
  LEFT JOIN artist_anchor f ON f.artist_id = c.from_id
  LEFT JOIN artist_anchor t ON t.artist_id = c.to_id
 WHERE c.status IN ('accepted','disputed');

-- A point for each organisation: its current base if known, otherwise where it was formed.
CREATE VIEW organisation_anchor AS
SELECT subject_id AS organisation_id, role, place_id, place_name, precision, lat, lon FROM (
    SELECT fm.*, ROW_NUMBER() OVER (PARTITION BY fm.subject_id ORDER BY
               fm.role != 'based', fm.date_latest IS NOT NULL, fm.date_latest DESC,
               CASE fm.precision WHEN 'site' THEN 0 WHEN 'neighbourhood' THEN 1 WHEN 'locality' THEN 2
                    WHEN 'region' THEN 3 WHEN 'country' THEN 4 ELSE 5 END, fm.id) AS n
      FROM fact_map fm
     WHERE fm.subject_kind = 'organisation' AND fm.role IN ('based','formed') AND fm.lat IS NOT NULL
) WHERE n = 1;

-- Affiliations to draw: the affiliation's own place, or a line from the artist's anchor
-- to the organisation's.
CREATE VIEW affiliation_map AS
SELECT af.*, a.display_name AS artist_name, o.name AS organisation_name, o.type AS organisation_type,
       p.name AS place_name, p.lat AS place_lat, p.lon AS place_lon,
       aa.lat AS artist_lat, aa.lon AS artist_lon, oa.lat AS org_lat, oa.lon AS org_lon
  FROM affiliation af
  JOIN artist a ON a.id = af.artist_id
  JOIN organisation o ON o.id = af.organisation_id
  LEFT JOIN place p ON p.id = af.place_id
  LEFT JOIN artist_anchor aa ON aa.artist_id = af.artist_id
  LEFT JOIN organisation_anchor oa ON oa.organisation_id = af.organisation_id
 WHERE af.status IN ('accepted','disputed');

-- Where each Melomundi genre was born, and its later key places, on the map.
CREATE VIEW genre_map AS
SELECT g.id AS genre_id, g.name AS genre, m.role, m.date_edtf, m.date_earliest, m.date_latest,
       m.status, m.origin, m.place_id, m.place_name, m.precision, m.lat, m.lon, m.radius_m
  FROM fact_map m
  JOIN genre g ON g.id = m.subject_id
 WHERE m.subject_kind = 'genre';

-- Each artist's places in order, for migration routes: birth/formation first, death/dissolution
-- last, the rest by date. Undated middle stops have no position in the sequence (seq IS NULL).
CREATE VIEW artist_route AS
SELECT m.subject_id AS artist_id, m.role, m.place_id, m.place_name, m.precision, m.lat, m.lon,
       m.date_edtf, m.date_earliest, m.date_latest, m.status, m.origin,
       CASE WHEN m.role IN ('born','formed') THEN 0 WHEN m.role IN ('died','dissolved') THEN 2 ELSE 1 END AS phase,
       CASE WHEN m.role IN ('born','formed','died','dissolved') OR m.date_earliest IS NOT NULL
            THEN ROW_NUMBER() OVER (PARTITION BY m.subject_id
                   ORDER BY CASE WHEN m.role IN ('born','formed') THEN 0 WHEN m.role IN ('died','dissolved') THEN 2 ELSE 1 END,
                            m.date_earliest IS NULL, m.date_earliest, m.place_id) END AS seq
  FROM fact_map m
 WHERE m.subject_kind = 'artist' AND m.lat IS NOT NULL
   AND m.role IN ('born','formed','lived','active','based','studied','died','dissolved');

-- ---------------------------------------------------------------- concerts, tours, festivals
CREATE TABLE event (
    id              TEXT PRIMARY KEY,                 -- wd:Q…, or a source's own id (setlist.fm, MusicBrainz)
    kind            TEXT NOT NULL CHECK (kind IN ('concert','tour','festival','residency','other')),
    title           TEXT,
    venue_place_id  TEXT REFERENCES place(id),
    date_edtf       TEXT,
    date_earliest   TEXT,
    date_latest     TEXT,
    part_of         TEXT,                             -- the tour or festival a concert belongs to
    landmark        INTEGER NOT NULL DEFAULT 0,       -- 1 = on the landmark gigs list
    landmark_reason TEXT,
    source_id       TEXT REFERENCES source(id)
);
CREATE INDEX event_time ON event(date_earliest, date_latest);
CREATE TABLE event_performer (
    event_id   TEXT NOT NULL REFERENCES event(id),
    artist_id  TEXT NOT NULL REFERENCES artist(id),
    source_id  TEXT REFERENCES source(id),
    PRIMARY KEY (event_id, artist_id)
);

-- The landmark gigs, with performers and where they happened.
CREATE VIEW landmark_gigs AS
SELECT e.id AS event_id, e.kind, e.title, e.date_edtf, e.landmark_reason, e.venue_place_id,
       p.name AS venue, p.lat, p.lon,
       (SELECT GROUP_CONCAT(a.display_name, '; ') FROM event_performer ep JOIN artist a ON a.id = ep.artist_id
         WHERE ep.event_id = e.id) AS performers
  FROM event e LEFT JOIN place p ON p.id = e.venue_place_id
 WHERE e.landmark = 1;
