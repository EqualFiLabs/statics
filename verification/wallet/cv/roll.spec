rule rollOnClaim(env e,address w,address a,address b){
 require e.msg.value==0;
 require e.block.timestamp==90000;
 require currentContract.lastRolledEpoch==24;
 require currentContract.rewardAssets.length==2;
 require currentContract.rewardAssets[0]==a && currentContract.rewardAssets[1]==b && a!=b;
 require currentContract.wallets[w].pending>0;
 require currentContract.wallets[w].eligibleAt==90000;
 require currentContract.activationCheckpoints[0]==0;
 require currentContract.activationCheckpoints[25]==0;
 require currentContract.books[a].activationIndex[25]==0;
 require currentContract.occupiedBuckets==1;
 require currentContract.pendingBuckets[0]>=currentContract.wallets[w].pending;
 require currentContract.wallets[w].rewards[a].fraction<1000000000000000000000000000;
 mathint effective=effectiveEligibleShares(e);
 mathint index=currentContract.books[a].indexRay;
 mathint m=currentContract.wallets[w].mature;
 mathint p=currentContract.wallets[w].pending;
 mathint expected=earned(e,w,a);
 mathint paid=takeReward(e,w,a);
 assert paid==expected;
 assert currentContract.activationCheckpoints[25]==25 && currentContract.books[a].activationIndex[25]==index;
 assert currentContract.eligibleSupply==effective && currentContract.occupiedBuckets==0;
 assert currentContract.wallets[w].mature==m+p && currentContract.wallets[w].pending==0;
 assert currentContract.wallets[w].eligibleAt==0 && earned(e,w,a)==0;
 satisfy m>0 && p>0 && index>0 && paid>0;
}
