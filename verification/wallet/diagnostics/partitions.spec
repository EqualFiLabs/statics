rule claimZero(env e,address w,address a,address other,address y) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch == e.block.timestamp / 3600;
 require currentContract.wallets[w].pending==0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 require currentContract.wallets[w].mature==0;
 require w!=other && a!=y;
 mathint before = earned(e,w,a);
 mathint elsewhere = earned(e,other,a);
 mathint neighbor = earned(e,w,y);
 mathint dust = treasuryDust(e,a);
 mathint amount = takeReward(e,w,a);
 assert amount == before;
 assert currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 assert earned(e,w,a)==0;
 assert earned(e,other,a)==elsewhere && earned(e,w,y)==neighbor;
 assert treasuryDust(e,a)==dust;
 uint256 again = takeReward@withrevert(e,w,a);
 assert !lastReverted && again==0;
 satisfy amount>0 && elsewhere>0 && neighbor>0 && dust>0;
}
rule claimCurrent(env e,address w,address a,address other,address y) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch == e.block.timestamp / 3600;
 require currentContract.wallets[w].pending==0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 require currentContract.wallets[w].mature>0 && currentContract.wallets[w].rewards[a].checkpoint==currentContract.books[a].indexRay;
 require w!=other && a!=y;
 mathint before = earned(e,w,a);
 mathint elsewhere = earned(e,other,a);
 mathint neighbor = earned(e,w,y);
 mathint dust = treasuryDust(e,a);
 mathint amount = takeReward(e,w,a);
 assert amount == before;
 assert currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 assert earned(e,w,a)==0;
 assert earned(e,other,a)==elsewhere && earned(e,w,y)==neighbor;
 assert treasuryDust(e,a)==dust;
 uint256 again = takeReward@withrevert(e,w,a);
 assert !lastReverted && again==0;
 satisfy amount>0 && elsewhere>0 && neighbor>0 && dust>0;
}
rule claimAccrual(env e,address w,address a,address other,address y) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch == e.block.timestamp / 3600;
 require currentContract.wallets[w].pending==0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 require currentContract.wallets[w].mature>0 && currentContract.wallets[w].rewards[a].checkpoint!=currentContract.books[a].indexRay;
 require w!=other && a!=y;
 mathint before = earned(e,w,a);
 mathint elsewhere = earned(e,other,a);
 mathint neighbor = earned(e,w,y);
 mathint dust = treasuryDust(e,a);
 mathint amount = takeReward(e,w,a);
 assert amount == before;
 assert currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 assert earned(e,w,a)==0;
 assert earned(e,other,a)==elsewhere && earned(e,w,y)==neighbor;
 assert treasuryDust(e,a)==dust;
 uint256 again = takeReward@withrevert(e,w,a);
 assert !lastReverted && again==0;
 satisfy amount>0 && elsewhere>0 && neighbor>0 && dust>0;
}
