-- Melomundi core schema (SQLite; ports to Postgres/PostGIS without structural change)
--
-- Design rules
-- 1. Every geographic claim is a row in located_fact, never a column on artist.
--    Born, formed, lived, active, recorded, composed all share one shape:
--    subject + role + place + date range + source + confidence.
-- 2. Every place carries a precision level. A fact is only as precise as its place.
--    Never pin a city-level fact to a street: if the source says "Rio", the fact
--    points at the Rio place row, not at a guessed neighbourhood.
-- 3. Places are hierarchical (parent_id) and time-bound (names, geometry and
--    existence all have validity ranges), so the timescale can show the city
--    as it was.
-- 4. Every fact cites a source row. Manual curation is first-class, not a patch.
-- 5. Dates keep their precision (day/month/year/decade/century) and can be circa.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- sources
CREATE TABLE source (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN
                    ('wikidata','musicbrainz','discogs','manual','publication',
                     'archive','interview','liner_notes','web')),
    citation      TEXT NOT NULL,          -- URL, or full bibliographic citation
    retrieved_at  TEXT,                   -- ISO date
    note          TEXT,
    UNIQUE (kind, citation)
);

-- ---------------------------------------------------------------- places
-- precision: site < neighbourhood < locality < region < country
--   site          building, venue, studio, street address, hospital
--   neighbourhood sub-city unit: bairro, barrio, quarter, suburb, ward, favela
--   locality      city, town, village, municipality
--   region        state, province, county, island
--   country       sovereign or historical country
CREATE TABLE place (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,          -- current/canonical name
    precision     TEXT NOT NULL CHECK (precision IN
                    ('site','neighbourhood','locality','region','country','unknown')),
    place_class   TEXT,                   -- source class, e.g. 'neighborhood of Rio de Janeiro'
    lat           REAL,                   -- representative point (WGS84)
    lon           REAL,
    coord_source_id INTEGER REFERENCES source(id),
    parent_id     INTEGER REFERENCES place(id),   -- next administrative level up
    country_id    INTEGER REFERENCES place(id),
    valid_from    TEXT,                   -- when the place came into existence
    valid_to      TEXT,                   -- demolished / abolished / merged
    note          TEXT
);
CREATE INDEX place_parent ON place(parent_id);

-- Historical and multilingual names ("Praça Onze", "Smyrna"/"İzmir", "Bombay"/"Mumbai")
CREATE TABLE place_name (
    place_id      INTEGER NOT NULL REFERENCES place(id),
    name          TEXT NOT NULL,
    lang          TEXT,
    valid_from    TEXT,
    valid_to      TEXT,
    source_id     INTEGER REFERENCES source(id),
    UNIQUE (place_id, name, lang, valid_from)
);

-- Boundaries over time (GeoJSON geometry), e.g. a neighbourhood before and after redevelopment
CREATE TABLE place_geometry (
    id            INTEGER PRIMARY KEY,
    place_id      INTEGER NOT NULL REFERENCES place(id),
    geojson       TEXT NOT NULL,
    valid_from    TEXT,
    valid_to      TEXT,
    source_id     INTEGER REFERENCES source(id)
);

-- ---------------------------------------------------------------- artists
CREATE TABLE artist (
    id              INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('person','group','other')),
    display_name    TEXT NOT NULL,
    sort_name       TEXT,
    start_date      TEXT,                 -- birth (person) or formation (group)
    start_precision TEXT CHECK (start_precision IN ('day','month','year','decade','century')),
    end_date        TEXT,                 -- death or dissolution
    end_precision   TEXT CHECK (end_precision IN ('day','month','year','decade','century')),
    note            TEXT
);

CREATE TABLE artist_name (
    artist_id     INTEGER NOT NULL REFERENCES artist(id),
    name          TEXT NOT NULL,
    lang          TEXT,
    name_type     TEXT NOT NULL CHECK (name_type IN
                    ('primary','alias','pseudonym','nickname','native','legal','sort')),
    source_id     INTEGER REFERENCES source(id),
    UNIQUE (artist_id, name, lang, name_type)
);
CREATE INDEX artist_name_name ON artist_name(name);

-- Group membership, with dates (who was in the band when, and where)
CREATE TABLE membership (
    group_id      INTEGER NOT NULL REFERENCES artist(id),
    member_id     INTEGER NOT NULL REFERENCES artist(id),
    start_date    TEXT, end_date TEXT,
    source_id     INTEGER REFERENCES source(id)
);

