import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from sklearn.metrics import roc_auc_score as auc, average_precision_score as ap
from sklearn.linear_model import LogisticRegression
from scipy.special import expit, logit
from sklearn.base import clone

def logits(s):
    s=np.asarray(s,dtype=float)
    return np.log((s+1e-6)/(1-s+1e-6))

def fitmap(s,y):
    return LogisticRegression(C=1e4).fit(logits(s)[:,None],y)

def applymap(model,s):
    return model.predict_proba(logits(s)[:,None])[:,1]

def loss(s,y,r=10):
    z=s>=1/(1+r)
    return np.where(z,1-y,r*y)

def diagnostics(s,y):
    g=pd.DataFrame(dict(s=s,y=y)).groupby(np.minimum((10*s).astype(int),9))
    return [auc(y,s),ap(y,s),ap(y,s)/y.mean(),np.mean((s-y)**2),
            (g.mean().diff(axis=1).y.abs()*g.size()).sum()/len(y),
            s.mean()-y.mean(),fitmap(s,y).coef_[0,0]]

def extra(name,dataset,t,v,h,c,xt,m,X,pred,base,p,q,weeks,W,ci):
    y=h.y.to_numpy()
    raw=pred(h)
    for tag,part in [('fit',t),('cal',v),('test',h)]:
        for label,s in [('raw',pred(part)),('lookup',base(part))]:
            print('period',name,tag,label,*diagnostics(s,part.y.to_numpy()))
    for tag,s in [('schedule',p),('adjusted',q),('raw',raw)]:
        print('scores',name,tag,*diagnostics(s,y))
    if name=='DataCo':
        print(h.groupby('mode').y.agg(['size','mean']))
        return
    for part in (v,h):
        frame=part.assign(transit=(pd.to_datetime(part.order_delivered_customer_date).dt.normalize()-part.date).dt.days)
        print(frame.groupby(frame.date.dt.strftime('%Y-%m')).agg(n=('y','size'),rate=('y','mean'),term=('term','mean'),actual=('transit','mean')))
    for days in (30,60,90):
        keep=(h.end<=pd.Timestamp('2018-10-17')-pd.Timedelta(days=days)).to_numpy()
        print('mature',days,keep.sum(),y[keep].mean(),loss(raw,y)[keep].sum(),loss(q,y)[keep].sum(),auc(y[keep],raw[keep]))
    # Update using only orders whose promise has passed before each block.
    pool=dataset[dataset.date>=v.date.min()]
    pool_scores=pred(pool)
    rolling=np.zeros(len(y))
    em=np.zeros(len(y))
    for j in np.unique(weeks):
        day=c+pd.Timedelta(days=int(j)*7)
        ix=weeks==j
        past=(pool.end.lt(day)&pool.date.lt(day)&pool.end.ge(day-pd.Timedelta(days=42))).to_numpy()
        rolling[ix]=applymap(fitmap(pool_scores[past],pool.y.to_numpy()[past]),raw[ix])
        source=v.y.mean()
        prior=source
        for _ in range(500):
            corrected=expit(logit(q[ix])+logit(np.clip(prior,1e-8,1-1e-8))-logit(source))
            updated=corrected.mean()
            if abs(updated-prior)<1e-8: break
            prior=updated
        em[ix]=corrected
        print('em_week',j,past.sum(),updated)
    audit_policies(y,raw,q,weeks,W,t.y.mean(),v.y.mean(),pool,pool_scores,c,em,rolling)
    cols=xt.columns.drop('month')
    short=clone(m).fit(xt[cols],t.y)
    predict=lambda s:short.predict_proba(X(s).reindex(columns=cols,fill_value=0))[:,1]
    bare=predict(h)
    adj=applymap(fitmap(predict(v),v.y),bare)
    for label,s in [('train',np.full(len(y),t.y.mean())),('raw',raw),('adjusted',q),('rolling',rolling),('EM',em),('noMonth',bare),('noMonthAdj',adj)]:
        print('policy',label,auc(y,s),*[((s>=1/(1+r)).sum(),int(y[s>=1/(1+r)].sum()),int(loss(s,y,r).sum())) for r in (5,10)])
    rng=np.random.default_rng(42)
    # Bootstrap within each class to vary the prior while holding conditional distributions fixed.
    for rate in [.02,.05,.1,.15,.2]:
        totals=[]
        for rep in range(500):
            idx=np.concatenate([rng.choice(np.flatnonzero(y==b),n) for b,n in [(1,int(10000*rate)),(0,10000-int(10000*rate))]])
            oracle=expit(logit(q[idx])+logit(rate)-logit(v.y.mean()))
            totals.append([loss(s,y[idx]).mean() for s in (raw[idx],q[idx],oracle)])
        print('imposed',rate,np.mean(totals,axis=0))
    rows=[]
    from monitor import replay
    import extended
    checks=[]
    followup=[]
    for day in pd.date_range(end=pd.Timestamp('2018-08-16'),periods=28,freq='14D'):
        cut=day-pd.Timedelta(days=90)
        tr=dataset[dataset.date.lt(cut)&dataset.end.lt(cut)]
        ca=dataset[dataset.date.ge(cut)&dataset.date.lt(day)&dataset.end.lt(day)]
        te=dataset[dataset.date.ge(day)&dataset.date.lt(day+pd.Timedelta(days=14))]
        train=X(tr)
        model=clone(m).fit(train,tr.y)
        score=lambda s:model.predict_proba(X(s).reindex(columns=train.columns,fill_value=0))[:,1]
        fit=fitmap(score(ca),ca.y)
        a=score(te)
        b=applymap(fit,a)
        yy=te.y.to_numpy()
        checks.extend(extended.follow(te,day,a,b))
        followup.extend(replay(te,day,a,b))
        rows.append([day.date(),tr.y.mean(),logit(ca.y.mean())-logit(tr.y.mean()),len(tr),len(ca),len(te),ca.y.mean(),yy.mean(),logit(yy.mean())-logit(ca.y.mean()),(loss(b,yy)-loss(a,yy)).mean(),a.mean()-yy.mean(),b.mean()-yy.mean(),fitmap(a,yy).coef_[0,0],fitmap(b,yy).coef_[0,0],auc(yy,a)])
    out=pd.DataFrame(rows,columns='start train_rate known train_n cal_n test_n cal_rate test_rate shift delta raw_gap adjusted_gap raw_slope adjusted_slope auc'.split())
    follow=pd.DataFrame(followup)
    extended.report(checks,out,follow)
    follow.to_csv('refit_monitor.csv',index=False)
    groups=follow.groupby('start')
    assert np.allclose(groups.delta_total.first().to_numpy()/out.test_n,out.delta)
    for w in [2,5,8,14]:
        part=follow[follow.week<=w].groupby('start')
        print('monitor replay',w,pd.crosstab(np.sign(part.delta_total.first()),part.signal.max()))
    band=0.005
    print('materiality',band,(out.delta < -band).sum(),(out.delta.abs() <= band).sum(),(out.delta > band).sum())
    correlations(out)
    out.to_csv('origins.csv',index=False)
    print('origins',out['shift'].corr(out.delta),out['shift'].corr(out.delta,method='spearman'),(out.delta<0).sum(),(out.delta>0).sum(),(out['shift']*out.delta<0).sum(),out.auc.min(),out.auc.max())
    fig,axis=plt.subplots(figsize=(3.45,2.35),layout='constrained')
    axis.axhline(0,color='.5',lw=.8)
    axis.axvline(0,color='.5',lw=.8)
    axis.scatter(out['shift'],out.delta,color='#135785',s=18,alpha=.8)
    axis.set(xlabel='Test minus calibration log odds',ylabel='Change in loss per order')
    axis.tick_params(labelsize=8)
    fig.savefig('origins.pdf')

