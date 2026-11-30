import argparse
import copy
import csv
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pcie_trace import analysis as a, collector, config, report
from pcie_trace.demo import demo


def tables():
    return {**{key:[] for key in a.QUERIES},'bounds':[{'start_ts':'10000000000000000','end_ts':'10000000010000000'}],
            'cpus':[{'cpu':'0'},{'cpu':'1'}]}


def counter(t,stamp,value,name='cpuidle',typ='cpu_idle',cpu='0',track='1'):
    t['counters'].append({'ts':str(10000000000000000+stamp),'track_id':track,
                          'value':str(value),'name':name,'type':typ,'unit':'[NULL]','cpu':cpu})


class PowerTraceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_idle_timestamps_and_missing_core_are_not_guessed(self):
        t=tables();counter(t,1,0);counter(t,2,4294967295)
        run=a.build(t,'Enable');tracks={item['id']:item for item in run['tracks']}
        self.assertEqual(tracks['cpu/0/idle']['segments'][0][:3],[.000001,.000002,'idle0'])
        self.assertEqual(tracks['cpu/1/idle']['segments'],[])
        self.assertIsNone(report.measure(tracks['cpu/0/idle'],0,10)[0])

    def test_deep_state_requires_explicit_map(self):
        t=tables();counter(t,0,2);counter(t,5000000,4294967295)
        mapping={'0':{'2':{'name':'verified','deep':True}}}
        run=a.build(t,'Enable',mapping);idle=next(i for i in run['tracks'] if i['id']=='cpu/0/idle')
        self.assertEqual(report.measure(idle,0,10,run['deep_mapped']),(50,'% mapped deep / window',100))
        self.assertEqual(report.measure(idle,2,4,run['deep_mapped'])[0],100)

    def test_trace_loss_is_fatal(self):
        t=tables();t['stats']=[{'severity':'data_loss','name':'ftrace_cpu_overrun','value':'2','idx':'0'}]
        with self.assertRaisesRegex(ValueError,'data loss'):
            a.build(t,'Enable')

    def test_nested_irq_is_union_not_sum(self):
        item=a.track('cpu/0/irq','IRQ','CPU 0')
        item['segments']=[[1,5,'irq','outer'],[2,3,'irq','inner'],[6,7,'softirq','soft']]
        self.assertEqual(report.measure(item,0,10)[0],5)
        self.assertEqual(report.measure(item,2.5,4)[0],1.5)

    def test_frequency_units_and_unknown_tail_of_sampled_gauge(self):
        t=tables();counter(t,1000000,1200000,'cpufreq','cpu_frequency',track='2')
        counter(t,2000000,45000,'temperature','thermal_temperature',cpu='[NULL]',track='3')
        run=a.build(t,'Enable');freq=next(i for i in run['tracks'] if i['id']=='cpu/0/frequency')
        self.assertEqual(freq['segments'],[[1,10,1200,'cpufreq']])
        thermal=next(i for i in run['tracks'] if i['group']=='Thermal')
        self.assertEqual(thermal['points'][0][1],45)
        self.assertEqual(thermal['unit'],'°C');self.assertEqual(thermal['segments'],[])

    def test_rail_energy_delta_and_reset(self):
        t=tables()
        for ts,value in [(0,100),(2000000,300),(4000000,10),(6000000,50)]:
            counter(t,ts,value,'power.rails.demo','power_rails',cpu='[NULL]')
        run=a.build(t,'Enable');rail=next(i for i in run['tracks'] if i['id'].endswith('/power'))
        self.assertEqual([s[:3] for s in rail['segments']],[[0,2,100],[4,6,20]])
        self.assertEqual(rail['unit'],'mW')

    def test_current_csv_alignment_and_gaps(self):
        t=tables();run=a.build(t,'Enable')
        path=self.root/'current.csv';path.write_text('trace_time_ms,current_ma\n1,80\n2,100\n8,120\n')
        a.add_external_current(run,path,max_gap=2)
        item=run['tracks'][-1]
        self.assertEqual([s[:3] for s in item['segments']],[[1,2,80],[2,4,100]])
        self.assertIsNone(report.measure(item,5,7)[0])
        path.write_text('time_s,current_ma\n1,80\n')
        with self.assertRaisesRegex(ValueError,'trace_time_ms'):
            a.add_external_current(run,path)

    def test_vendor_uses_boot_clock_and_does_not_guess_without_it(self):
        t=tables();origin=int(t['bounds'][0]['start_ts'])
        t['clocks']=[{'clock_value':'1000000000','ts':str(origin),'clock_name':'BOOTTIME'}]
        meta={'vendor_interval_s':.001,'vendor_config':{'metrics':[{'name':'cpu_rail','kind':'gauge','unit':'mA','scale':.001}]}}
        samples=[{'before_ns':1000000000+n,'after_ns':1000000000+n,'values':{'cpu_rail':80000}} for n in (1000000,2000000)]
        run=a.build(t,'Enable',metadata=meta,vendor=samples)
        self.assertEqual(run['tracks'][-1]['segments'][0][:3],[1,2,80])
        t['clocks']=[];run=a.build(t,'Enable',metadata=meta,vendor=samples)
        self.assertTrue(any('BOOTTIME' in w for w in run['warnings']))
        self.assertFalse(any(i['group']=='Vendor' for i in run['tracks']))

    def test_capture_metadata_and_defaults(self):
        parsed=collector.parse_metadata('@cpus\n0-2,4\n@available_events\nsched:sched_switch\n@cpu0/state1\nWFI\n')
        self.assertEqual(parsed['cpus'],[0,1,2,4]);self.assertFalse(parsed['states']['cpu0']['1']['deep'])
        text=config.make_config(1.5)
        self.assertIn('duration_ms: 1500',text);self.assertIn('irq/irq_handler_entry',text)
        self.assertNotIn('linux.perf',text);self.assertNotIn('workqueue_execute',text)
        self.assertIn('linux.perf',config.make_config(pmu=True))

    def test_capture_failure_preserves_diagnostics(self):
        args=argparse.Namespace(output=str(self.root/'failed'),vendor_config=None,vendor_interval=1,
                                duration=1,detail=False,pmu=False,serial=None,label='Enable')
        response=subprocess.CompletedProcess([],1,'','permission denied')
        with mock.patch.object(collector,'shell',return_value='@cpus\n0-1\n'),mock.patch.object(collector.subprocess,'run',return_value=response):
            with self.assertRaisesRegex(RuntimeError,'Perfetto failed'):
                collector.capture(args)
        meta=json.loads((self.root/'failed/capture.json').read_text())
        self.assertFalse(meta.get('capture_complete',False))
        self.assertIn('permission denied',(self.root/'failed/recording.log').read_text())

    def test_capture_success_pulls_unique_remote_trace_and_refuses_overwrite(self):
        args=argparse.Namespace(output=str(self.root/'ok'),vendor_config=None,vendor_interval=1,
                                duration=1,detail=False,pmu=False,serial='demo-serial',label='Enable')
        def fake_run(command,**kwargs):
            if 'pull' in command:Path(command[-1]).write_bytes(b'synthetic trace')
            return subprocess.CompletedProcess(command,0,'ok','')
        with mock.patch.object(collector,'shell',return_value='@cpus\n0-1\n'),mock.patch.object(collector.subprocess,'run',side_effect=fake_run) as run:
            collector.capture(args)
            self.assertEqual(run.call_count,2)
            self.assertEqual(run.call_args_list[0].args[0][:3],['adb','-s','demo-serial'])
            with self.assertRaisesRegex(ValueError,'not empty'):
                collector.capture(args)
        meta=json.loads((self.root/'ok/capture.json').read_text())
        self.assertTrue(meta['capture_complete'])
        self.assertIn('/data/misc/perfetto-traces/pcie-l12-',meta['remote_trace'])

    def test_csv_half_open_bins_missing_and_script_escaping(self):
        run=a.build(tables(),'Enable');run['tracks'][0]['note']='</script><img src=x>'
        output=self.root/'report.html';report.write_report([run],output,bin_ms=3)
        self.assertNotIn('</script><img',output.read_text())
        with output.with_name('report.bins.csv').open() as stream:
            rows=list(csv.DictReader(stream))
        idle=[r for r in rows if r['track_id']=='cpu/0/idle']
        self.assertEqual([(r['start_ms'],r['end_ms']) for r in idle],[('0','3'),('3','6'),('6','9'),('9','10.0')])
        self.assertTrue(all(r['value']=='' for r in idle))
        item=a.track('wake','Wake','CPU 0','event');item['points']=[[0,1,'a'],[5,1,'b'],[10,1,'c']]
        self.assertEqual(report.measure(item,0,5)[0],1);self.assertEqual(report.measure(item,5,10)[0],1)

    def test_demo_contains_all_factor_families(self):
        output=self.root/'demo.html';demo(output)
        text=output.read_text();self.assertIn('Synthetic demo',text)
        data=json.loads(text.split('<script id="trace-data" type="application/json">')[1].split('</script>')[0])
        groups={i['group'] for i in data['runs'][0]['tracks']}
        self.assertTrue({'Power','Vendor','CPU 0','Threads','Thermal','Frequency / limits'}<=groups)
        self.assertTrue(output.with_name('demo.bins.csv').is_file())


