"""Standalone offline A/B report. No rail-current collection or display."""
import math
import json
from pathlib import Path
from collections import defaultdict
from pcie_power import esc, fmt, series, SCHEMA
from trace_analysis import topology, aggregate, NS

COLORS={'active':'#e68a35','shallow':'#98a9bc','deep':'#22866d','unclassified':'#876bb1','unknown':'#e5e9ef','all_idle':'#22866d','any_active':'#e68a35'}
AB=['#166c9d','#c46123']
STATES=['active','shallow','deep','unclassified','unknown']

def span(r): return r['samples'][-1]['t']-r['samples'][0]['t']
def cpus(r): return sorted(set().union(*(x['cpu'] for x in r['samples'])),key=lambda c:int(c[3:]))
def mean(points):
    valid=[p for p in points if p[1] is not None and p[2]>0]; w=sum(p[2] for p in valid)
    return sum(p[1]*p[2] for p in valid)/w if w else None

def add(s,key,points,unit):
    s[key]={'points':points,'unit':unit,'mean':mean(points),'coverage':None}

def trace_states(r):
    tr=r.get('trace_analysis')
    if tr and tr.get('bins'): return tr['bins'],True
    # fallback: per-state cumulative cpuidle deltas, not point sampling or scheduler busy.
    rows=[]; cfg=r['config']; t0=r['samples'][0]['t']; cores=cpus(r)
    from trace_analysis import classify
    for a,b in zip(r['samples'],r['samples'][1:]):
        dt=b['t']-a['t']; ns=round(dt*NS)
        if ns<=0: continue
        row={'start':a['t']-t0,'end':b['t']-t0,'cores':{},'groups':{}}
        for c in cores:
            q={k:0 for k in STATES}; q.update(freq_ns={},active_freq_ns={},idle_entries=None)
            names=set(k for sample in (a,b) for k in sample['meta'] if k.startswith('idle/'+c+'/'))
            valid=bool(names) and c in a['cpu'] and c in b['cpu']
            for key in names:
                x,y=a['metrics'].get(key+'/time'),b['metrics'].get(key+'/time')
                if x is None or y is None or y<x: valid=False;break
                state=classify(c,int(key.rsplit('state',1)[1]),cfg);q[state]+=(y-x)*1000
            if not valid or sum(q[k] for k in STATES)>ns:
                for k in STATES:q[k]=0
                q['unknown']=ns
            else:q['active']=ns-sum(q[k] for k in STATES)
            row['cores'][c]=q
        rows.append(row)
    return rows,False

