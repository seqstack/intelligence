-- Raster banners (renderer 'image'): a re-encoded WebP painted by a local image model.
ALTER TABLE topic_banner ADD COLUMN image bytea;
ALTER TABLE topic_banner ADD COLUMN prompt text;  -- the prompt Claude wrote for the image model
ALTER TABLE topic_banner ADD COLUMN image_type text CHECK (image_type IN ('image/webp'));
ALTER TABLE topic_banner ADD CONSTRAINT topic_banner_has_art
    CHECK ((renderer = 'svg' AND svg IS NOT NULL) OR (renderer = 'image' AND image IS NOT NULL));
