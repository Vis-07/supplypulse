"""Run python ablations.py DATA_DIRECTORY from the analysis folder."""
import extended, runpy, numpy as np, pandas as pd, os, sys
from pathlib import Path
here=Path(__file__).resolve().parent
sys.argv[1]=str(Path(sys.argv[1]).resolve())
folder=here/'ablation_run'
folder.mkdir(exist_ok=True)
os.chdir(folder)
base=extended.follow
rows=[]
def compare(frame,start,raw,adjusted):
    original=base(frame,start,raw,adjusted)
    add=frame.loc[(raw<1/11)&(adjusted>=1/11)]
    for row in original:
        day=start+pd.Timedelta(weeks=row['week'])
        seen=add.loc[add.date<day]
        n,k=row['n'],row['k']
        for divisor in (14,42):
            pooled=extended.upper(k,n,.05/divisor)
            weighted=0. if len(seen) else 1.
            for _,group in seen.groupby(np.digitize(seen.term,[14,28],right=True)):
                done=group.loc[group.end<day]
                weighted+=len(group)/len(seen)*extended.upper(int(done.y.sum()),len(done),.05/divisor)
            if divisor==42: assert np.isclose(weighted,row['weighted_upper'])
            for method,bound in [('pooled',pooled),('stratified',weighted)]:
                rows.append([row['start'],row['week'],method,divisor,n,bound,n>=100 and bound<1/11])
    return original
extended.follow=compare
runpy.run_path(str(here/'evaluate.py'),run_name='__main__')
df=pd.DataFrame(rows,columns='start week rule divisor mature bound warn'.split())
assert len(df)==896
df.to_csv(here/'ablation_checks.csv',index=False)
out=pd.read_csv('origins.csv',parse_dates=['start']).set_index('start')
df.start=pd.to_datetime(df.start)
for w in (5,8):
    flags=df[df.week<=w].groupby(['rule','divisor','start']).warn.max().unstack()
    print(w,flags.T.groupby(out.delta>0).sum(),flags[pd.Timestamp('2018-02-15')])