def enriched(r):
    s=series(r); bins,event=trace_states(r)
    for c in cpus(r):
        for k in STATES:
            pts=[[x['end'],100*x['cores'][c][k]/((x['end']-x['start'])*NS),x['end']-x['start']] for x in bins if c in x['cores']]
            add(s,f'state/{c}/{k}',pts,'%')
            s[f'state/{c}/{k}']['coverage']=100-mean([[x['end'],100*x['cores'][c]['unknown']/((x['end']-x['start'])*NS),x['end']-x['start']] for x in bins if c in x['cores']]) if pts else None
        pts=[]; freqpts=[]
        for x in bins:
            if c not in x['cores']:continue
            q=x['cores'][c]; dt=x['end']-x['start']; f=q['freq_ns']; af=q['active_freq_ns']
            known=sum(f.values()); activeknown=sum(af.values())
            freqpts.append([x['end'],sum(int(k)*v for k,v in f.items())/known/1000 if known else None,known/NS])
            pts.append([x['end'],sum(int(k)*v for k,v in af.items())/activeknown/1000 if activeknown else None,activeknown/NS])
        if event:
            add(s,f'active_freq/{c}',pts,'MHz');add(s,f'clock/{c}',freqpts,'MHz')
            active_ns=sum(x['cores'][c]['active'] for x in bins if c in x['cores']);s[f'active_freq/{c}']['coverage']=100*sum(p[2] for p in pts)*NS/active_ns if active_ns else None
            s[f'clock/{c}']['coverage']=100*sum(p[2] for p in freqpts)/sum(x['end']-x['start'] for x in bins) if bins else None
        else:
            for k,v in r['samples'][0]['meta'].items():
                if k.endswith('/related_cpus') and c[3:] in v.split():
                    item=s.get(k.rsplit('/',1)[0]+'/scaling_cur_freq')
                    if item:s[f'clock/{c}']=dict(item)
    for g in topology(r):
        pts=[[x['end'],100*x['groups'][g]['all_idle']/((x['end']-x['start'])*NS),x['end']-x['start']] for x in bins if g in x['groups']]
        add(s,f'group/{g}/all_idle',pts,'%')
        unknown=[[x['end'],100*x['groups'][g]['unknown']/((x['end']-x['start'])*NS),x['end']-x['start']] for x in bins if g in x['groups']]
        add(s,f'group/{g}/unknown',unknown,'%')
        if unknown: s[f'group/{g}/all_idle']['coverage']=100-mean(unknown)
    p=r.get('pmu') or {}; intervals=p.get('intervals',[])
    for name,members in [(c,[c]) for c in cpus(r)]+[(g,m) for g,m in topology(r).items()]:
        for e in ['cpu-cycles','instructions','IPC']:
            pts=[]; cov=[]
            for x in intervals:
                dt=x['end']-x['start']; rows=x['rows']; needed=['cpu-cycles','instructions'] if e=='IPC' else [e]
                rr=[rows.get(c+'/'+k) for c in members for k in needed]
                ok=bool(rr) and all(z and z.get('coverage_pct',0)>0 for z in rr) and dt>0
                val=None
                if ok:
                    if e=='IPC':
                        cyc=sum(rows[c+'/cpu-cycles']['count'] for c in members); ins=sum(rows[c+'/instructions']['count'] for c in members);val=ins/cyc if cyc else None
                    else:val=sum(z['count'] for z in rr)/dt/1e6
                pts.append([x['end'],val,dt]);cov.append([x['end'],min(z['coverage_pct'] for z in rr) if ok else None,dt])
            key=f'pmu_detail/{name}/{e}';add(s,key,pts,'insn/cycle' if e=='IPC' else 'M/s');s[key]['coverage']=mean(cov)
            # Overall rate / IPC from last cumulative block, only if every member measured.
            totals=p.get('rows',{}); rr=[totals.get(c+'/'+k) for c in members for k in (['cpu-cycles','instructions'] if e=='IPC' else [e])]
            if rr and all(z and z.get('coverage_pct')!=0 for z in rr) and p.get('duration',0)>0:
                if e=='IPC':
                    cyc=sum(totals[c+'/cpu-cycles']['count'] for c in members);ins=sum(totals[c+'/instructions']['count'] for c in members);s[key]['mean']=ins/cyc if cyc else None
                else:s[key]['mean']=sum(z['count'] for z in rr)/p['duration']/1e6
                cs=[z.get('coverage_pct') for z in rr];s[key]['coverage']=min(cs) if all(z is not None for z in cs) else None
    for key,item in s.items():
        item['description']=metric_description(key,r['config'],event)
    return s,bins,event

def line(a,b,key,percent=False):
    items=[a.get(key,{}),b.get(key,{})];pts=[p for i in items for p in i.get('points',[]) if p[1] is not None]
    if not pts:return '<div class="empty">N/A · no interval data</div>'
    xmax=max(p[0] for i in items for p in i.get('points',[])) or 1; ymax=100 if percent else max(1,max(p[1] for p in pts)*1.08)
    y=lambda v:118-91*min(1,max(0,v/ymax));x=lambda v:55+515*v/xmax
    svg=[f'<svg viewBox="0 0 590 145" role="img" aria-label="{esc(key)}">']
    for i in range(5):
        yy=y(ymax*i/4);svg.append(f'<path d="M55 {yy:.2f}H570" stroke="#dce4ec"/><text x="50" y="{yy+3:.2f}" text-anchor="end">{fmt(ymax*i/4)}</text>')
    for i in range(7):
        xx=x(xmax*i/6);svg.append(f'<text x="{xx:.2f}" y="136" text-anchor="middle">{xmax*i/6:.0f}s</text>')
    for item,color in zip(items,AB):
        segment=[];prev=None
        def flush():
            if len(segment)>1:svg.append(f'<polyline points="{" ".join(segment)}" fill="none" stroke="{color}" stroke-width="1.8"/>')
            elif segment:
                xx,yy=segment[0].split(',');svg.append(f'<circle cx="{xx}" cy="{yy}" r="2" fill="{color}"/>')
        for t,v,dt in item.get('points',[]):
            if v is None or (prev is not None and not key.startswith(('clock/','active_freq/')) and t-dt>prev+.0001):flush();segment=[]
            if v is not None:segment.append(f'{x(t):.2f},{y(v):.2f}')
            prev=t
        flush()
    return ''.join(svg)+'</svg>'

