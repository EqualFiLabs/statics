rule claimOnce(env e,address w,address a,address other,address y) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch == e.block.timestamp / 3600;
 require currentContract.wallets[w].eligibleAt == 0 && currentContract.wallets[w].pending == 0;
 require currentContract.activationCheckpoints[0] == 0;
 require currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 require w!=other && a!=y;
 require currentContract.wallets[w].mature < 79228162514264337593543950336;
 require currentContract.books[a].indexRay < 22300745198530623141535718272648361505980416;
 require currentContract.wallets[w].rewards[a].checkpoint <= currentContract.books[a].indexRay;
 mathint before = earned(e,w,a);
 mathint elsewhere = currentContract.wallets[other].rewards[a].unpaid;
 mathint neighbor = currentContract.wallets[w].rewards[y].unpaid;
 mathint dust = treasuryDust(e,a);
 mathint amount = takeReward(e,w,a);
 assert amount == before;
 assert currentContract.wallets[w].rewards[a].fraction < 1000000000000000000000000000;
 assert earned(e,w,a)==0;
 assert currentContract.wallets[other].rewards[a].unpaid==elsewhere && currentContract.wallets[w].rewards[y].unpaid==neighbor;
 assert treasuryDust(e,a)==dust;
 uint256 again = takeReward@withrevert(e,w,a);
 assert !lastReverted && again==0;
 satisfy amount>0 && elsewhere>0 && neighbor>0 && dust>0;
}
rule dustSeparate(env e,address w,address a) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch == e.block.timestamp / 3600;
 mathint credit=earned(e,w,a);
 mathint d=treasuryDust(e,a);
 uint256 taken=takeTreasuryDust(e,a);
 assert taken==d && treasuryDust(e,a)==0 && earned(e,w,a)==credit;
 satisfy credit>0 && taken>0;
}
rule fundingBook(env e,address a,address y,uint128 v) {
 require e.msg.value==0;
 require currentContract.lastRolledEpoch == e.block.timestamp / 3600;
 require a!=y && v>0;
 mathint s=currentContract.eligibleSupply;
 require s>0 && s<18446744073709551616;
 mathint i=currentContract.books[a].indexRay;
 mathint r=currentContract.books[a].indexRemainder;
 mathint f=currentContract.books[a].indexedAmount;
 mathint owed=currentContract.books[a].assignedAmount;
 mathint second=currentContract.books[y].indexedAmount;
 require r<s && owed<=f;
 accrueReserved(e,a,v);
 assert currentContract.books[a].indexedAmount == f + v;
 assert currentContract.books[a].assignedAmount == owed;
 assert currentContract.books[y].indexedAmount == second;
 assert currentContract.books[a].indexRemainder < s;
 assert (to_mathint(currentContract.books[a].indexRay)-i)*s + currentContract.books[a].indexRemainder == to_mathint(v)*1000000000000000000000000000+r;
 satisfy r>0 && f>0 && owed>0 && currentContract.books[a].indexRemainder < r;
}
