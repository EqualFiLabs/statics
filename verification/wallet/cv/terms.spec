rule allocation(env e,uint128 gross,uint16 bps) {
 require e.msg.value == 0;
 require bps <= 10000;
 mathint part = fee@withrevert(e,gross,bps);
 assert !lastReverted;
 assert part <= gross;
 mathint scaled = to_mathint(gross)*bps;
 assert part*10000 <= scaled && (part+1)*10000 > scaled;
 mathint remainder = to_mathint(gross)-part;
 mathint scaledTreasury = to_mathint(gross)*10000-scaled;
 assert (remainder-1)*10000 < scaledTreasury && remainder*10000 >= scaledTreasury;
 satisfy part > 0 && part < gross && part*10000 < scaled;
}
rule alignedMaturity(env e,uint32 t) {
 require e.msg.value == 0;
 mathint due = mature@withrevert(e,t);
 assert !lastReverted;
 assert due >= to_mathint(t)+86400 && due < to_mathint(t)+90000 && due%3600 == 0;
 satisfy due == to_mathint(t) + 86400;
}
rule topUpAge(env e,uint32 t,uint32 s,uint64 p,uint64 a) {
 require e.msg.value == 0;
 require s<=t && p>0 && a>0;
 mathint start = age@withrevert(e,t,p,s,a);
 assert !lastReverted;
 assert start>=s && start<=t && to_mathint(t)-start<=86400;
 satisfy start>s && start<t;
}
rule backingInverse(env e,uint96 b,uint96 s,uint96 n) {
 require e.msg.value == 0;
 uint256 added; uint256 removed;
 added,removed=roundtrip@withrevert(e,b,s,n);
 assert !lastReverted;
 assert added == removed;
 assert to_mathint(added)*1000000000000000000 < to_mathint(n)*b + 1000000000000000000;
 assert (to_mathint(added)+1)*1000000000000000000 > to_mathint(n)*b;
 satisfy added > 0 && s > 0;
}
rule euclideanCarry(env e,uint128 v,uint64 d,uint64 r) {
 require e.msg.value == 0;
 require d>0 && r<d;
 uint256 q; uint256 rem;
 q,rem=delta@withrevert(e,v,d,r);
 assert !lastReverted;
 assert rem < d;
 assert to_mathint(q)*d + rem == to_mathint(v)*1000000000000000000000000000 + r;
 satisfy v>0 && rem>0 && rem<r;
}
rule twoDeposits(env e,uint96 a,uint96 b,uint64 d,uint64 r) {
 require e.msg.value == 0;
 require d>0 && r<d;
 uint256 q; uint256 rem; uint256 q2; uint256 rem2; uint256 total; uint256 finalRem;
 q,rem=delta(e,a,d,r);
 q2,rem2=delta(e,b,d,rem);
 total,finalRem=delta(e,require_uint256(to_mathint(a)+b),d,r);
 assert to_mathint(q)+q2==total && rem2==finalRem;
 satisfy a>0 && b>0 && rem>0 && rem2<rem;
}
