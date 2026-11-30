"""Synthetic waveforms illustrating factor timing, not device conclusions."""
from .analysis import track
from .report import write_report


def demo(output):
    runs=[]
    for label,busy_ms,deep_at,frequency in [('Enable',8,12,1200),('Disable',14,23,1800)]:
        run={'label':label,'duration_ms':2000,'trace_start_ns':0,'synthetic':True,
             'deep_mapped':[0,1,2,3],'cpus':[0,1,2,3],'warnings':[], 'metadata':{},'tracks':[]}
        current=track('external/current','External CPU rail current','Power','series','mA','Synthetic CPU rail current, aligned to synthetic events.')
        for i in range(100):
            a=i*20;value=(92 if label=='Enable' else 118)+(16 if 600<=a<1100 else 0)+(i%5)*1.3
            current['segments'].append([a,a+20,value,'SYNTHETIC CPU rail sample'])
            current['points'].append([a,value,'SYNTHETIC sample'])
        run['tracks'].append(current)
        for cpu in range(4):
            group='CPU %d'%cpu
            items=[track('cpu/%d/idle'%cpu,'Idle state',group),
                   track('cpu/%d/frequency'%cpu,'CPU frequency',group,'series','MHz'),
                   track('cpu/%d/sched'%cpu,'Scheduled thread',group),
                   track('cpu/%d/irq'%cpu,'IRQ / softirq',group),
                   track('cpu/%d/wake'%cpu,'Wakeup / migration',group,'event')]
            for i in range(40):
                a=i*50+cpu*.4
                if a>=2000:continue
                work=min(2000,a+busy_ms+(3 if 600<=a<1100 else 0))
                idle=min(2000,a+deep_at);stop=min(2000,a+50)
                items[0]['segments'] += [[a,work,'active','Not idle'],[work,idle,'idle0','state0 WFI-demo'],[idle,stop,'deep','state1 deep-demo [synthetic map]']]
                items[1]['segments'].append([a,stop,frequency+(400 if 600<=a<1100 else 0),'Synthetic reported frequency'])
                items[2]['segments'] += [[a,work,'task:100','demo-camera / tid 100'],[work,stop,'idle-task','swapper (idle task)']]
                items[3]['segments'].append([a+1,min(a+1.6,stop),'irq','demo-camera-irq'])
                if label=='Disable':items[3]['segments'].append([a+2,min(a+3.5,stop),'softirq','NET_RX demo'])
                items[4]['points'].append([a,1,'sched_waking demo-camera target_cpu=%d'%cpu])
            for item in items:
                item['segments']=[s for s in item['segments'] if s[1]>s[0]]
            run['tracks']+=items
        temp=track('demo/thermal','CPU temperature','Thermal','series','°C')
        devfreq=track('demo/mif','MIF / memory clock','Frequency / limits','series','MHz')
        residency=track('vendor/pcie_l12_residency','PCIe L1.2 residency','Vendor','series','%','Synthetic interval residency, not entry/exit events.')
        thread=track('thread/demo-camera','demo-camera [100]','Threads')
        for i in range(20):
            a=i*100;temp['segments'].append([a,a+100,40+i*.2+(2 if label=='Disable' else 0),'Synthetic temperature'])
            devfreq['segments'].append([a,a+100,800 if a<600 or a>1100 else 1200,'Synthetic devfreq'])
            residency['segments'].append([a,a+100,65 if label=='Enable' else 0,'Synthetic L1.2 interval rate'])
            thread['segments'] += [[a,a+3,'R','Runnable; waiting for CPU'],[a+3,a+20,'Running','CPU 0'],[a+20,a+100,'S','Sleeping']]
        run['tracks'] += [thread,temp,devfreq,residency]
        runs.append(run)
    write_report(runs,output,bin_ms=100,synthetic=True)
