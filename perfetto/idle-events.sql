-- Export with Trace Processor; integer nanoseconds, one row per transition.
-- Retain bounds and loss status so the report never invents an initial state.
SELECT
  c.ts AS ts,
  t.cpu AS cpu,
  CAST(c.value AS INT) AS state,
  b.start_ts AS trace_start_ns,
  b.end_ts AS trace_end_ns,
  (SELECT COALESCE(SUM(value), 0) FROM stats
   WHERE severity = 'data_loss' AND value > 0) AS data_loss
FROM counter AS c
JOIN cpu_counter_track AS t ON c.track_id = t.id
CROSS JOIN trace_bounds AS b
WHERE t.name = 'cpuidle'
ORDER BY t.cpu, c.ts, c.id;
