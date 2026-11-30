"""Conservative, event-driven power-factor trace configuration."""
EVENTS = (
    'power/cpu_idle', 'power/cpu_frequency', 'power/cpu_frequency_limits',
    'power/suspend_resume', 'sched/sched_switch', 'sched/sched_waking',
    'sched/sched_wakeup_new', 'sched/sched_migrate_task', 'sched/sched_process_exit',
    'sched/sched_process_free', 'task/task_newtask', 'task/task_rename',
    'irq/irq_handler_entry', 'irq/irq_handler_exit', 'irq/softirq_entry',
    'irq/softirq_exit', 'irq/softirq_raise', 'thermal/thermal_temperature',
    'thermal/cdev_update', 'power/clock_set_rate',
)
DETAIL_EVENTS = ('workqueue/workqueue_execute_start', 'workqueue/workqueue_execute_end',
                 'timer/hrtimer_expire_entry', 'timer/hrtimer_expire_exit')


def make_config(duration=60, detail=False, pmu=False):
    events = EVENTS + (DETAIL_EVENTS if detail else ())
    lines = ['duration_ms: %d' % round(duration * 1000),
             'buffers { size_kb: 65536 fill_policy: DISCARD }',
             'write_into_file: true', 'file_write_period_ms: 1000',
             'data_sources { config { name: "linux.ftrace" ftrace_config {']
    lines += ['ftrace_events: "%s"' % event for event in events]
    lines += ['} } }',
              'data_sources { config { name: "linux.process_stats" process_stats_config { scan_all_processes_on_start: true } } }',
              'data_sources { config { name: "linux.system_info" } }',
              'data_sources { config { name: "linux.sys_stats" sys_stats_config {',
              'cpufreq_period_ms: 250', 'devfreq_period_ms: 250',
              'stat_period_ms: 1000', 'stat_counters: STAT_CPU_TIMES',
              'stat_counters: STAT_IRQ_COUNTS', 'stat_counters: STAT_SOFTIRQ_COUNTS',
              '} } }',
              'data_sources { config { name: "android.power" android_power_config {',
              'battery_poll_ms: 1000', 'battery_counters: BATTERY_COUNTER_CURRENT',
              'battery_counters: BATTERY_COUNTER_VOLTAGE', 'collect_power_rails: true',
              '} } }']
    if pmu:
        lines += ['data_sources { config { name: "linux.perf" perf_event_config {',
                  'timebase { frequency: 99 counter: SW_CPU_CLOCK timestamp_clock: PERF_CLOCK_MONOTONIC }',
                  'followers { counter: HW_CPU_CYCLES }', 'followers { counter: HW_INSTRUCTIONS }',
                  '} } }']
    return '\n'.join(lines) + '\n'
