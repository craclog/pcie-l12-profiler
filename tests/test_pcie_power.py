import copy
import pathlib
import subprocess
import tempfile
import unittest
import pcie_power as p

class TestCollector(unittest.TestCase):
    def test_parse(self):
        raw='''@uptime
100.00
@stat
cpu0 10 0 5 80 5 0 0 0 0 0
ctxt 100
intr 200 50
@interrupts
 CPU0 CPU1
 25: 10 20 GIC camera
@idle/cpu0/state1/name
deep
@idle/cpu0/state1/time
12345
@freq/policy0/scaling_cur_freq
1000000
@freq/policy0/time_in_state
800000 25
1000000 40
@extra/custom
123
@end_uptime
100.02
'''
        r=p.parse_snapshot(raw,{})
        self.assertAlmostEqual(r['t'],100.01)
        self.assertEqual(r['metrics']['irq/25 GIC camera'],30)
        self.assertEqual(r['metrics']['freq/policy0/time_in_state/800000'],25)
        self.assertEqual(r['metrics']['extra/custom'],123)
    def test_busy(self):
        self.assertEqual(p.cpu_busy([0]*8,[10,0,10,70,10,0,0,0]),20)
        self.assertIsNone(p.cpu_busy([1]*8,[0]*8))
    def test_pmu(self):
        r=p.parse_pmu('  7  1,000 cpu-cycles # (100%)\n  7  500 instructions # (99.5%)\nTotal test time: 60.002 seconds.')
        self.assertEqual(r['rows']['cpu7/cpu-cycles']['count'],1000)
        self.assertEqual(r['rows']['cpu7/instructions']['coverage_pct'],99.5)
        self.assertEqual(r['duration'],60.002)
    def test_demo_metrics(self):
        s=p.series(p.demo('A',False))
        self.assertAlmostEqual(s['busy/cpu0']['mean'],20)
        self.assertAlmostEqual(s['idle/cpu0/state1/time']['mean'],65)
        self.assertAlmostEqual(s['freq/policy0/time_in_state/800000']['mean'],70)
        self.assertAlmostEqual(s['extra/pcie_l12_residency']['mean'],70)
        self.assertAlmostEqual(s['pmu/cpu0/IPC']['mean'],.8)
    def test_reset_and_missing(self):
        r=p.demo('A',False); r['samples']=r['samples'][:3]
        r['samples'][1]['metrics']['idle/cpu0/state1/time']=1000000
        r['samples'][2]['metrics']['idle/cpu0/state1/time']=0
        r['samples'][1]['metrics'].pop('extra/pcie_l12_residency')
        s=p.series(r)
        self.assertIsNone(s['idle/cpu0/state1/time']['points'][1][1])
        self.assertEqual(s['idle/cpu0/state1/time']['coverage'],50)
        self.assertIsNone(s['extra/pcie_l12_residency']['mean'])
    def test_report_escaping(self):
        with tempfile.TemporaryDirectory() as d:
            path=pathlib.Path(d)/'r.html'
            p.report(p.demo('<script>bad</script>',False),p.demo('B',True),path)
            txt=path.read_text()
            self.assertIn('SYNTHETIC DEMO',txt)
            self.assertIn('&lt;script&gt;bad&lt;/script&gt;',txt)
            self.assertNotIn('<script>bad</script>',txt)
            self.assertIn('<polyline',txt)
    def test_config(self):
        with self.assertRaises(ValueError): p.validate_config({'pci_devices':['bad;command']})
        with self.assertRaises(ValueError): p.validate_config({'metrics':[{'name':'bad','path':'/etc/passwd','kind':'gauge','unit':'x'}]})
    @unittest.skipUnless(pathlib.Path('/proc/uptime').exists(), 'native shell snapshot requires Linux /proc')
    def test_shell_marker(self):
        cfg={'metrics':[{'name':'example','path':'/proc/sys/kernel/pid_max','kind':'gauge','unit':'x'}]}
        r=subprocess.run(['sh','-c',p.make_script(cfg)],capture_output=True,text=True,check=True)
        self.assertGreater(p.parse_snapshot(r.stdout,cfg)['metrics']['extra/example'],0)

if __name__=='__main__': unittest.main()
