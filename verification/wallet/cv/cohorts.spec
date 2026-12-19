rule pendingClaim(env e,address w,address a){
 require e.msg.value==0;
 require currentContract.lastRolledEpoch==e.block.timestamp/3600;
 require currentContract.wallets[w].pending>0;
 require currentContract.wallets[w].eligibleAt>e.block.timestamp;
 require currentContract.activationCheckpoints[require_uint40(currentContract.wallets[w].eligibleAt/3600)]==0;
 require currentContract.wallets[w].rewards[a].fraction<1000000000000000000000000000;
 mathint p=currentContract.wallets[w].pending;
 mathint t=currentContract.wallets[w].eligibleAt;
 mathint expected=earned(e,w,a);
 mathint paid=takeReward(e,w,a);
 assert paid==expected;
 assert currentContract.wallets[w].pending==p && currentContract.wallets[w].eligibleAt==t;
 assert earned(e,w,a)==0;
 uint256 again=takeReward@withrevert(e,w,a);
 assert !lastReverted && again==0;
 satisfy paid>0 && currentContract.wallets[w].mature>0;
}

rule activatedClaim(env e,address w,address a,address b){
 require e.msg.value==0;
 require currentContract.lastRolledEpoch==e.block.timestamp/3600;
 require currentContract.rewardAssets.length==2;
 require currentContract.rewardAssets[0]==a && currentContract.rewardAssets[1]==b && a!=b;
 require currentContract.wallets[w].pending>0;
 require currentContract.wallets[w].eligibleAt>0 && currentContract.wallets[w].eligibleAt<=e.block.timestamp;
 require currentContract.activationCheckpoints[0]==0;
 require currentContract.activationCheckpoints[require_uint40(currentContract.wallets[w].eligibleAt/3600)]!=0;
 require currentContract.wallets[w].rewards[a].fraction<1000000000000000000000000000;
 mathint p=currentContract.wallets[w].pending;
 mathint m=currentContract.wallets[w].mature;
 mathint expected=earned(e,w,a);
 mathint paid=takeReward(e,w,a);
 assert paid==expected;
 assert currentContract.wallets[w].pending==0 && currentContract.wallets[w].eligibleAt==0 && currentContract.wallets[w].mature==p+m;
 assert earned(e,w,a)==0;
 uint256 again=takeReward@withrevert(e,w,a);
 assert !lastReverted && again==0;
 satisfy paid>0 && m>0 && p>0;
}
