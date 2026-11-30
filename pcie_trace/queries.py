"""Queries use base Trace Processor tables rather than optional SQL modules."""
QUERIES = {
    'bounds': 'SELECT start_ts,end_ts FROM trace_bounds',
    'stats': "SELECT name,idx,severity,value FROM stats WHERE value != 0 AND severity IN ('data_loss','error')",
    'clocks': "SELECT ts,clock_value,clock_name FROM clock_snapshot WHERE clock_name = 'BOOTTIME' ORDER BY ts",
    'cpus': 'SELECT cpu FROM cpu ORDER BY cpu',
    'counters': '''SELECT c.ts,c.track_id,c.value,t.name,t.type,t.unit,ct.cpu
        FROM counter c JOIN counter_track t ON c.track_id=t.id
        LEFT JOIN cpu_counter_track ct ON ct.id=t.id ORDER BY c.track_id,c.ts,c.id''',
    'sched': '''SELECT s.ts,s.dur,s.cpu,s.utid,t.tid,t.name AS thread,p.name AS process,s.end_state
        FROM sched_slice s LEFT JOIN thread t ON t.utid=s.utid
        LEFT JOIN process p ON p.upid=t.upid ORDER BY s.cpu,s.ts''',
    'threads': '''SELECT s.ts,s.dur,s.cpu,s.utid,t.tid,t.name AS thread,p.name AS process,
        s.state,s.io_wait,s.blocked_function,s.waker_utid
        FROM thread_state s LEFT JOIN thread t ON t.utid=s.utid
        LEFT JOIN process p ON p.upid=t.upid ORDER BY s.utid,s.ts''',
    'events': '''SELECT ts,cpu,name,
        extract_arg(arg_set_id,'name') AS detail,
        extract_arg(arg_set_id,'comm') AS comm,
        extract_arg(arg_set_id,'pid') AS pid,
        extract_arg(arg_set_id,'target_cpu') AS target_cpu,
        extract_arg(arg_set_id,'orig_cpu') AS orig_cpu,
        extract_arg(arg_set_id,'dest_cpu') AS dest_cpu,
        extract_arg(arg_set_id,'irq') AS irq,
        extract_arg(arg_set_id,'vec') AS vec,
        extract_arg(arg_set_id,'function') AS function,
        extract_arg(arg_set_id,'action') AS action,
        extract_arg(arg_set_id,'start') AS start
        FROM ftrace_event WHERE name IN (
        'irq_handler_entry','irq_handler_exit','softirq_entry','softirq_exit','softirq_raise',
        'sched_waking','sched_wakeup_new','sched_migrate_task','suspend_resume',
        'workqueue_execute_start','workqueue_execute_end','hrtimer_expire_entry','hrtimer_expire_exit')
        ORDER BY ts,id''',
}
