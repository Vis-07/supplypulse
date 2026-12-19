"""Checks on aggregate outputs. Does not replace independent data review."""
from pathlib import Path
from sys import argv
import numpy as np
import pandas as pd
from scipy.stats import binom

lines=Path(argv[1] if len(argv)>1 else 'results.txt').read_text().splitlines()
reference=Path('results.txt').read_text().splitlines()
assert lines[1:6]==reference[1:6]
for prefix in ('scores ', 'mature ', 'comparison ', 'imposed ', 'projected ', 'paired ', 'correlation ', 'migration ', 'origins ', 'capacity '):
    selected=lambda rows:[line for line in rows if line.startswith(prefix)]
    assert selected(lines) and selected(lines)==selected(reference),prefix
d=pd.read_csv('origins.csv')
assert len(d)==28 and (d.delta==0).sum()==0
assert [(d.delta<-.005).sum(),(abs(d.delta)<=.005).sum(),(d.delta>.005).sum()]==[9,8,11]
assert (d.known*d['shift']>0).sum()==11
assert (d.delta*d['shift']<0).sum()==21
e=pd.read_csv('em_check.csv')
assert len(e)==28 and abs(e.em-e.optimum).max()<3e-7
w=pd.read_csv('monitor.csv')
assert len(w)==14 and w.added.iloc[-1]==5874
signal=binom.cdf(w.late,w.mature,1/11)<.05/14
assert np.array_equal(signal,w.upper_14<1/11)
assert w.week[signal].tolist()==list(range(5,15))
assert 5607-267*10==8807-5870
assert 950-81+(675-81)*10==6809
for name in ('policy','origins','workload'):
    assert Path(name+'.pdf').read_bytes().startswith(b'%PDF')
print('Aggregate checks passed')

# Recompute signals from counts, without using the beta quantile implementation.
refits=pd.read_csv('refit_monitor.csv')
assert refits.start.nunique()==28
assert np.array_equal(binom.cdf(refits.late,refits.mature,1/11)<.05/14,refits.signal)
for week,expected in [(2,(0,0)),(5,(7,1)),(8,(9,1))]:
    snapshot=refits[refits.week==week]
    assert len(snapshot)==28
    triggered=refits[(refits.week<=week)&refits.signal].drop_duplicates('start')
    assert ((triggered.delta_total>0).sum(),(triggered.delta_total<0).sum())==expected
assert w.added.iloc[4]-w.mature.iloc[4]==950
import ast
cohort=next(row for row in lines if row.startswith('week5 cohort'))
assert cohort.startswith('week5 cohort 1098 39 950 38 ')
assert sum(n//20 for n in ast.literal_eval(cohort.split('weekly slots ')[1].rsplit(' ',1)[0]))==950
print('Refit and queue checks passed')

# Independently reconstruct tail decisions and direction-specific counts.
from scipy.stats import binomtest
ext=pd.read_csv("monitor_extensions.csv")
counts=pd.read_csv("monitor_intervals.csv")
assert len(ext)==224 and len(counts)==36
assert np.array_equal(ext.drop_signal,binom.sf(ext.dropped_late-1,ext.dropped_mature,1/11)<.05/28)
assert np.array_equal(ext.symmetric,ext.drop_signal|(binom.cdf(ext.k,ext.n,1/11)<.05/28))
assert np.array_equal(ext.weighted,(ext.n>=100)&(ext.weighted_upper<1/11))
assert not ext.drop_signal.any()
assert not ext.loc[ext.start=='2018-02-15','weighted'].any()
assert not ext.loc[ext.original,'n'].lt(100).any()
for row in counts.itertuples():
    eligible=d.loc[d.delta*row.sign>row.band,'start']
    alerts=ext.loc[ext.start.isin(eligible)&(ext.week<=row.week)&ext[row.method],'start'].nunique()
    assert alerts==row.signals and len(eligible)==row.total
    assert np.allclose(binomtest(alerts,len(eligible)).proportion_ci(),[row.low,row.high])
print('All 36 monitor comparisons passed')