from scipy.optimize import minimize_scalar
from scipy.stats import rankdata

def audit_policies(y, raw, q, weeks, W, train_rate, cal_rate, pool, pool_scores, c, em, rolling):
    # Independent maximization of label-shift log likelihood on the closed unit interval.
    policies={'silent':np.zeros(len(y)), 'raw':raw, 'fixed':q}
    for days in [28,42,84]:
        values=np.zeros(len(y))
        for j in np.unique(weeks):
            day=c+pd.Timedelta(days=7*int(j))
            past=(pool.end.lt(day)&pool.date.lt(day)&pool.end.ge(day-pd.Timedelta(days=days))).to_numpy()
            values[weeks==j]=applymap(fitmap(pool_scores[past],pool.y.to_numpy()[past]),raw[weeks==j])
        policies[str(days)]=values
    assert np.allclose(policies['42'],rolling)
    audit=[]
    for tag,s,source in [('cal',q,cal_rate),('train',raw.astype(float),train_rate)]:
        values=np.zeros(len(y))
        for j in np.unique(weeks):
            z=weeks==j
            a=s[z]/source
            b=(1-s[z])/(1-source)
            def objective(p):
                return -np.log(p*a+(1-p)*b).mean()
            opt=minimize_scalar(objective,bounds=(0,1),method='bounded',options={'xatol':1e-12})
            peak=min([0.,1.,opt.x],key=objective)
            prior=source
            for step in range(500):
                adjusted=prior*a/(prior*a+(1-prior)*b)
                new=adjusted.mean()
                if abs(new-prior)<1e-8: break
                prior=new
            values[z]=adjusted
            audit.append([tag,j,y[z].mean(),s[z].mean(),new,peak,step+1,objective(new)-objective(peak)])
        if tag=='cal':
            assert np.array_equal(values>=1/11,em>=1/11)
        policies[tag]=values
    pd.DataFrame(audit,columns='source week observed mean_score em optimum iterations gap'.split()).to_csv('em_check.csv',index=False)
    n=np.bincount(weeks)
    for ratio in [5,10]:
        original=np.bincount(weeks,weights=loss(raw,y,ratio))
        for label,s in list(policies.items())+[('queue',raw)]:
            flag=(s>=1/(1+ratio)).astype(float)
            if label=='queue':
                for j in np.unique(weeks):
                    z=weeks==j
                    slots=n[j]//20
                    cut=np.sort(s[z])[-slots]
                    flag[z]=(s[z]>cut)+(s[z]==cut)*(slots-(s[z]>cut).sum())/(s[z]==cut).sum()
            totals=np.bincount(weeks,weights=flag*(1-y)+ratio*(1-flag)*y)
            print('comparison',ratio,label,flag.sum(),totals.sum(),(totals-original).sum()/len(y),np.quantile(W@(totals-original)/(W@n),[.025,.975]))
    for rate in [.02,.05,.1,.15,.2]:
        oracle=expit(logit(q)+logit(rate)-logit(cal_rate))
        def projected(s):
            errors=loss(s,y)
            return sum(weight*(W@np.bincount(weeks,weights=errors*(y==v)))/(W@np.bincount(weeks,weights=(y==v).astype(float))) for v,weight in [(1,rate),(0,1-rate)])
        estimates=[projected(s) for s in [raw,q,oracle]]
        print('projected',rate,np.quantile(estimates+[estimates[1]-estimates[0]],[.025,.975],axis=1))
    for d in [30,60,90]:
        print('silent maturity',d,10*y[(pool[pool.date.ge(c)].end<=pd.Timestamp('2018-10-17')-pd.Timedelta(days=d)).to_numpy()].sum())

def correlations(out):
    rng=np.random.default_rng(42)
    n=len(out)
    pairs=[('shift','delta'),('known','shift'),('known','delta')]
    for size in [4,7]:
        idx=((rng.integers(0,n,size=(10000,n//size,1))+np.arange(size))%n).reshape(-1,n)
        for x,y in pairs:
            for rank in [False,True]:
                def center(z):
                    a=out[z].to_numpy()[idx]
                    if rank: a=rankdata(a,axis=1)
                    return a-a.mean(1,keepdims=True)
                a,b=center(x),center(y)
                r=(a*b).sum(1)/np.sqrt((a*a).sum(1)*(b*b).sum(1))
                print('correlation',size,x,y,rank,out[x].corr(out[y],method='spearman' if rank else 'pearson'),np.quantile(r,[.025,.975]))
    print('ties',sum(out.delta==0),sum(out['shift']==0),out.delta.abs().min(),sum(out.known*out['shift']>0))
