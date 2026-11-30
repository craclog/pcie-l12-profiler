import copy
import pathlib
import tempfile
import unittest
from unittest.mock import patch
import pcie_power as p
import dashboard as d
from trace_analysis import aggregate, NS, analyze

class DashboardTest(unittest.TestCase):
    def test_exact_overlap_and_unknown(self):
        e=[(0,0,'cpuidle',-1),(0,0,'cpufreq',800000),(NS//4,1,'cpuidle',1),(NS//2,0,'cpuidle',1),(3*NS//4,0,'cpufreq',1600000),(5*NS//4,1,'cpuidle',-1)]
        r=aggregate(e,0,2*NS,['cpu0','cpu1'],{'c0':['cpu0','cpu1']},{'idle_state_map':{'default':{'1':'deep'}}})
        x,y=r['bins']; self.assertEqual(x['cores']['cpu0']['active'],NS//2)
        self.assertEqual(x['cores']['cpu0']['active_freq_ns'],{'800000':NS//2})
        self.assertEqual(x['cores']['cpu1']['unknown'],NS//4)
        self.assertEqual(x['groups']['c0']['all_idle'],NS//2)
        self.assertEqual(y['groups']['c0']['all_idle'],NS//4)
        self.assertEqual(y['groups']['c0']['any_active'],3*NS//4)
    def test_unmapped_not_deep(self):
        r=aggregate([(0,0,'cpuidle',3)],0,NS,['cpu0'],{}, {})
        self.assertEqual(r['bins'][0]['cores']['cpu0']['unclassified'],NS)
    def test_pmu_interval_delta(self):
        raw='cpu-cycles(tid -1, cpu 0): count 100, time_enabled 1000, time running 900, id 1\nTotal test time: 1 seconds.\ncpu-cycles(tid -1, cpu 0): count 250, time_enabled 2000, time running 1700, id 1\nTotal test time: 2 seconds.\n'
        r=p.parse_pmu(raw); self.assertEqual(r['rows']['cpu0/cpu-cycles']['count'],250)
        self.assertEqual(r['intervals'][1]['rows']['cpu0/cpu-cycles']['count'],150)
        self.assertEqual(r['intervals'][1]['rows']['cpu0/cpu-cycles']['coverage_pct'],80)
    def test_reset_pmu(self):
        raw='cpu-cycles(tid -1, cpu 0): count 100, time_enabled 1000, time running 900, id 1\nTotal test time: 1 seconds.\ncpu-cycles(tid -1, cpu 0): count 50, time_enabled 2000, time running 1700, id 1\nTotal test time: 2 seconds.\n'
        self.assertEqual(p.parse_pmu(raw)['intervals'][1]['rows'],{})
    def test_group_pmu_sum(self):
        r=p.demo('E',False);s,_,_=d.enriched(r)
        expected=sum(s[f'pmu_detail/cpu{i}/cpu-cycles']['mean'] for i in range(4))
        self.assertAlmostEqual(s['pmu_detail/cluster0/cpu-cycles']['mean'],expected)
        r['pmu']['rows'].pop('cpu1/cpu-cycles');r['pmu']['intervals']=[];s,_,_=d.enriched(r)
        self.assertIsNone(s['pmu_detail/cluster0/cpu-cycles']['mean'])
    def test_fallback(self):
        r=p.demo('E',False);del r['trace_analysis'];s,b,event=d.enriched(r)
        self.assertFalse(event);self.assertAlmostEqual(s['state/cpu0/deep']['mean'],65)
        self.assertIsNone(s['group/cluster0/all_idle']['mean'])
        self.assertNotIn('active_freq/cpu0',s)
    def test_trace_loss_rejected(self):
        r=p.demo('E',False)
        with patch('trace_analysis.query',side_effect=[[{'start_ts':'0','end_ts':str(NS)}],[{'name':'loss','value':'1'}]]):
            with self.assertRaisesRegex(ValueError,'data loss'):analyze('tp','trace',r)
    def test_separate_inputs_report(self):
        a,b=p.demo('ENABLE',False),p.demo('DISABLE',True)
        for sample in b['samples']:sample['t']+=1000000
        with tempfile.TemporaryDirectory() as tmp:
            path=pathlib.Path(tmp)/'comparison.html';d.report(a,b,path);text=path.read_text()
            for section in ['timeline','residency','frequency','cluster','pmu','pcie','diagnostics']:
                self.assertIn(f'id="{section}"',text)
            self.assertNotIn('cpu_rail_current',text);self.assertNotIn('http://',text);self.assertNotIn('https://',text)
    def test_current_rejected(self):
        with self.assertRaises(ValueError):p.validate_config({'metrics':[{'name':'rail','unit':'mA','path':'/sys/example','kind':'gauge'}]})

if __name__=='__main__':unittest.main()
