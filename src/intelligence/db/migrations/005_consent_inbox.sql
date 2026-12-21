-- Pending consent for seeded historical context is a decision; list it in the inbox (backfill).
INSERT INTO inbox_item (workspace_id, kind, object_type, object_id, title, detail)
SELECT sc.workspace_id, 'consent', 'seed_context', sc.id, 'Use your earlier notes in ' || w.name || '?', '{}'::jsonb
FROM seed_context sc JOIN workspace w ON w.id = sc.workspace_id WHERE sc.consent = 'pending'
  AND NOT EXISTS (SELECT 1 FROM inbox_item i WHERE i.kind = 'consent' AND i.object_id = sc.id);
