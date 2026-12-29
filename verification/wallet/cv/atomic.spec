rule exactSingle(env e,address w,address a) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch==e.block.timestamp/3600;
 require currentContract.wallets[w].pending==0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 uint256 before=earned(e,w,a);
 uint256 amount=takeReward(e,w,a);
 assert amount==before;
 satisfy amount>0;
}
rule afterClaim(env e,address w,address a){
 require e.msg.value==0;
 require currentContract.lastRolledEpoch==e.block.timestamp/3600;
 require currentContract.wallets[w].pending==0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 uint256 amount=takeReward(e,w,a);
 assert currentContract.wallets[w].pending==0;
 assert currentContract.wallets[w].rewards[a].unpaid==0;
 assert currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 assert currentContract.wallets[w].mature==0 || currentContract.wallets[w].rewards[a].checkpoint==currentContract.books[a].indexRay;
 uint256 second=takeReward@withrevert(e,w,a);
 assert !lastReverted && second==0;
 satisfy amount>0;
}
rule nonInterference(env e,address w,address a,address other,address b){
 require e.msg.value==0;
 require currentContract.lastRolledEpoch==e.block.timestamp/3600;
 require currentContract.wallets[w].pending==0;
 require w!=other && a!=b;
 mathint x=earned(e,other,a);
 mathint y=earned(e,w,b);
 mathint d=treasuryDust(e,a);
 uint256 paid=takeReward(e,w,a);
 assert earned(e,other,a)==x && earned(e,w,b)==y;
 assert treasuryDust(e,a)==d;
 satisfy paid>0 && x>0 && y>0;
}