def timeline(bins,cores,duration):
    if not bins:return '<p class="empty">N/A</p>'
    w=960;left=74;rowh=28; height=35+rowh*len(cores)
    svg=[f'<svg viewBox="0 0 {w} {height}" role="img" aria-label="Per-core interval state proportions">']
    for i,c in enumerate(cores):
        yy=9+i*rowh;svg.append(f'<text x="2" y="{yy+16}">{esc(c)}</text>')
        for row in bins:
            q=row['cores'].get(c);dt=row['end']-row['start'];xx=left+(w-left-12)*row['start']/duration;ww=(w-left-12)*dt/duration
            if not q or dt<=0:continue
            top=yy
            for k in STATES:
                pct=q[k]/(dt*NS);hh=22*pct
                if hh>0:svg.append(f'<rect x="{xx:.3f}" y="{top:.3f}" width="{ww:.3f}" height="{hh:.3f}" fill="{COLORS[k]}"><title>{esc(c)} {row["start"]:.2f}–{row["end"]:.2f}s {k}: {pct*100:.1f}%</title></rect>');top+=hh
    for j in range(7):
        xx=left+(w-left-12)*j/6;svg.append(f'<text x="{xx:.1f}" y="{height-5}" text-anchor="middle">{duration*j/6:.0f}s</text>')
    return ''.join(svg)+'</svg>'

def stack(vals):
    if not vals or any(v is None for v in vals):return '<div class="empty">N/A</div>'
    return '<div class="stack">'+''.join(f'<div style="width:{max(0,v):.4f}%;background:{COLORS[k]}" title="{k}: {v:.2f}%">{v:.1f}%</div>' if v>=9 else f'<div style="width:{max(0,v):.4f}%;background:{COLORS[k]}" title="{k}: {v:.2f}%"></div>' for k,v in zip(STATES,vals))+'</div>'

