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
