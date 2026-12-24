-- Optional idempotent synthetic records for demonstrations.
-- The smoke- prefix keeps seeded events out of productivity metrics.
INSERT INTO tasks (tenant_id, created_by_subject_id, title, description, priority, status, due_date)
SELECT '__DEFAULT_TENANT_ID__'::uuid, '__BOOTSTRAP_SUBJECT_ID__'::uuid,
       'smoke-demo-Submit weekly report', 'Summarize completed work and next steps',
       'high', 'pending', CURRENT_DATE + 2
WHERE NOT EXISTS (
  SELECT 1 FROM tasks
  WHERE tenant_id = '__DEFAULT_TENANT_ID__'::uuid
    AND created_by_subject_id = '__BOOTSTRAP_SUBJECT_ID__'::uuid
    AND title = 'smoke-demo-Submit weekly report'
);

INSERT INTO notes (tenant_id, created_by_subject_id, title, content, tags, embedding)
SELECT
  '__DEFAULT_TENANT_ID__'::uuid, '__BOOTSTRAP_SUBJECT_ID__'::uuid,
  'smoke-demo-Focus routine',
  'Silence notifications, choose one important task, and work without interruptions for 45 minutes.',
  'productivity,focus',
  google_ml.text_embedding(
    '__EMBEDDING_MODEL__',
    'Focus routine Silence notifications, choose one important task, and work without interruptions for 45 minutes.'
  )::vector
WHERE NOT EXISTS (
  SELECT 1 FROM notes
  WHERE tenant_id = '__DEFAULT_TENANT_ID__'::uuid
    AND created_by_subject_id = '__BOOTSTRAP_SUBJECT_ID__'::uuid
    AND title = 'smoke-demo-Focus routine'
);

INSERT INTO events (tenant_id, created_by_subject_id, title, date, time, duration_minutes, description)
SELECT '__DEFAULT_TENANT_ID__'::uuid, '__BOOTSTRAP_SUBJECT_ID__'::uuid,
       'smoke-demo-Weekly planning session', CURRENT_DATE + 1, TIME '14:00', 30,
       'Review priorities for the coming week'
WHERE NOT EXISTS (
  SELECT 1 FROM events
  WHERE tenant_id = '__DEFAULT_TENANT_ID__'::uuid
    AND created_by_subject_id = '__BOOTSTRAP_SUBJECT_ID__'::uuid
    AND title = 'smoke-demo-Weekly planning session'
);
