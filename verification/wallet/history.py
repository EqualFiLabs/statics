"""Induction over the reward-accounting transition system. Run on the verification machine."""
import z3 as z, json, os
from pathlib import Path
from collections import namedtuple
out=Path(os.environ["RESULT_DIR"])
out.mkdir(mode=0o700, parents=True, exist_ok=False)
R=10**27
print('Z3',z.get_version_string(),flush=True)
results=[]
def obligation(name, guard, post, witness=True):
    s=z.Solver();s.set(timeout=15000)
    s.add(guard)
    s.push();s.add(witness)
    reach=s.check()
    if reach==z.sat:(out/(name+'.witness')).write_text(str(s.model()))
    s.pop();s.add(z.Not(post))
    (out/(name+'.smt2')).write_text("(set-logic ALL)\n" + s.to_smt2())
    result=s.check()
    if result==z.sat:(out/(name+'.failure')).write_text(str(s.model()))
    results.append(dict(rule=name,reach=str(reach),negated=str(result)))
    print(name,reach,result,flush=True)
    (out/'rules.json').write_text(json.dumps(results,indent=2))

# A basket/asset projection, with all quantities nonnegative.
# F is the total physically allocated. P and T are already paid to holders and treasury.
# I,A are the current period's indexed and assigned amounts, U all unpaid credit across periods.
# L sums unassigned scaled rewards (latent weight x index increments and current-period fractions).
# G accumulates discarded sub-unit carry on denominator changes. D is assigned, unwithdrawn dust.
# B and C describe the vault and its separate collateral reservation. V is the reward reservation.
State=namedtuple('State','F P T V U D I A L r G B C S')
def inv(v):
    return z.And(*(x>=0 for x in v),v.I>=v.A,v.F==v.P+v.T+v.V,
        v.V==v.U+v.D+v.I-v.A,(v.I-v.A)*R==v.L+v.r+v.G,
        v.B==v.C,z.If(v.S==0,z.And(v.I==0,v.A==0,v.r==0),v.r<v.S))
v=State(*z.Ints(' '.join(State._fields)))
F,P,T,V,U,D,I,A,L,r,G,B,C,S=v
x,k,r2,Q,delta,bb,ss=z.Ints('x k r2 Q delta bb ss')
zero=State(*([0]*len(v)))
obligation('empty',True,inv(zero))
obligation('claimsCovered',inv(v),z.And(V>=U+D+L/R,V+P+T==F),z.And(L>0,U>0,D>0,G>0))
def step(name,guard,updates,wit=True):
    w=v._replace(**updates)
    obligation(name,z.And(inv(v),guard),z.And(inv(w),w.B==B,w.C==C),wit)
# Total new entitlement across all eligible wallets is Q*S.
# Use a linear variable for this product in the preservation step.
obligation('indexToAggregate',z.And(S>0,x>0,r>=0,r<S,r2>=0,r2<S,Q>=0,
    x*R+r==Q*S+r2),z.And(Q*S==x*R+r-r2,Q*S>=0),z.And(r2>0,Q>0))
step('fund',z.And(S>0,x>0,r2>=0,r2<S,delta==x*R+r-r2,delta>=0),
    dict(F=F+x,V=V+x,I=I+x,L=L+delta,r=r2),z.And(r>0,r2>0,delta>0))
