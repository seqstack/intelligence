-- The owner asked for a banner on this page, whatever its place in the wiki.
ALTER TABLE topic ADD COLUMN banner_wanted boolean NOT NULL DEFAULT false;