def metric_description(key, config=None, event=False):
    """Korean definitions for the attached v0.2 dashboard's calculations."""
    config=config or {}
    if key.startswith('state/'):
        state=key.rsplit('/',1)[-1]
        definitions={
            'active':'비-idle 시간의 비율입니다. Perfetto에서는 idle exit 이후의 시간이며, 폴백에서는 전체 시간에서 idle 누적 시간 차이를 뺀 추정값입니다. 스케줄러 실행률과는 다릅니다.',
            'shallow':'사용자가 shallow로 매핑한 idle 상태의 체류율입니다. 상태 번호만으로 자동 분류하지 않으며 소프트웨어 기록입니다.',
            'deep':'사용자가 deep으로 검증·매핑한 idle 상태의 체류율입니다. 실제 하드웨어 전원 차단의 증거는 아니며 미분류·미관측 시간이 있으면 하한값입니다.',
            'unclassified':'idle 상태는 관측했지만 shallow/deep 매핑이 없는 시간의 비율입니다. deep idle로 합산하지 않습니다.',
            'unknown':'관측 전 초기 구간, 누락·리셋 등으로 상태를 판정할 수 없는 시간의 비율입니다. offline이나 active 상태로 추정하지 않습니다.',
        }
        return definitions.get(state,'해당 코어의 상태별 체류율입니다.')
    if key.startswith('active_freq/'):
        return 'Perfetto의 active 상태와 주파수 구간이 겹친 시간으로 가중한 평균 클럭(MHz)입니다. active 중 클럭 미관측 시간은 제외하며 coverage에 반영합니다.'
    if key.startswith('clock/'):
        return ('Perfetto 주파수 이벤트를 관측한 시간으로 가중한 평균 클럭(MHz)입니다. idle도 포함하며 실제 하드웨어 유효 클럭은 아닙니다.' if event else
                '이 코어가 속한 policy의 양 끝 주파수 샘플 평균을 구간 길이로 가중한 근사 클럭(MHz)입니다. active 구간만의 평균은 아닙니다.')
    if key.startswith('group/'):
        if key.endswith('/all_idle'):
            return '그룹의 모든 코어가 동시에 idle로 관측된 시간의 비율입니다. 물리 클러스터 여부는 설정으로 검증해야 하며 실제 power gating 체류율은 아닙니다.'
        return '코어 상태 미관측 때문에 그룹 전체의 동시 idle 여부를 판정할 수 없는 시간의 비율입니다.'
    if key.startswith(('pmu_detail/','pmu/')):
        name=key.rsplit('/',1)[-1]
        if name=='IPC':
            return '같은 구간의 instructions ÷ cpu-cycles입니다. 그룹은 멤버들의 계수를 합산한 뒤 비율을 구합니다. 코어 IPC의 평균이 아니며 낮은 PMU coverage에 주의하세요.'
        meaning={'cpu-cycles':'PMU가 계수한 CPU cycle 수', 'instructions':'PMU가 계수한 완료(retired) 명령어 수'}.get(name,'설정된 PMU 이벤트의 계수')
        return meaning+'를 실제 측정 초로 나눈 값입니다. M/s는 초당 백만 단위이며, 실행 시간 보정 없는 raw 계수라 낮은 coverage에서는 과소 계수될 수 있습니다.'
    if key.startswith('busy/'):
        return '/proc/stat 누적 시간 차이 중 idle·iowait를 제외한 CPU 사용률입니다. 비-idle 상태 체류율이나 실제 하드웨어 active 시간과는 다릅니다.'
    if key.startswith('idle/'):
        return ('이 코어·상태의 소프트웨어 누적 idle 시간 증가량을 경과 시간으로 나눈 체류율(%)입니다. 하드웨어 진입 성공을 직접 보장하지 않습니다.' if key.endswith('/time') else
                '이 코어·idle 상태의 usage 카운터 증가량을 경과 초로 나눈 진입 횟수(/s)입니다. 체류 시간은 아닙니다.')
    if key.startswith('freq/'):
        return ('policy의 time_in_state 증가량을 경과 시간으로 나눈 해당 주파수 체류율(%)입니다. idle 시간도 포함하며 커널 통계 단위를 환산합니다.' if '/time_in_state/' in key else
                'policy의 scaling_cur_freq 양 끝 샘플 평균을 구간 길이로 가중한 주파수(MHz)입니다. 실제 유효 클럭이나 active-only 평균은 아닙니다.')
    if key.startswith('irq/'):
        return '표시된 IRQ의 누적 발생 횟수 차이를 경과 초로 나눈 값입니다. IRQ handler 수행 시간은 아닙니다.'
    if key.startswith('system/'):
        return {
            'system/ctxt':'시스템 전체의 초당 문맥 전환 횟수입니다. 스레드 전환 빈도이며 전환에 걸린 시간은 아닙니다.',
            'system/intr':'시스템 전체의 초당 IRQ 발생 횟수입니다. 인터럽트 실행 시간은 아닙니다.',
            'system/softirq':'시스템 전체의 초당 softirq 처리 횟수입니다. 처리 시간은 아닙니다.',
        }.get(key,'시스템 누적 카운터 증가량을 경과 초로 나눈 값입니다.')
    if key.startswith('extra/'):
        name=key[6:]
        metric=next((m for m in config.get('metrics',[]) if m['name']==name),{})
        meaning=metric.get('description') or {
            'pcie_l12_residency':'설정된 PCIe L1.2 누적 체류 카운터의 체류율입니다. 링크 enable 설정과 실제 체류는 다릅니다.',
            'pcie_l12_entries':'설정된 PCIe L1.2 진입 카운터의 초당 증가량입니다.',
            'pcie_l12_exits':'설정된 PCIe L1.2 복귀 카운터의 초당 증가량입니다.',
            'dsu_idle':'설정된 DSU 하드웨어 idle 지표입니다. 코어 idle과의 범위 차이를 확인해야 합니다.',
            'mif_freq':'설정된 메모리 인터페이스(MIF) 도메인의 클럭 지표입니다.',
            'int_freq':'설정된 내부 인터커넥트(INT) 도메인의 클럭 지표입니다.',
            'dsu_freq':'설정된 DSU 도메인의 클럭 지표입니다.',
            'pm_qos_latency':'설정된 PM QoS 지연 제약 값입니다. 실제 처리 지연 시간이 아니며 기기별 의미를 확인해야 합니다.',
        }.get(name,'설정된 클러스터 하드웨어 idle 지표입니다.' if 'cluster' in name and 'idle' in name else '사용자가 설정한 벤더 숫자 노드의 지표입니다.')
        calculation={'residency':'누적값 차이 × scale ÷ 경과 초 × 100으로 계산합니다.',
                     'counter':'누적값 차이 × scale ÷ 경과 초로 계산합니다.',
                     'gauge':'양 끝 샘플 평균 × scale을 구간 길이로 가중 평균합니다.'}.get(metric.get('kind'),'')
        return meaning+' '+calculation+' 노드 범위와 단위는 기기에서 검증해야 합니다.'
    return '이름과 Unit 열에 표시된 지표입니다. 데이터 출처와 coverage를 함께 확인하세요.'


def table(keys,a,b):
    rows=[]
    for k in keys:
        x,y=a.get(k,{}),b.get(k,{});u=x.get('unit',y.get('unit',''));v=x.get('mean');z=y.get('mean');d=z-v if v is not None and z is not None and x.get('unit')==y.get('unit') else None
        description=x.get('description') or y.get('description') or metric_description(k)
        rows.append(f'<tr><td>{esc(k)}</td><td class="metric-description" lang="ko">{esc(description)}</td><td>{esc(u)}</td><td>{fmt(v)}</td><td>{fmt(z)}</td><td>{fmt(d)}</td><td>{fmt(x.get("coverage"))} / {fmt(y.get("coverage"))}</td></tr>')
    return '<div class="scroll"><table><thead><tr><th>Metric</th><th class="metric-description">의미 / 해석</th><th>Unit</th><th>Enable</th><th>Disable</th><th>Δ (D−E)</th><th>Coverage % E/D</th></tr></thead><tbody>'+''.join(rows)+'</tbody></table></div>' if rows else '<p class="empty">N/A · configure supported platform counters</p>'