step('checkpoint',z.And(k>=0,k*R<=L,S>0),dict(A=A+k,U=U+k,L=L-k*R),k>0)
step('claim',z.And(x>0,x<=U),dict(U=U-x,V=V-x,P=P+x),z.And(x==U,S==0))
step('takeDust',D>0,dict(T=T+D,V=V-D,D=0),U>0)
step('flushCarry',True,dict(r=0,I=I-r/R,D=D+r/R,G=G+r%R),z.And(r>R,r%R>0))
step('changeWeightAfterFlush',z.And(r==0,ss>0),dict(S=ss),z.And(S>0,S!=ss,U>0))
step('firstActivation',z.And(S==0,ss>0),dict(S=ss),U>0)
step('lastExit',z.And(r==0,S>0),dict(S=0,I=0,A=0,G=0,L=0,D=D+I-A),z.And(U>0,L>0,G>0))
step('noRewardMovement',True,{},S>0)
# Principal changes are independent of the reward transition. Backing debits are exact and matched.
obligation('collateralIsolation',z.And(inv(v),B+bb>=0),inv(v._replace(B=B+bb,C=C+bb)),bb<0)
# One wallet's scaled entitlement. Independent induction on the holder list supplies sum(weight*dI).
m,p,j,h,i,f,owed,w,s,wdelta,added,skipped=z.Ints('m p j h i f owed w s wdelta added skipped')
g=z.And(m>=0,p>=0,i>=j,j>=0,i>=h,h>=0,f>=0,f<R,owed>=0)
obligation('walletSumBase',i>=0,0*i==0)
obligation('walletSumStep',z.And(s>=0,w>=0,i>=0,wdelta==s*i),wdelta+w*i==(s+w)*i,z.And(w>0,i>0,s>0))
obligation('activationSnapshot',g,m*(i-j)+f==m*(i-j)+f+p*(i-i),z.And(p>0,i>0))
obligation('fundingGrowth',z.And(g,delta>0),m*(i+delta-j)+p*(i+delta-h)+f==m*(i-j)+p*(i-h)+f+(m+p)*delta,z.And(m>0,p>0))
raw=m*(i-j)+f
later=p*(i-h)+raw%R
credit=raw/R+later/R
fraction=later%R
obligation('settlementRefinesCheckpoint',g,z.And(credit>=0,fraction>=0,fraction<R,
    R*credit+fraction==raw+p*(i-h),credit*R<=raw+p*(i-h)),z.And(m>0,p>0,f>0,i>j,i>h))
obligation('claimNoNewIndex',g,z.And((owed+credit)*R+fraction==owed*R+raw+p*(i-h),
    ((m+p)*(i-i)+fraction)/R==0),z.And(owed>0,m>0,p>0))
obligation('pendingZeroNeutral',g,z.And((raw%R)/R==0,(raw%R)%R==raw%R),z.And(m>0,i>j))
obligation('pendingFirst',z.And(m>=0,p>=0,x>=0,x<=m+p),z.And(
    m-(x-z.If(p<x,p,x))>=0,p-z.If(p<x,p,x)>=0,
    m-(x-z.If(p<x,p,x))+p-z.If(p<x,p,x)==m+p-x),z.And(p>0,x>p))
t,epoch,epoch2,now,age=z.Ints('t epoch epoch2 now age')
obligation('liveRingSlotsDistinct',z.And(t>=0,epoch>t,epoch<=t+25,epoch2>t,epoch2<=t+25,epoch!=epoch2),
    epoch%25!=epoch2%25,z.And(epoch%25==0,epoch2%25==24))
obligation('hourWindow',z.And(now>=0,age>=0,age<86400),z.And((now-age+86400+3599)/3600>now/3600,
    (now-age+86400+3599)/3600<=now/3600+25),z.And(age>0,now%3600>0))
obligation('weightedTopupBelowDelay',z.And(m>0,p>0,age>=0,age<=86400),
    z.And(m*age>=0,m*age<(m+p)*86400),age==86400)
# History of the fee path, separating POL/global balances and already-designated holder fallback.
pol,globalShare,creator,holder,treasury,fee,tip,prior=z.Ints('pol globalShare creator holder treasury fee tip prior')
ok1,ok2,ok3=z.Bools('ok1 ok2 ok3')
live=z.If(z.And(ok1,ok2,ok3),holder,0)
after=treasury+holder-live-tip
obligation('feeConservation',z.And(pol>=0,globalShare>=0,creator>=0,holder>=0,treasury>=0,
    fee==pol+globalShare+creator+holder+treasury,tip>=0,tip<=treasury),
    z.And(live+after+tip+creator+pol+globalShare==fee,after>=holder-live,live>=0),
    z.And(holder>0,tip>0,ok1,ok2,z.Not(ok3)))
obligation('fallbackOutsideTip',z.And(treasury>=0,holder>=0,k>=0,k<=10000),
    z.And(((treasury+holder)-holder)*k/10000<=treasury,
          treasury+holder-((treasury+holder)-holder)*k/10000>=holder),z.And(holder>0,k>0,treasury>0))
