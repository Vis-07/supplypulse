"""Exploratory follow-up of additions and removals, using eight common weekly looks."""
import numpy as np
import pandas as pd
from scipy.stats import beta

def interval(k,n):
    return (0 if k==0 else beta.ppf(.025,k,n-k+1),
            1 if k==n else beta.ppf(.975,k+1,n-k))

def upper(k,n,alpha):
    return 1 if n==k else beta.ppf(1-alpha,k+1,n-k)

def follow(frame,start,raw,adjusted):
    threshold=1/11
    add=frame.loc[(raw<threshold)&(adjusted>=threshold)]
    drop=frame.loc[(raw>=threshold)&(adjusted<threshold)]
    rows=[]
    for w in range(1,9):
        day=start+pd.Timedelta(weeks=w)
        seen=add.loc[add.date<day]
        mature=seen.loc[seen.end<day]
        removed=drop.loc[(drop.date<day)&(drop.end<day)]
        n,k=len(mature),int(mature.y.sum())
        m,h=len(removed),int(removed.y.sum())
        # Split the family error budget across directions in the combined rule.
        lower=0 if not h else beta.ppf(.05/28,h,m-h+1)
        u=upper(k,n,.05/28)
        bound=0.
        rate=0.
        for _,part in seen.groupby(np.digitize(seen.term,[14,28],right=True)):
            done=part.loc[part.end<day]
            weight=len(part)/len(seen)
            bound+=weight*upper(int(done.y.sum()),len(done),.05/42)
            rate+=weight*(done.y.mean() if len(done) else np.nan)
        rows.append(dict(start=start.date(),week=w,added_seen=len(seen),n=n,k=k,
                         dropped_mature=m,dropped_late=h,lower=lower,upper=u,
                         original=upper(k,n,.05/14)<threshold,
                         symmetric=(u<threshold or lower>threshold),
                         drop_signal=lower>threshold,weighted_rate=rate if len(seen) else np.nan,
                         weighted_upper=bound if len(seen) else 1,
                         weighted=n>=100 and bound<threshold))
    return rows

def report(rows,out,baseline):
    df=pd.DataFrame(rows)
    old=baseline.loc[baseline.week<=8]
    assert np.array_equal(df.original,old.signal) and np.array_equal(df.n,old.mature)
    df.to_csv('monitor_extensions.csv',index=False)
    table=[]
    for method in ['original','symmetric','weighted']:
        for band in [0,.005]:
            for sign in [1,-1]:
                mask=out.delta*sign>band
                for week in [2,5,8]:
                    signal=df[df.week<=week].groupby('start')[method].max().reindex(out.start)
                    assert not signal.isna().any()
                    k=int(signal.to_numpy()[mask].sum())
                    n=int(mask.sum())
                    table.append([method,band,sign,week,k,n,*interval(k,n)])
    summary=pd.DataFrame(table,columns='method band sign week signals total low high'.split())
    summary.to_csv('monitor_intervals.csv',index=False)
