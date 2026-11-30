"""Tiny synthetic Perfetto protobuf fixture; no device or third-party packages.

Wire field numbers follow official google/perfetto proto definitions:
trace.proto, trace_packet.proto, ftrace_event_bundle.proto, ftrace_event.proto,
ftrace/{power,sched,irq,thermal}.proto. Values below are synthetic.
"""
from collections import defaultdict


def varint(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def uint(field, value):
    return varint(field << 3) + varint(value)


def blob(field, value):
    if isinstance(value, str):
        value = value.encode()
    return varint((field << 3) | 2) + varint(len(value)) + value


def fixture():
    events = defaultdict(list)
    origin = 100000000000

    def event(cpu, us, kind, payload, pid=0):
        content = uint(1, origin + us*1000) + uint(2, pid) + blob(kind, payload)
        events[cpu].append((us,content))

    event(0,0,13,uint(1,0)+uint(2,0))
    event(1,0,13,uint(1,1)+uint(2,1))
    event(0,100,11,uint(1,1200000)+uint(2,0))
    event(1,100,11,uint(1,800000)+uint(2,1))
    switch = lambda prev,pid,state,nxt,ntid: blob(1,prev)+uint(2,pid)+uint(3,120)+uint(4,state)+blob(5,nxt)+uint(6,ntid)+uint(7,120)
    event(0,200,4,switch('swapper/0',0,0,'demo-camera',100))
    event(0,1200,36,uint(1,42)+blob(2,'demo-camera-irq'),100)
    event(0,1210,36,uint(1,43)+blob(2,'nested-demo'),100)
    event(0,1230,37,uint(1,43)+uint(2,1),100)
    event(0,1250,37,uint(1,42)+uint(2,1),100)
    event(0,1300,24,uint(1,3),100)
    event(0,1350,25,uint(1,3),100)
    event(0,1400,20,blob(1,'demo-worker')+uint(2,101)+uint(3,120)+uint(4,1)+uint(5,1),100)
    event(0,2200,4,switch('demo-camera',100,1,'swapper/0',0),100)
    event(0,2300,13,uint(1,2)+uint(2,0))
    event(1,2400,4,switch('swapper/1',0,0,'demo-worker',101))
    event(1,4000,4,switch('demo-worker',101,2,'swapper/1',0),101)
    event(0,4100,341,uint(1,0)+uint(2,45000)+uint(3,44000)+blob(4,'demo-cpu-thermal'))
    event(0,4200,12,uint(1,400000)+uint(2,1600000)+uint(3,0))
    event(1,4300,11,uint(1,1400000)+uint(2,1))
    event(1,4500,20,blob(1,'demo-worker')+uint(2,101)+uint(3,120)+uint(4,1)+uint(5,0))
    event(0,5000,4,switch('swapper/0',0,0,'demo-worker',101))
    event(0,6000,4,switch('demo-worker',101,1,'swapper/0',0),101)
    event(0,6100,13,uint(1,4294967295)+uint(2,0))
    event(1,6200,13,uint(1,4294967295)+uint(2,1))
    data = bytearray()
    for cpu,items in sorted(events.items()):
        bundle = uint(1,cpu) + b''.join(blob(2,content) for _,content in sorted(items))
        data.extend(blob(1,blob(1,bundle)))
    return bytes(data)


if __name__ == '__main__':
    import sys
    from pathlib import Path
    Path(sys.argv[1]).write_bytes(fixture())