-- ---------------------------------------------------------------- vocabularies
CREATE TABLE genre (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, parent_id INTEGER REFERENCES genre(id)
);
CREATE TABLE instrument (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE language   (id INTEGER PRIMARY KEY, name TEXT NOT NULL, iso639 TEXT);

CREATE TABLE artist_genre (
    artist_id INTEGER NOT NULL REFERENCES artist(id),
    genre_id  INTEGER NOT NULL REFERENCES genre(id),
    source_id INTEGER REFERENCES source(id),
    PRIMARY KEY (artist_id, genre_id)
);
CREATE TABLE artist_instrument (
    artist_id     INTEGER NOT NULL REFERENCES artist(id),
    instrument_id INTEGER NOT NULL REFERENCES instrument(id),
    source_id     INTEGER REFERENCES source(id),
    PRIMARY KEY (artist_id, instrument_id)
);
CREATE TABLE artist_language (
    artist_id   INTEGER NOT NULL REFERENCES artist(id),
    language_id INTEGER NOT NULL REFERENCES language(id),
    usage       TEXT NOT NULL DEFAULT 'unknown' CHECK (usage IN ('native','spoken','sung','unknown')),
    source_id   INTEGER REFERENCES source(id),
    PRIMARY KEY (artist_id, language_id, usage)
);

-- ---------------------------------------------------------------- works and recordings
CREATE TABLE work (               -- a composition
    id INTEGER PRIMARY KEY, title TEXT NOT NULL,
    date TEXT, date_precision TEXT
);
CREATE TABLE recording (          -- a recorded performance (or release, when that is all that is known)
    id INTEGER PRIMARY KEY, title TEXT NOT NULL,
    date TEXT, date_precision TEXT
);
CREATE TABLE credit (             -- who did what on a work or recording
    subject_kind TEXT NOT NULL CHECK (subject_kind IN ('work','recording')),
    subject_id   INTEGER NOT NULL,
    artist_id    INTEGER NOT NULL REFERENCES artist(id),
    role         TEXT NOT NULL,   -- composer, lyricist, performer, instrument name, producer...
    source_id    INTEGER REFERENCES source(id)
);

-- ---------------------------------------------------------------- the core: located facts
CREATE TABLE located_fact (
    id              INTEGER PRIMARY KEY,
    subject_kind    TEXT NOT NULL CHECK (subject_kind IN ('artist','work','recording')),
    subject_id      INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN
                      ('born','died','formed','dissolved','origin','lived','active',
                       'studied','performed','recorded','composed','citizenship')),
    place_id        INTEGER NOT NULL REFERENCES place(id),
    start_date      TEXT,
    start_precision TEXT,
    end_date        TEXT,
    end_precision   TEXT,
    circa           INTEGER NOT NULL DEFAULT 0,
    confidence      TEXT NOT NULL DEFAULT 'stated'
                      CHECK (confidence IN ('stated','probable','possible','disputed')),
    source_id       INTEGER REFERENCES source(id),
    note            TEXT
);
CREATE INDEX located_fact_subject ON located_fact(subject_kind, subject_id);
CREATE INDEX located_fact_place   ON located_fact(place_id);

-- ---------------------------------------------------------------- external links
-- Photos, discographies and listening links come from outside; we store the keys.
-- authority: wikidata, musicbrainz, discogs, spotify, apple_music, deezer, youtube,
--            commons_image, cravo_albin, ...
CREATE TABLE external_id (
    entity_kind TEXT NOT NULL CHECK (entity_kind IN
                  ('artist','place','work','recording','genre','instrument','language')),
    entity_id   INTEGER NOT NULL,
    authority   TEXT NOT NULL,
    value       TEXT NOT NULL,
    PRIMARY KEY (entity_kind, entity_id, authority, value)
);
CREATE INDEX external_id_lookup ON external_id(authority, value);

-- ---------------------------------------------------------------- convenience view
-- One row per located fact with a map point. If the place has no coordinates of its
-- own, the nearest ancestor's are used (coord_from_ancestor > 0) but the fact keeps
-- its true precision, so the UI can draw it as an area rather than a pin.
CREATE VIEW fact_map AS
SELECT f.*, p.name AS place_name, p.precision,
       COALESCE(p.lat, p1.lat, p2.lat, p3.lat) AS lat,
       COALESCE(p.lon, p1.lon, p2.lon, p3.lon) AS lon,
       CASE WHEN p.lat  IS NOT NULL THEN 0 WHEN p1.lat IS NOT NULL THEN 1
            WHEN p2.lat IS NOT NULL THEN 2 WHEN p3.lat IS NOT NULL THEN 3 END AS coord_from_ancestor
  FROM located_fact f
  JOIN place p       ON p.id  = f.place_id
  LEFT JOIN place p1 ON p1.id = p.parent_id
  LEFT JOIN place p2 ON p2.id = p1.parent_id
  LEFT JOIN place p3 ON p3.id = p2.parent_id;
