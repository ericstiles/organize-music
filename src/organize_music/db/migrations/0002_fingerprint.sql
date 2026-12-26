-- 0002_fingerprint.sql -- Chromaprint acoustic fingerprint columns on files.
--
-- A fingerprint is encoding-robust (unlike a payload hash): the same
-- recording re-encoded at another bitrate or container still matches, so it
-- is the basis for grouping similar fingerprints (hpg.7) and reporting
-- "likely duplicates" (hpg.9). The fingerprint job (hpg.5) writes it.
--
-- The three columns mirror the hash-stamp pattern: a value plus its
-- (size, mtime_ns) validity stamp. A file whose size or mtime changed no
-- longer matches its stored fingerprint, so it must be recomputed. All
-- three are nullable with no default: rows present before 0002 applied
-- carry NULL until the fingerprint job runs. The fingerprint is stored
-- independently of audio_hash/hash_kind, so no CHECK couples them.
--
-- Forward-only: plain ALTER TABLE ... ADD COLUMN statements; SQLite adds
-- the columns without rebuilding the table, so nothing has to be removed.

ALTER TABLE files ADD COLUMN fingerprint TEXT;
ALTER TABLE files ADD COLUMN fingerprint_size INTEGER;
ALTER TABLE files ADD COLUMN fingerprint_mtime_ns INTEGER;
