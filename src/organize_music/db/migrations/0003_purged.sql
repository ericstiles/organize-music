-- 0003_purged.sql -- The purged_at marker: a parked (purged-original) row.
--
-- PLAN 6.9: the tool never deletes a library file; anything it replaces goes
-- to the purge folder, and the owner empties it by hand. A committed purge
-- move (a move whose dst_root is 'purge') parks the file in the purge folder
-- mirroring its relative path, but the schema had no way to say so: the row
-- stayed 'present' with the mirrored path, so the next scan flipped it to
-- 'missing' (organize_music-2yq) and the purged original surfaced on the
-- Drift page, where "forget" would destroy the record.
--
-- The parked representation keeps the row's 'gone' shape -- status 'gone',
-- path and path_key NULL (the existing CHECKs force all three together;
-- yielding the path_key, invariant I1, frees the library's collision
-- namespace so a new library file at the same relative path is 'discovered'
-- instead of colliding with, or being reattached to, the parked row) -- and
-- sets purged_at. last_path keeps the relative path (the file sits at
-- purge_dir/last_path, PLAN 6.9). A 'gone' row without purged_at is a
-- forgotten record, exactly as before. The marker lets the byte-exact
-- restore (organize_music-2ft.1), the Drift "not found" mark and the
-- purge-size banner (organize_music-l2z.3) select parked rows.
--
-- The partial index serves those parked-row queries on a 100k-row table.
-- Forward-only: ALTER TABLE ADD COLUMN plus a new index; nothing is removed.

ALTER TABLE files ADD COLUMN purged_at TEXT;
CREATE INDEX files_purged ON files(purged_at) WHERE purged_at IS NOT NULL;
