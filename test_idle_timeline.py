import argparse
import csv
import json
import tempfile
import unittest
from pathlib import Path

import idle_timeline as idle


class IdleTimelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def events(self, rows, start=10000000000000000, end=None):
        end = start + 10000000 if end is None else end
        path = self.root / 'events.csv'
        with path.open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['ts', 'cpu', 'state', 'trace_start_ns', 'trace_end_ns', 'data_loss'])
            for ts, cpu, state, loss in rows:
                writer.writerow([start + ts, cpu, state, start, end, loss])
        return path

    def test_transition_timing_and_unknown_boundary(self):
        path = self.events([(1000000, 0, 0, 0), (3000000, 0, 4294967295, 0),
                            (5000000, 0, 2, 0), (6000000, 1, -1, 0)])
        run = idle.load_events(path)
        self.assertEqual(run['lanes']['0'], [[0, 1, None], [1, 3, 0], [3, 5, -1], [5, 10, 2]])
        run['names'] = {'0': {'2': {'name': 'verified deep', 'deep': True}}}
        self.assertEqual(idle.summarize(run, 0), {'not_idle_ms': 2, 'idle_ms': 7,
                         'unknown_ms': 1, 'deep_ms': 5, 'deep_entries': 1})
        self.assertIsNone(idle.summarize(run, 1)['deep_ms'])

    def test_nanoseconds_do_not_round_large_timestamps(self):
        run = idle.load_events(self.events([(1, 0, 0, 0), (2, 0, -1, 0)]))
        self.assertEqual(run['lanes']['0'][1], [0.000001, 0.000002, 0])

    def test_refuses_loss_and_ambiguous_events(self):
        with self.assertRaisesRegex(ValueError, 'data loss'):
            idle.load_events(self.events([(0, 0, 1, 3)]))
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            idle.load_events(self.events([(0, 0, 1, 0), (0, 0, -1, 0)]))

    def test_refuses_empty_or_wrong_schema(self):
        with self.assertRaisesRegex(ValueError, 'No cpu_idle'):
            idle.load_events(self.events([]))
        bad = self.root/'bad.csv'
        bad.write_text('ts,cpu,state\n1,0,1\n')
        with self.assertRaisesRegex(ValueError, 'missing columns'):
            idle.load_events(bad)

    def test_unordered_events_and_identical_duplicates(self):
        run = idle.load_events(self.events([(5000000, 0, -1, 0), (0, 0, 1, 0), (0, 0, 1, 0)]))
        self.assertEqual(run['lanes']['0'], [[0, 5, 1], [5, 10, -1]])

    def test_state_map_is_explicit_per_core(self):
        path = self.root/'map.json'
        path.write_text(json.dumps({'cpu0': {'1': {'name': 'deep-looking name'}}}))
        self.assertFalse(idle.state_map(path)['0']['1']['deep'])
        path.write_text(json.dumps({'cpu0': {'1': {'name': 'verified', 'deep': 'false'}}}))
        with self.assertRaisesRegex(ValueError, 'boolean'):
            idle.state_map(path)

    def test_report_missing_cpu_and_script_escaping(self):
        run = idle.load_events(self.events([(0, 0, 1, 0)]))
        run.update(label='Enable', names={'0': {'1': {'name': '</script><img src=x>', 'deep': True}}})
        other = idle.load_events(self.events([(0, 2, -1, 0)]))
        other.update(label='Disable')
        out = self.root/'report.html'
        idle.write_report([run, other], out, cpus=[0, 1, 2])
        page = out.read_text()
        self.assertNotIn('</script><img', page)
        data = json.loads(page.split('<script id="trace-data" type="application/json">')[1].split('</script>')[0])
        self.assertEqual(data['cpus'], [0, 1, 2])
        self.assertEqual(data['runs'][0]['lanes']['1'], [[0, 10, None]])
        with out.with_suffix('.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[2]['unknown_ms'], '10.0')
        self.assertEqual(rows[2]['deep_ms'], '')

    def test_output_cannot_overwrite_csv_input(self):
        source = self.events([(0, 0, 1, 0)])
        args = argparse.Namespace(enabled=str(source), disabled=str(source), state_map_enabled=None,
                                  state_map_disabled=None, cpus=None, output=str(source.with_suffix('.html')))
        with self.assertRaisesRegex(ValueError, 'overwrite'):
            idle.report(args)

    def test_demo_has_four_cores_and_measured_delta_is_synthetic(self):
        output = self.root/'idle.html'
        idle.demo(output)
        self.assertIn('SYNTHETIC DEMO', output.read_text())
        with output.with_suffix('.csv').open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 8)
        self.assertGreater(float(rows[0]['deep_ms']), float(rows[1]['deep_ms']))
        for row in rows:
            self.assertAlmostEqual(sum(float(row[k]) for k in ('not_idle_ms', 'idle_ms', 'unknown_ms')), 1000)


if __name__ == '__main__':
    unittest.main()