def distribution(bins,c):
    total=defaultdict(int);active=0
    for row in bins:
        q=row['cores'].get(c)
        if not q:continue
        active+=q['active']
        for k,v in q['active_freq_ns'].items():total[int(k)]+=v
    return {k:100*v/active for k,v in total.items()} if active else {},100*sum(total.values())/active if active else None

def frequency_dist(ab,c):
    (a,ca),(b,cb)=[distribution(bins,c) for bins in ab];keys=sorted(a.keys()|b.keys())
    if not keys:return '<div class="empty">N/A · requires event trace with active/frequency overlap</div>'
    def cell(values,coverage,key,cls):
        if coverage is None or coverage<=0:return '<small>N/A</small>'
        v=values.get(key,0)
        return f'<div class="bar {cls}" style="width:{v:.3f}%"></div><small>{fmt(v)}%</small>'
    return '<p class="muted">Known clock coverage of active time: '+fmt(ca)+'% / '+fmt(cb)+'%</p>'+''.join(f'<div class="frow"><span>{k/1000:g} MHz</span><div>{cell(a,ca,k,"aa")}{cell(b,cb,k,"bb")}</div></div>' for k in keys)


CSS='''*{box-sizing:border-box}body{margin:0;background:#eef2f6;color:#172b40;font:14px system-ui,sans-serif}main{max-width:1320px;margin:auto;padding:24px}header{background:#142b40;color:white;border-radius:14px;padding:24px}header p{color:#c3d6e3}h1{font-size:28px;margin:0}h2{font-size:20px;margin:0 0 10px}h3{font-size:15px;margin:8px 0}section{margin:18px 0;background:white;border:1px solid #d6e0e8;border-radius:12px;padding:20px;scroll-margin-top:15px}nav{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}nav a{color:#176a97;text-decoration:none;border:1px solid #c4d6e2;padding:6px 10px;border-radius:6px;background:white}p{line-height:1.55}.muted,small{color:#53687b}.legend{display:flex;gap:18px;flex-wrap:wrap;align-items:center}.dot{display:inline-block;width:11px;height:11px;border-radius:2px;margin-right:5px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:14px}.panel{border:1px solid #dce4eb;border-radius:9px;padding:12px;min-width:0}.kpi{font-size:25px;font-weight:650;margin:8px 0}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{text-align:right;padding:8px;border-bottom:1px solid #e1e8ef;white-space:nowrap}td:first-child,th:first-child{text-align:left}th{background:#f0f4f8}.stack{display:flex;height:25px;border-radius:4px;overflow:hidden;margin:4px 0 10px;background:#e5e9ef}.stack div{color:white;font-size:11px;text-align:center;line-height:25px;overflow:hidden;white-space:nowrap}.stack div:last-child{color:#172b40}.bar{height:10px;border-radius:2px}.aa{background:#166c9d}.bb{background:#c46123}.frow{display:grid;grid-template-columns:95px 1fr;gap:6px;align-items:center;margin:8px 0}svg{display:block;width:100%;font-size:10px;fill:#53687b}.empty{color:#647589;background:#f4f6f8;border-radius:5px;padding:12px}.warning{border-left:4px solid #c46123;padding:8px 12px;background:#fff5e9}.demo{font-weight:bold;color:#8c4414;background:#fff0d8;padding:12px;border-radius:8px}details{margin:8px 0;border-top:1px solid #e3e9ef;padding-top:8px}summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px}input{max-width:100%;padding:8px}button{padding:7px 10px} @media(max-width:600px){main{padding:10px}section{padding:12px}.grid{grid-template-columns:1fr}}'''

CSS += '.metric-description{text-align:left;white-space:normal;min-width:280px;max-width:420px;font-size:13px;line-height:1.55;color:#53687b}'

