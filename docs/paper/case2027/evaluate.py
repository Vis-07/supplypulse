from pathlib import Path
import numpy as np, pandas as pd, sklearn, xgboost, matplotlib.pyplot as plt
from xgboost import XGBClassifier
from sklearn.metrics import roc_auc_score as auc, average_precision_score as ap
from sklearn.linear_model import LogisticRegression
import sys, hashlib
root=Path(sys.argv[1])
print(pd.__version__, np.__version__, sklearn.__version__, xgboost.__version__)
def read(name, **kw):
    p=next(root.rglob(name+'.csv'))
    print(name,hashlib.sha256(p.read_bytes()).hexdigest())
    return pd.read_csv(p,**kw)
o=read('olist_orders_dataset').dropna(subset=['order_delivered_customer_date'])
o=o.merge(read('olist_customers_dataset'),on='customer_id',validate='1:1')
i=read('olist_order_items_dataset').merge(read('olist_sellers_dataset'),on='seller_id',validate='m:1')
o=o.merge(i.groupby('order_id').agg(origin=('seller_state','first'),n=('price','size'),value=('price','sum'),fee=('freight_value','sum'),sellers=('seller_id','nunique')),on='order_id',validate='1:1')
o=o[o.sellers==1].copy()
o['date']=pd.to_datetime(o.order_purchase_timestamp).dt.normalize()
o['end']=pd.to_datetime(o.order_estimated_delivery_date).dt.normalize()
o['y']=(pd.to_datetime(o.order_delivered_customer_date).dt.normalize()>o.end).astype(int)
o['term']=(o.end-o.date).dt.days
o['local']=(o.origin==o.customer_state).astype(int)
d=read('DataCoSupplyChainDataset',encoding='latin1')
for c in ['Late_delivery_risk','Days for shipment (scheduled)','order date (DateOrders)','Order Region','Shipping Mode']:
    assert d.groupby('Order Id')[c].nunique().max()==1
