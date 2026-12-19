rule clearedView(env e,address w,address a) {
 require e.msg.value==0;
 require currentContract.wallets[w].pending==0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 require currentContract.wallets[w].rewards[a].unpaid==0;
 require currentContract.wallets[w].mature==0 || currentContract.wallets[w].rewards[a].checkpoint==currentContract.books[a].indexRay;
 uint256 result=earned(e,w,a);
 assert result==0;
 satisfy currentContract.wallets[w].mature>0 && currentContract.wallets[w].rewards[a].fraction>0 && currentContract.activationCheckpoints[require_uint40(currentContract.wallets[w].eligibleAt/3600)]>0;
}
