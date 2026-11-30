"""CLI compatibility and synthetic native Perfetto interoperability."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import trace_analysis as t


class QueryTest(unittest.TestCase):
    def test_explicit_complete_csv(self):
        response=subprocess.CompletedProcess([],0,'start_ts,end_ts\n0,1000\n','')
        with patch('trace_analysis.subprocess.run',return_value=response) as run:
            self.assertEqual(t.query('tp','trace',t.BOUNDS),[{'start_ts':'0','end_ts':'1000'}])
            command=run.call_args.args[0]
            self.assertIn('--format',command)
            self.assertEqual(command[command.index('--max-rows')+1],'0')

    def test_legacy_csv_fallback(self):
        error=subprocess.CompletedProcess([],1,'','unknown query command')
        result=subprocess.CompletedProcess([],0,'name,idx,value\n','')
        with patch('trace_analysis.subprocess.run',side_effect=[error,result]) as run:
            self.assertEqual(t.query('tp','trace',t.LOSS),[])
            self.assertEqual(run.call_args.args[0],['tp','-Q',t.LOSS,'trace'])

    def test_non_csv_is_rejected(self):
        result=subprocess.CompletedProcess([],0,'| start_ts | end_ts |\n| 0 | 1 |\n','')
        with patch('trace_analysis.subprocess.run',return_value=result):
            with self.assertRaisesRegex(ValueError,'CSV'):
                t.query('tp','trace',t.BOUNDS)


@unittest.skipUnless(os.environ.get('PCIE_TRACE_PROCESSOR'),'Set PCIE_TRACE_PROCESSOR to test the official CLI')
class NativeTraceTest(unittest.TestCase):
    def test_active_frequency_overlap(self):
        # Public Perfetto wire schema: Trace.packet=1, TracePacket.ftrace_events=1,
        # Bundle.cpu=1 / event=2; Event.timestamp=1 / pid=2 / frequency=11 / idle=13.
        def varint(value):
            result=bytearray()
            while value>127:
                result.append((value&127)|128);value>>=7
            return bytes(result)+bytes([value])
        def uint(field,value):return varint(field<<3)+varint(value)
        def blob(field,value):return varint(field<<3|2)+varint(len(value))+value
        base=10000000000
        def event(offset,kind,value):
            payload=uint(1,base+offset)+uint(2,0)+blob(kind,uint(1,value)+uint(2,0))
            return blob(2,payload)
        bundle=uint(1,0)+b''.join([
            event(0,13,4294967295),event(0,11,800000),
            event(t.NS//4,11,1600000),event(t.NS//2,13,1),event(t.NS,13,4294967295),
        ])
        run={'config':{'clusters':{'cluster0':[0]},'idle_state_map':{'default':{'1':'deep'}}},
             'samples':[{'cpu':{'cpu0':[]},'meta':{}}]}
        with tempfile.TemporaryDirectory() as directory:
            trace=Path(directory)/'synthetic.perfetto-trace'
            trace.write_bytes(blob(1,blob(1,bundle)))
            result=t.analyze(os.environ['PCIE_TRACE_PROCESSOR'],trace,run)
        core=result['bins'][0]['cores']['cpu0']
        self.assertEqual(core['active'],t.NS//2)
        self.assertEqual(core['deep'],t.NS//2)
        self.assertEqual(core['unknown'],0)
        self.assertEqual(core['active_freq_ns'],{'800000':t.NS//4,'1600000':t.NS//4})
        self.assertEqual(result['bins'][0]['groups']['cluster0']['all_idle'],t.NS//2)


if __name__=='__main__':unittest.main()
