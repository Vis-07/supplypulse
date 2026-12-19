"""Retrospective weekly checks on added alerts with expired promises."""
import numpy as np
import pandas as pd
from scipy.stats import beta

def monitor(holdout, start, raw, adjusted):
    boundary = 1/11
    added = (raw < boundary) & (adjusted >= boundary)
    assert added.sum()==5874 and holdout.y.to_numpy()[added].sum()==267
    orders = holdout.loc[added]
    history = []
    for week in range(1,15):
        check = start + pd.Timedelta(weeks=week)
        seen = orders.loc[orders.date < check]
        mature = seen.loc[seen.end < check]
        n, k = len(mature), int(mature.y.sum())
        def upper(alpha):
            return 1.0 if k==n else beta.ppf(1-alpha,k+1,n-k)
        history.append([week,check.date(),len(seen),n,k,k/n if n else np.nan,
                        upper(.05),upper(.05/14),(k+len(seen)-n)/len(seen) if len(seen) else np.nan])
    report=pd.DataFrame(history,columns='week check_date added mature late rate upper_single upper_14 worst_pending'.split())
    report.to_csv('monitor.csv',index=False)
    print('monitor',report.to_string(index=False))
    print('first corrected crossing',report.loc[report.upper_14<boundary,'week'].min())
