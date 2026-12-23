CREATE TABLE folders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, name_key TEXT NOT NULL,
  path TEXT NOT NULL,
  previous_path TEXT,                       -- the path at the last complete scan; a second change keeps it
  active INTEGER NOT NULL DEFAULT 1,        -- 0 = removed, kept while missing items refer to it
  state TEXT NOT NULL,                      -- ok | unavailable
  state_detail TEXT, last_scan_at TEXT) STRICT;
CREATE TABLE items(                         -- one content; identical files share one item
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content_hash BLOB UNIQUE,                 -- NULL until the first hash
  revision INTEGER NOT NULL DEFAULT 1,
  media_type TEXT NOT NULL,                 -- photo | video
  name TEXT NOT NULL, name_sort TEXT NOT NULL,
  taken_at TEXT NOT NULL,
  taken_from TEXT NOT NULL,                 -- metadata | mtime
  width INTEGER, height INTEGER, duration_ms INTEGER,
  probe_json TEXT, error TEXT,
  missing_since TEXT, created_at TEXT NOT NULL) STRICT;
CREATE TABLE item_redirects(                -- the old id of a merged item
  old_id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id)) STRICT;
CREATE TABLE files(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id INTEGER NOT NULL REFERENCES items(id),
  folder_id INTEGER NOT NULL REFERENCES folders(id),
  rel_path TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  present INTEGER NOT NULL DEFAULT 1) STRICT;
CREATE TABLE tags(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE) STRICT;
CREATE TABLE item_tags(
  item_id INTEGER NOT NULL REFERENCES items(id), tag_id INTEGER NOT NULL REFERENCES tags(id),
  origin TEXT NOT NULL DEFAULT 'manual', created_at TEXT NOT NULL,
  PRIMARY KEY(item_id, tag_id)) STRICT, WITHOUT ROWID;
CREATE TABLE albums(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
  kind TEXT NOT NULL,                       -- manual | query
  query TEXT, created_at TEXT NOT NULL) STRICT;
CREATE TABLE album_items(
  album_id INTEGER NOT NULL REFERENCES albums(id) ON DELETE CASCADE,
  item_id INTEGER NOT NULL REFERENCES items(id), added_at TEXT NOT NULL,
  PRIMARY KEY(album_id, item_id)) STRICT, WITHOUT ROWID;
CREATE TABLE cache_entries(
  id INTEGER PRIMARY KEY AUTOINCREMENT,     -- it names a folder, which must not be used again
  item_id INTEGER NOT NULL REFERENCES items(id),
  revision INTEGER NOT NULL,
  kind TEXT NOT NULL,                       -- display | remux | hls
  profile TEXT NOT NULL,
  state TEXT NOT NULL,                      -- partial | complete | deleting
  bytes INTEGER NOT NULL, reserved_bytes INTEGER NOT NULL, last_watched_at TEXT NOT NULL
  ) STRICT;
CREATE TABLE jobs(                          -- a successful job row is deleted
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, dedupe_key TEXT NOT NULL,
  priority INTEGER NOT NULL, payload TEXT NOT NULL,
  state TEXT NOT NULL,                      -- queued | running | failed | cancelled
  progress REAL, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT) STRICT;
CREATE TABLE scan_issues(
  id INTEGER PRIMARY KEY, folder_id INTEGER REFERENCES folders(id), rel_path TEXT,
  kind TEXT NOT NULL, detail TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL) STRICT;

-- The two sort orders. The last columns are for filters, so that a view does not read the table.
CREATE INDEX items_by_date ON items(missing_since, taken_at, id, media_type);
CREATE INDEX items_by_name ON items(missing_since, name_sort, id, media_type, taken_at);
-- Partial, because a missing file can leave its old path to a new file.
CREATE UNIQUE INDEX files_present_path ON files(folder_id, rel_path) WHERE present = 1;
-- With item_id, so that a folder filter does not read the table. A list in the order of item_id is
-- made in half the time, which matters for a whole source folder.
CREATE INDEX files_present_folder ON files(folder_id, item_id) WHERE present = 1;
CREATE INDEX files_present_items ON files(folder_id, rel_path, item_id) WHERE present = 1;
CREATE INDEX files_missing_path ON files(folder_id, rel_path, item_id) WHERE present = 0;
CREATE INDEX files_by_item ON files(item_id);
CREATE INDEX files_by_size ON files(size);
CREATE INDEX item_redirects_by_item ON item_redirects(item_id);
CREATE UNIQUE INDEX folders_active_name ON folders(name_key) WHERE active = 1;
CREATE UNIQUE INDEX cache_entries_current ON cache_entries(item_id, revision, kind, profile) WHERE state <> 'deleting';
CREATE INDEX item_tags_by_tag ON item_tags(tag_id, item_id);
CREATE INDEX album_items_by_item ON album_items(item_id);
-- At most one queued or running job for each key.
CREATE UNIQUE INDEX jobs_active_key ON jobs(dedupe_key) WHERE state IN ('queued', 'running');
CREATE INDEX jobs_failed_key ON jobs(dedupe_key) WHERE state = 'failed';
-- kind comes first, so that the search for one lane can pass a large backlog of another lane.
CREATE INDEX jobs_next ON jobs(state, kind, priority, id);