def report(a,b,out):
    for r in (a,b):
        if r['schema']!=SCHEMA or len(r['samples'])<2 or span(r)<=0:raise ValueError('invalid input run schema or span')
    left,ab,ae=enriched(a);right,bb,be=enriched(b);cores=sorted(set(cpus(a)+cpus(b)),key=lambda c:int(c[3:]));groups=sorted(set(topology(a))|set(topology(b)))
    warn=[]
    for r,e in [(a,ae),(b,be)]:
        warn.extend(r.get('warnings',[]))
        if not e:warn.append(r['label']+': no valid event trace; interval cpuidle counters used, no exact active frequency or simultaneous all-idle.')
        if e and abs(r['trace_analysis']['duration']-r['duration_requested'])>1:warn.append(r['label']+': trace span differs from requested duration.')
        if not r['config'].get('idle_state_map'):warn.append(r['label']+': idle state mapping not supplied; idle is unclassified.')
        if not r['config'].get('clusters'):warn.append(r['label']+': frequency policies are not verified physical clusters.')
        if not any(v is not None for v in r.get('pci_before',{}).values()):warn.append(r['label']+': PCIe setting not independently verified.')
        if r.get('pci_before')!=r.get('pci_after'):warn.append(r['label']+': PCIe setting changed during run.')
        if not (r.get('pmu') or {}).get('intervals'):warn.append(r['label']+': no interval PMU data.')
        elif abs((r.get('pmu') or {}).get('duration',0)-r['duration_requested'])>1.2:warn.append(r['label']+': PMU window differs from requested duration.')
    if a['config']!=b['config'] or topology(a)!=topology(b) or a['samples'][0]['meta']!=b['samples'][0]['meta']:warn.append('Configurations/topology/idle metadata differ. Verify equivalent metric semantics before interpreting deltas.')
    if a['mode']!=b['mode']:warn.append('Mixed synthetic and real data: invalid comparison.')
    if ae!=be:warn.append('Event and fallback sources differ; not directly comparable.')
    if a['interval']!=b['interval'] or abs(span(a)-span(b))>1:warn.append('Collection interval or duration differs.')
    if bool(a.get('pmu'))!=bool(b.get('pmu')):warn.append('PMU enabled for only one run.')
    legend='<div class="legend">'+''.join(f'<span><i class="dot" style="background:{v}"></i>{k.replace("_"," ").title()}</span>' for k,v in COLORS.items() if k in STATES)+'</div>'
    pairlegend='<div class="legend"><span><i class="dot" style="background:#166c9d"></i>Enable</span><span><i class="dot" style="background:#c46123"></i>Disable</span></div>'
    sections=[]
    def sec(id,title,desc,content):sections.append(f'<section id="{id}"><h2>{title}</h2><p class="muted">{desc}</p>{content}</section>')
    def get(s,k):return s.get(k,{}).get('mean')
    def kpi(label,values,unit):
        x,y=values;delta=y-x if x is not None and y is not None else None
        return f'<div class="panel"><small>{label}</small><div class="kpi">{fmt(delta)} {unit}</div><span>{fmt(x)} → {fmt(y)}</span></div>'
    def avg(s,kind):
        if any((get(s,f'state/{c}/unknown') or 0)>=99.999 for c in cores): return None
        if kind=='deep' and any((get(s,f'state/{c}/unclassified') or 0)>0 for c in cores): return None
        vals=[get(s,f'state/{c}/{kind}') for c in cores]
        return sum(vals)/len(vals) if vals and None not in vals else None
    def total_cycles(s):
        vals=[get(s,f'pmu_detail/{c}/cpu-cycles') for c in cores];return sum(vals) if vals and None not in vals else None
    sec('summary','Overview','Δ = Disable − Enable. Core percentages are unweighted means across the displayed cores; CPU cycles are measured PMU rates.', '<div class="grid">'+kpi('CPU cycles', [total_cycles(left),total_cycles(right)],'M/s')+kpi('Core active',[avg(left,'active'),avg(right,'active')],'pp')+kpi('Core deep idle',[avg(left,'deep') if a['config'].get('idle_state_map') else None,avg(right,'deep') if b['config'].get('idle_state_map') else None],'pp')+kpi('Cluster all-cores-idle mean',[mean([[0,get(left,f'group/{g}/all_idle'),1] for g in groups]),mean([[0,get(right,f'group/{g}/all_idle'),1] for g in groups])],'pp')+kpi('PCIe L1.2 residency',[get(left,'extra/pcie_l12_residency'),get(right,'extra/pcie_l12_residency')],'pp')+'</div>')
    duration=max((a.get('trace_analysis') or {}).get('duration',span(a)),(b.get('trace_analysis') or {}).get('duration',span(b)))
    sec('timeline','01 / Per-core timeline','Each vertical strip shows the proportions of time in that interval, not a single sampled state. Clock is the reported DVFS frequency, not a hardware clock measurement. Both independent runs start at elapsed 0 s.',legend+'<h3>Enable · '+('event trace' if ae else 'counter deltas')+'</h3>'+timeline(ab,cores,duration)+'<h3>Disable · '+('event trace' if be else 'counter deltas')+'</h3>'+timeline(bb,cores,duration)+'<div class="grid">'+''.join(f'<div class="panel"><h3>{c} · clock (MHz)</h3>{line(left,right,"clock/"+c)}<h3>Active (%)</h3>{line(left,right,"state/"+c+"/active",True)}</div>' for c in cores)+'</div>')
    sec('residency','02 / Core residency','Full-run interval-weighted observed state proportions. Unknown and unclassified are not deep idle; classified percentages are lower bounds if coverage is incomplete.',legend+''.join(f'<h3>{c}</h3><small>Enable</small>{stack([get(left,f"state/{c}/{k}") for k in STATES])}<small>Disable</small>{stack([get(right,f"state/{c}/{k}") for k in STATES])}' for c in cores)+table([f'state/{c}/{k}' for c in cores for k in STATES],left,right))
    sec('frequency','03 / Active frequency distribution','Active × clock overlap from event trace, denominator = all known-active time; missing clock time stays uncovered. Sampled policy clock is not active-weighted.',pairlegend+'<div class="grid">'+''.join(f'<div class="panel"><h3>{c}</h3>{frequency_dist([ab,bb],c)}<h3>Active-weighted clock (MHz)</h3>{line(left,right,"active_freq/"+c)}</div>' for c in cores)+'</div>'+table([k for k in sorted(left.keys()|right.keys()) if '/time_in_state/' in k],left,right))
    gkeys=[f'group/{g}/{m}' for g in groups for m in ('all_idle','unknown')]; vendor=[k for k in sorted(left.keys()|right.keys()) if k.startswith('extra/') and any(t in k.lower() for t in ('cluster','dsu','mif','int_freq','qos'))]
    sec('cluster','04 / Cluster & shared subsystem','All-cores-idle is a simultaneous software state, not HW power gating. Actual cluster/DSU HW residency and MIF/INT/DSU clocks require configured vendor counters.',pairlegend+'<div class="grid">'+''.join(f'<div class="panel"><h3>{esc(g)} · all cores idle (%)</h3>{line(left,right,"group/"+g+"/all_idle",True)}<small>CPU membership E/D: {esc(topology(a).get(g))} / {esc(topology(b).get(g))}</small></div>' for g in groups)+'</div>'+table(gkeys+vendor,left,right)+''.join(f'<h3>{esc(k)}</h3>{line(left,right,k,left.get(k,right.get(k,{})).get("unit")=="%")}' for k in vendor))
    pmukeys=[f'pmu_detail/{g}/{e}' for g in cores+groups for e in ('cpu-cycles','instructions','IPC')]
    sec('pmu','05 / PMU counters','Unscaled raw counts per second. Low enabled/running coverage can undercount; inspect coverage before comparing. IPC uses paired cycles and instructions. Windows are independently started.',pairlegend+'<div class="grid">'+''.join(f'<div class="panel"><h3>{esc(g)} · cycles (M/s)</h3>{line(left,right,"pmu_detail/"+g+"/cpu-cycles")}<h3>Instructions (M/s)</h3>{line(left,right,"pmu_detail/"+g+"/instructions")}<h3>IPC</h3>{line(left,right,"pmu_detail/"+g+"/IPC")}</div>' for g in groups+cores)+'</div>'+table(pmukeys,left,right))
    pci=[k for k in sorted(left.keys()|right.keys()) if k.startswith('extra/pcie')];sec('pcie','06 / PCIe link state','ASPM enable bits do not prove actual L1.2 residency. Vendor counters are optional; absent values remain N/A.',table(pci,left,right)+''.join(f'<h3>{esc(k)}</h3>{line(left,right,k,left.get(k,right.get(k,{})).get("unit")=="%")}' for k in pci)+ '<details><summary>PCIe enable bits (before / after)</summary><pre>'+esc(json.dumps({r['label']:[r.get('pci_before'),r.get('pci_after')] for r in (a,b)},indent=2))+'</pre></details>')
    extra=[k for k in sorted(left.keys()|right.keys()) if k.startswith(('irq/','system/','busy/')) or k.endswith('/usage')];sec('diagnostics','07 / Supporting diagnostics','Scheduler busy is not identical to non-idle state. IRQ counts are not IRQ execution time.', '<details><summary>IRQ, context switches, busy and idle entries</summary>'+table(extra,left,right)+'</details><details><summary>Raw PMU output</summary><pre>'+esc('\n\n'.join((r.get('pmu') or {}).get('raw','Not collected') for r in (a,b)))+'</pre></details><details><summary>Configuration & topology</summary><pre>'+esc(json.dumps([{'label':r['label'],'config':{**r['config'],'metrics':[m for m in r['config'].get('metrics',[]) if m['unit'] not in ('mA','A','uA','µA','mV','V','uV','µV')]},'meta':r['samples'][0]['meta'],'duration':span(r),'trace_duration':(r.get('trace_analysis') or {}).get('duration'),'pmu_duration':(r.get('pmu') or {}).get('duration')} for r in (a,b)],indent=2))+'</pre></details>')
    nav=''.join(f'<a href="#{k}">{n}</a>' for k,n in [('summary','Overview'),('timeline','Timeline'),('residency','Residency'),('frequency','Frequency'),('cluster','Cluster'),('pmu','PMU'),('pcie','PCIe'),('diagnostics','Diagnostics')]);doc=f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>PCIe L1.2 CPU activity comparison</title><style>{CSS}</style><main><header><h1>PCIe L1.2 · CPU activity comparison</h1><p>Independent A/B measurements · elapsed-time alignment · offline report</p><div>{esc(a["label"])} · {span(a):.2f}s &nbsp; | &nbsp; {esc(b["label"])} · {span(b):.2f}s</div></header><nav>{nav}</nav>{pairlegend}'+ ('<p class="demo">SYNTHETIC DEMO — not measured hardware data.</p>' if 'demo' in (a['mode'],b['mode']) else '')+('<div class="warning">'+'<br>'.join(esc(w) for w in dict.fromkeys(warn))+'</div>' if warn else '')+''.join(sections)+'<p class="muted">CPU activity and residency are explanatory indicators, not direct evidence of measured current or power. Independent runs do not establish event-by-event causality.</p></main></html>'
    out=Path(out);out.parent.mkdir(parents=True,exist_ok=True);out.write_text(doc,encoding='utf-8');print(out)

