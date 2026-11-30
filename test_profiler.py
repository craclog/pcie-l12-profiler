import argparse
import tempfile
import unittest
from pathlib import Path
import profiler as p

class ProfilerTests(unittest.TestCase):
    def test_sections_and_snapshot(self):
        s=p.snapshot('@uptime\n100.0 10\n@stat\ncpu0 10 0 5 80 5 0 0 0 0 0\nctxt 12\n@interrupts\n CPU0 CPU1\n 10: 4 6 GIC camera\n@freq/policy0/tis\n800000 2\n1200000 3\n', {'metrics':[]})
        self.assertEqual(s['cpu']['cpu0'][3],80)
        self.assertEqual(s['irq']['10 GIC camera'],10)
        self.assertEqual(s['freq']['policy0']['tis']['1200000'],3)
    def test_delta(self):
        self.assertIsNone(p.delta(10,2)); self.assertIsNone(p.delta(None,4)); self.assertEqual(p.delta(10,10),0)
    def test_weighting(self):
        self.assertEqual(p.summary([{'t':0,'dt':1,'x':20},{'t':1,'dt':3,'x':40}])['x'],(35,100))
        self.assertEqual(p.summary([{'t':0,'dt':1,'x':20},{'t':1,'dt':3}])['x'],(20,25))
    def test_pmu(self):
        raw='cpu-cycles,tid,-1,cpu,0,count,100,time_enabled,100,time running,100,id,1,\ninstructions,tid,-1,cpu,0,count,80,time_enabled,100,time running,100,id,2,\n'
        self.assertEqual(p.pmu_values(raw)[(0,'IPC')],(.8,100))
        self.assertNotIn((0,'IPC'),p.pmu_values(raw.replace('time running,100,id,2','time running,50,id,2')))
    def test_demo_report(self):
        with tempfile.TemporaryDirectory() as d:
            p.demo(argparse.Namespace(output=d)); root=Path(d)
            import json
            a=json.loads((root/'enable.json').read_text()); b=json.loads((root/'disable.json').read_text())
            self.assertEqual(p.summary(p.metrics(a))['CPU busy/cpu0 (%)'][0],20)
            self.assertEqual(p.summary(p.metrics(b))['CPU busy/cpu0 (%)'][0],30)
            self.assertIn('SYNTHETIC DEMO',(root/'report.html').read_text())
            self.assertTrue((root/'report.csv').exists())
            self.assertNotIn('current_ma',a['meta'])
            self.assertNotIn('External CPU rail',(root/'report.html').read_text())
    def test_custom_missing_and_reset(self):
        cfg={'metrics':[{'name':'test','kind':'counter','unit':'%','scale':.0001}]}
        def pt(t,v): return {'t':t,'cpu':{},'idle':{},'freq':{},'irq':{},'custom':{'test':v}}
        run={'meta':{'config':cfg},'samples':[pt(0,0),pt(1,500000),pt(2,1),pt(3,None)]}
        self.assertEqual(p.summary(p.metrics(run))['Custom/test (%)'][0],50)
        self.assertAlmostEqual(p.summary(p.metrics(run))['Custom/test (%)'][1],100/3)

if __name__=='__main__': unittest.main()
