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
    seen = orders.loc[orders.date < start+pd.Timedelta(weeks=5)]
    pending = seen.loc[seen.end >= start+pd.Timedelta(weeks=5)]
    weekly_sizes = holdout.groupby((holdout.date-start).dt.days//7).size()
    print('week5 cohort',len(seen),seen.y.sum(),len(pending),pending.y.sum(),
          'weekly slots',weekly_sizes.tolist(),(weekly_sizes//20).sum())
    report.to_csv('monitor.csv',index=False)
    print('monitor',report.to_string(index=False))
    print('first corrected crossing',report.loc[report.upper_14<boundary,'week'].min())
def replay(frame, start, raw, adjusted):
    """Follow the fixed 14-day entry cohort. Stop before the extract horizon."""
    boundary = 1 / 11
    added = (raw < boundary) & (adjusted >= boundary)
    removed = (raw >= boundary) & (adjusted < boundary)
    orders = frame.loc[added]
    final_late = int(orders.y.sum())
    total_loss_change = int(added.sum()-11*final_late-removed.sum()+11*frame.loc[removed,'y'].sum())
    rows = []
    for week in range(1,15):
        check = start + pd.Timedelta(weeks=week)
        if check > pd.Timestamp('2018-10-17'):
            break
        eligible = orders.loc[(orders.date < check) & (orders.end < check)]
        n,k = len(eligible), int(eligible.y.sum())
        upper = 1.0 if n==k else beta.ppf(1-.05/14,k+1,n-k)
        rows.append(dict(start=start.date(),week=week,check=check.date(),added=int(added.sum()),
                         removed=int(removed.sum()),final_late=final_late,delta_total=total_loss_change,
                         mature=n,late=k,upper=upper,signal=upper<boundary))
    return rows