# Derive the synchronized-state premise and compare the two zero-pending code paths.
# time is monotonic, dates representable as uint40, hourly epochs never wrap.
valid=lambda n,at:z.And(n>=0,at>=0,(n==0)==(at==0))
obligation('pendingInitialization',True,valid(0,0))
obligation('pendingCredit',z.And(valid(p,h),x>0,t>0,t<2**40),valid(p+x,t),p>0)
left=z.If(p>x,p-x,0)
obligation('pendingDebit',z.And(valid(p,h),x>=0),valid(left,z.If(left==0,0,h)),z.And(p>0,x>=p))
obligation('synchronizeOrWait',z.And(valid(p,h),now>=0),valid(z.If(h<=now,0,p),z.If(h<=now,0,h)),z.And(p>0,h<=now))
# Individual activated epochs are lastRolled+1 through lastRolled+25. No write to epoch zero.
cache=z.Array('cache',z.IntSort(),z.IntSort())
obligation('sentinel',z.And(t>=0,epoch>t,epoch<=t+25,epoch<2**40,cache[0]==0,k>0),z.Store(cache,epoch,k)[0]==0)
obligation('zeroPendingHasNoActivation',z.And(valid(p,h),p==0,cache[0]==0),cache[h/3600]==0)
# The view may see an extra activation lookup in an unconstrained state. Even there the
# successful zero-pending addition has quotient zero, including a nonzero prior fraction.
same,active=z.Bools('same active')
pre=z.And(m>=0,j>=0,i>=0,f>=0,f<R,owed>=0,h>=0,z.Or(m==0,i>=j),z.Implies(active,i>=h))
a0=z.If(same,f,0)
earn0=z.If(z.And(m>0,i!=j),m*(i-j)+a0,a0)
extra=z.If(z.And(active,i!=h),0*(i-h)+earn0%R,0)
view=owed+earn0/R+extra/R
debit=owed+z.If(m==0,0,earn0/R)
obligation('arbitraryActivationExactDebit',pre,z.And(view==debit,extra/R==0,earn0%R<R),z.And(active,i>h,m>0,f>0,same,owed>0))
afterFraction=z.If(m==0,a0,earn0%R)
obligation('arbitraryActivationNoReplay',pre,z.And(afterFraction>=0,afterFraction<R,afterFraction/R==0),z.And(active,same,f>0))
# Balance-sheet invariant for accumulated claim tokens in one currency over all pools.
# B denotes the measured pool-manager claim balance here. extra represents other pools.
bal,liab,extraPools,designated,bookT,grossMint,tipBps=z.Ints('bal liab extraPools designated bookT grossMint tipBps')
def escrow(balance,liability,st,po,cr,ho,tr,tag):
    return z.And(balance>=liability,liability==extraPools+st+po+cr+ho+tr,extraPools>=0,
        st>=0,po>=0,cr>=0,ho>=0,tr>=tag,tag>=0)
esc=escrow(bal,liab,globalShare,pol,creator,holder,bookT,designated)
obligation('claimInventoryStart',extraPools==0,escrow(0,0,0,0,0,0,0,0))
dh,ds,dp,dc,dt,df=z.Ints('dh ds dp dc dt df')
obligation('claimInventoryAccrual',z.And(esc,dh>=0,ds>=0,dp>=0,dc>=0,dt>=df,df>=0,grossMint==dh+ds+dp+dc+dt),
    escrow(bal+grossMint,liab+grossMint,globalShare+ds,pol+dp,creator+dc,holder+dh,bookT+dt,designated+df),
    z.And(dh>0,dp>0,ds>0,holder>0))
obligation('claimInventoryReassign',esc,escrow(bal,liab,globalShare,pol,creator,0,bookT+holder,designated+holder),holder>0)
draw=creator+holder+bookT
obligation('claimInventoryCollect',esc,escrow(bal-draw,liab-draw,globalShare,pol,0,0,0,0),
   z.And(creator>0,holder>0,bookT>0,globalShare>0,pol>0,extraPools>0))
obligation('claimInventoryStaker',z.And(esc,k>0,k<=globalShare),escrow(bal-k,liab-k,globalShare-k,pol,creator,holder,bookT,designated))
obligation('claimInventoryPOL',z.And(esc,k>0,k<=pol),escrow(bal-k,liab-k,globalShare,pol-k,creator,holder,bookT,designated))
bounty=(bookT-designated)*tipBps/10000
credited=z.If(ok3,holder,0)
netTreasury=bookT-bounty+holder-credited
obligation('receiptAfterRecheck',z.And(esc,tipBps>=0,tipBps<=10000),
   z.And(netTreasury>=designated+holder-credited,bounty>=0,credited+netTreasury+creator+bounty==draw),
   z.And(z.Not(ok3),designated>0,bounty>0,holder>0))


assert all(r['reach']=='sat' and r['negated']=='unsat' for r in results)
print(len(results),'nonvacuous obligations proved')