d=d.groupby('Order Id').agg(y=('Late_delivery_risk','first'),term=('Days for shipment (scheduled)','first'),date=('order date (DateOrders)','first'),region=('Order Region','first'),mode=('Shipping Mode','first'),value=('Sales','sum'),n=('Order Item Quantity','sum'),real=('Days for shipping (real)','max'))
print('max duration',d.real.max(),'proxy agreement',((d.real>d.term)==d.y).mean())
d.date=pd.to_datetime(d.date,format='%m/%d/%Y %H:%M').dt.normalize()
d['end']=d.date+pd.Timedelta(days=30)
fig,ax=plt.subplots(2,2,figsize=(7,4.4),layout='constrained')
def study(a,name,cols):
    dataset=a=a.sort_values('date')
    a['weekday']=a.date.dt.weekday
    a['month']=a.date.dt.month
    b,c=a.date.quantile([.6,.8]).dt.normalize()
    t=a[a.end.lt(b)&a.date.lt(b)]
    v=a[a.date.ge(b)&a.date.lt(c)&a.end.lt(c)]
    h=a[a.date.ge(c)]
    print(name,a.date.min(),b,c,a.date.max(),[(len(s),s.y.sum(),s.y.mean()) for s in [a,t,v,h]])
    def X(s):
        return pd.get_dummies(s[['term','n','value','weekday','month']+cols],dtype=int)
    xt=X(t)
    m=XGBClassifier(n_estimators=120,max_depth=4,learning_rate=.05,n_jobs=4,random_state=42,tree_method='hist').fit(xt,t.y)
    pred=lambda s:m.predict_proba(X(s).reindex(columns=xt.columns,fill_value=0))[:,1]
    def base(s):
        g=t.groupby('term').y.agg(['sum','size'])
        return s.term.map((g['sum']+20*t.y.mean())/(g['size']+20)).fillna(t.y.mean()).to_numpy()
    def cal(f):
        z=lambda s:np.log((f(s)+1e-6)/(1-f(s)+1e-6)).reshape(-1,1)
        l=LogisticRegression(C=1e4).fit(z(v),v.y)
        print('cal',l.intercept_,l.coef_)
        return l.predict_proba(z(h))[:,1]
    y=h.y.to_numpy()
    p,q=cal(base),cal(pred)
    weeks=((h.date-c).dt.days//7).to_numpy()
    k=weeks.max()+1
    print('weeks',k)
    rng=np.random.default_rng(42)
    W=rng.multinomial(k,np.ones(k)/k,2000)
    def boot(s):
        _,j=np.unique(s,return_inverse=True)
        mat=lambda z:np.bincount(weeks*(j.max()+1)+j,weights=z,minlength=k*(j.max()+1)).reshape(k,-1)
        pos,neg=mat(y),mat(1-y)
        def block(w):
            u,r=w@pos,w@neg
            return (u*(r.cumsum(1)-r/2)).sum(1)/(u.sum(1)*r.sum(1))
        return np.concatenate([block(w) for w in np.array_split(W,100)])
    ci=lambda z:np.quantile(z,[.025,.975])
    u,r=boot(p),boot(q)
    print('delta',auc(y,q)-auc(y,p),ci(r-u))
    from sklearn.preprocessing import StandardScaler
    scale=StandardScaler().fit(xt)
    lr=LogisticRegression(max_iter=1000).fit(scale.transform(xt),t.y)
    linear=lambda s:lr.predict_proba(scale.transform(X(s).reindex(columns=xt.columns,fill_value=0)))[:,1]
    for label,s in [('raw',pred(h)),('linear',cal(linear)),('base',p),('trees',q)]:
        print('check',label,auc(y,s),np.mean((s-y)**2))
        for a in [1,5,10,20]:
            z=s>=1/(1+a)
            loss=z*(1-y)+a*(1-z)*y
            delta=loss-np.where(a==1 and name=='DataCo',1-y,a*y)
            print('loss',a,loss.sum(),ci((W@np.bincount(weeks,weights=delta))/(W@np.bincount(weeks))))
        hits=[]
        for j in range(k):
            mask=weeks==j
            size=mask.sum()//20
            if size==0: continue
            threshold=np.sort(s[mask])[-size]
            tied=(s[mask]==threshold)
            above=(s[mask]>threshold)
            hits.append((size,y[mask][above].sum()+y[mask][tied].mean()*(size-above.sum())))
        print('weekly',np.sum(hits,axis=0))
    for a in (5,10,20):
        def loss(s):
            z=s>=1/(1+a)
            return z*(1-y)+a*(1-z)*y
        diff=loss(q)-loss(pred(h))
        print('paired',a,diff.mean(),ci((W@np.bincount(weeks,weights=diff))/(W@np.bincount(weeks))))
    def route(s):
        keys = ['term','origin','customer_state'] if name=='Olist' else ['term','region','mode']
        rates = t.groupby(keys).y.agg(['sum','size'])
        matched = rates.reindex(pd.MultiIndex.from_frame(s[keys])).fillna(0)
        return (matched['sum'].to_numpy()+20*base(s))/(matched['size'].to_numpy()+20)
    geo = cal(route)
    raw_scores = pred(h)
    print('route',name,auc(y,geo),ap(y,geo),np.mean((geo-y)**2),ci(r-boot(geo)))
    def yield_by_week(scores, pct):
        totals = []
        for j in range(k):
            z = weeks==j
            slots = int(z.sum()*pct//100)
            if slots==0:
                totals.append((0,0))
                continue
            cut = np.sort(scores[z])[-slots]
            above = z & (scores>cut)
            tie = z & (scores==cut)
            totals.append((slots,y[above].sum()+(slots-above.sum())*y[tie].mean()))
        return np.array(totals)
    diff5=yield_by_week(q,5)-yield_by_week(p,5)
    print('schedule gap',diff5[:,1].sum(),ci(W@diff5[:,1]))
    for pct in [1,2,5,10,20]:
        simple,regional,tree = [yield_by_week(s,pct) for s in (p,geo,q)]
        print('capacity',pct,tree[:,0].sum(),*[z[:,1].sum() for z in (simple,regional,tree)],
              ci(100*(W@(tree[:,1]-regional[:,1]))/(W@tree[:,0])))
    for ratio in [1,5,10,20]:
        prior = raw_scores>=1/(1+ratio)
        after = q>=1/(1+ratio)
        added = after & ~prior
        removed = prior & ~after
        print('migration',ratio,prior.sum(),prior@y,added.sum(),added@y,removed.sum(),removed@y)
    if name=='Olist':
        panel,axes=plt.subplots(2,1,figsize=(6.9,3.45),sharex=True,layout='constrained')
        x=np.arange(1,k+1)
        means=lambda s:100*np.bincount(weeks,weights=s)/np.bincount(weeks)
        for scores,label,color,marker in [(raw_scores,'Original','#15568b','o'),(q,'Recalibrated','#bb4a12','s')]:
            axes[0].plot(x,means(scores),marker+'-',label=label,color=color,ms=4)
            axes[1].plot(x,means(scores>=1/11),marker+'-',color=color,ms=4)
        axes[0].plot(x,means(y),'k^:',label='Observed',ms=4)
        axes[0].set_ylabel('Mean predicted risk /\nobserved rate (%)',fontsize=8)
        axes[0].legend(ncol=3,fontsize=8)
        axes[0].set_ylim(0,means(q).max()*1.4)
        axes[1].set(ylabel='Flagged (%)',xlabel='Seven-day block from test start',xticks=x)
        for axis in axes:
            axis.grid(alpha=.2)
        panel.savefig('workload.pdf')
        print('blocks',np.bincount(weeks),means(y),means(raw_scores>=1/11),means(q>=1/11))
    if name=='Olist':
        from monitor import monitor
        monitor(h,c,pred(h),q)
    from sensitivity import extra
    extra(name,dataset,t,v,h,c,xt,m,X,pred,base,p,q,weeks,W,ci)
    original=t,v,h,xt,y
    a_data=dataset
    for start in [.4,.5,.6,.7,.8,.9]:
        b,c,e=a_data.date.quantile([start-.3,start,min(1,start+.1)]).dt.normalize()
        t=a_data[a_data.end.lt(b)&a_data.date.lt(b)]
        v=a_data[a_data.date.ge(b)&a_data.date.lt(c)&a_data.end.lt(c)]
        h=a_data[a_data.date.ge(c)&a_data.date.lt(e+pd.Timedelta(days=int(start==.9)))]
        xt=X(t)
        m.fit(xt,t.y)
        y=h.y.to_numpy()
        a=10
        raw=pred(h)
        adj=cal(pred)
        print('rolling',start,len(h),v.y.mean(),y.mean(),auc(y,raw),auc(y,base(h)),loss(raw).sum(),loss(adj).sum())
    t,v,h,xt,y=original
    row=int(name=='DataCo')
    left,right=ax[row]
    left.plot([0,1],[0,1],':',color='gray')
    ratios=np.geomspace(.1,100,120)
    for s,label,bs in [(p,'Schedule',u),(q,'Adjusted trees',r),(raw_scores,'Raw trees',r)]:
        g=pd.DataFrame(dict(s=s,y=y)).groupby(np.minimum((10*s).astype(int),9))
        print(label,auc(y,s),ci(bs),ap(y,s),np.mean((y-s)**2),(g.mean().diff(axis=1).y.abs()*g.size()).sum()/len(y))
        print(g.mean().assign(count=g.size()))
        show=g.size()>=50
        left.plot(g.s.mean()[show],g.y.mean()[show],'o-',ms=4,label=label)
        def cost(a):
            flag=s>=1/(1+a)
            return flag.sum()-flag@y+a*((~flag)@y)
        right.plot(ratios,[cost(a)/len(y) for a in ratios],label=label)
        for a in (1,5,10,20):
            flag=s>=1/(1+a)
            print(a,flag.sum(),flag@y,cost(a))
    right.plot(ratios,np.minimum(ratios*y.mean(),1-y.mean()),'k:',label='Best constant')
    right.set(xscale='log',xlabel='Miss / false alert cost',ylabel='Loss per order')
    left.set(xlabel='Mean score',ylabel=name+' late rate',xlim=(-.03,1.03),ylim=(-.03,1.03))
    if not row: left.set(xlim=(0,.36),ylim=(0,.36))
    for z in [left,right]: z.grid(alpha=.2)
    left.legend(fontsize=7,loc='upper left')
    if not row: right.legend(fontsize=7)
study(o,'Olist',['origin','customer_state','fee','local'])
study(d,'DataCo',['region','mode'])
fig.savefig('policy.pdf')