@unittest.skipUnless(os.environ.get('PCIE_TRACE_PROCESSOR'),'Set PCIE_TRACE_PROCESSOR for official Trace Processor integration')
class TraceProcessorIntegrationTests(unittest.TestCase):
    def test_native_protobuf_end_to_end(self):
        spec=importlib.util.spec_from_file_location('fixture',Path(__file__).parent/'tests/fixtures/make_power_trace.py')
        fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);trace=root/'power.perfetto-trace';trace.write_bytes(fixture.fixture())
            tables_=a.extract(trace,os.environ['PCIE_TRACE_PROCESSOR'])
            run=a.build(tables_,'Enable',{'0':{'2':{'name':'verified-demo','deep':True}}})
            tracks={i['id']:i for i in run['tracks']}
            self.assertAlmostEqual(report.measure(tracks['cpu/0/irq'],0,6.2)[0],.1)
            self.assertEqual(tracks['cpu/0/wake']['points'][0][0],1.4)
            self.assertIn('target=1',tracks['cpu/0/wake']['points'][0][2])
            thermal=next(i for i in run['tracks'] if i['group']=='Thermal')
            self.assertEqual(thermal['points'][0][1],45)
            states={s[2] for i in run['tracks'] if i['group']=='Threads' for s in i['segments']}
            self.assertTrue({'Running','R','D'}<=states)
            report.write_report([run],root/'report.html',bin_ms=1)
            self.assertTrue((root/'report.bins.csv').stat().st_size>0)


if __name__=='__main__':unittest.main()