def demo(label,disabled):
    cfg={'clusters':{'cluster0':[0,1,2,3],'cluster1':[4,5,6],'cluster2':[7]},'idle_state_map':{'default':{'0':'shallow','1':'deep'}},'metrics':[]}
    for name in ['pcie_l12_residency','cluster0_deep_idle','cluster1_deep_idle','cluster2_deep_idle']:
        cfg['metrics'].append({'name':name,'path':'/sys/example/'+name,'kind':'residency','unit':'%','scale':1e-6})
    cfg['metrics'].append({'name':'pcie_l12_entries','path':'/sys/example/entries','kind':'counter','unit':'entries/s','scale':1})
    cores=['cpu'+str(i) for i in range(8)];samples=[];events=[];pmu_rows={};intervals=[]
    meta={f'idle/{c}/state{i}':n for c in cores for i,n in [(0,'Shallow (demo)'),(1,'Deep (demo)')]}
    for i,g in enumerate(cfg['clusters'].values()):meta[f'freq/policy{i}/related_cpus']=' '.join(map(str,g))
    busy=25 if disabled else 20;deep=20 if disabled else 65;shallow=100-busy-deep
    for t in range(61):
        metrics={};cpu={c:[busy*t,0,0,(100-busy)*t,0,0,0,0] for c in cores}
        for c in cores:metrics.update({f'idle/{c}/state0/time':t*shallow*10000,f'idle/{c}/state1/time':t*deep*10000,f'idle/{c}/state1/usage':t*10})
        for i in range(3):metrics.update({f'freq/policy{i}/scaling_cur_freq':800000+200000*i+400000*disabled,f'freq/policy{i}/time_in_state/800000':t*(35 if disabled else 70),f'freq/policy{i}/time_in_state/1200000':t*(65 if disabled else 30)})
        for name,v in [('pcie_l12_residency',0 if disabled else 70),('cluster0_deep_idle',12 if disabled else 55),('cluster1_deep_idle',18 if disabled else 60),('cluster2_deep_idle',20 if disabled else 65)]:metrics['extra/'+name]=t*v*10000
        metrics['extra/pcie_l12_entries']=t*(0 if disabled else 15)
        samples.append({'t':t,'span':.01,'cpu':cpu,'metrics':metrics,'meta':meta})
        if t==60:break
        rr={}
        for i,c in enumerate(cores):
            # distinct phase and duty variation; sample fallback is deliberately independent.
            phase=i*3000000;start=t*NS+phase;act=int((busy/100+.025*math.sin(t*.7+i))*NS);sh=int(shallow/100*NS)
            events += [(start,i,'cpuidle',-1),(start,i,'cpufreq',800000+200000*(i//3)+400000*disabled+200000*(t%3)),(start+act,i,'cpuidle',0),(start+act+sh,i,'cpuidle',1)]
            cyc=int((200e6 if disabled else 166666666.6667)*(1+.1*math.sin(t*.4+i))) if i else (200000000 if disabled else (166666666 if t<59 else 166666706));ins=133333333 if i or t<59 else 133333353
            for e,count in [('cpu-cycles',cyc),('instructions',ins)]:
                key=c+'/'+e;rr[key]={'count':count,'coverage_pct':100};pmu_rows.setdefault(key,{'count':0,'coverage_pct':100})['count']+=count
        intervals.append({'start':t,'end':t+1,'rows':rr})
    events.sort();r={'schema':SCHEMA,'label':label,'mode':'demo','duration_requested':60,'interval':1,'config':cfg,'samples':samples,'warnings':[],'pci_before':{'demo/l1_2_aspm':'0' if disabled else '1'},'pci_after':{'demo/l1_2_aspm':'0' if disabled else '1'},'pmu':{'duration':60,'rows':pmu_rows,'intervals':intervals,'returncode':0,'raw':'Synthetic demo'}}
    r['trace_analysis']=aggregate(events,0,60*NS,cores,topology(r),cfg);return r
