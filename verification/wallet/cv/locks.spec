// The protocol reads return stable values for this isolated token transition.
ghost modeledBasketStatus(uint256) returns uint8;
ghost modeledRequiredLock(uint256, address) returns uint256;

methods {
 function protocol() external returns (address) envfree;
 function basketId() external returns (uint256) envfree;
 function rewardLedger() external returns (address) envfree;
 function balanceOf(address) external returns (uint256) envfree;
 function totalSupply() external returns (uint256) envfree;
 function lockedBalanceOf(address) external returns (uint256) envfree;
 function _.basketStatus(uint256 id) external => modeledBasketStatus(id) expect uint8 ALL;
 function _.requiredCreditLock(uint256 id, address account) external => modeledRequiredLock(id, account) expect uint256 ALL;
 function _.onBalanceChange(address,address,uint256,uint256,uint256) external => NONDET;
}
rule lockOnlyMovesSpendability(env e, address w, uint256 amount) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 require e.msg.sender == protocol() && e.msg.value == 0 && w != 0;
 require l <= b && b <= s;
 require to_mathint(amount) <= b - l;
 lockCredit(e,w,amount);
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert lockedBalanceOf(w) == l + amount && balanceOf(w) == b && totalSupply() == s;
 satisfy amount > 0 && lockedBalanceOf(w) == b;
}
rule closePreservesSibling(env e, address w, uint256 locked, uint256 burned) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 require e.msg.sender == protocol() && e.msg.value == 0 && w != 0;
 require l <= b && b <= s;
 closeCredit(e,w,locked,burned);
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert burned <= locked && locked <= l && lockedBalanceOf(w) == l - locked && balanceOf(w) == b - burned && totalSupply() == s - burned;
 satisfy burned > 0 && locked < l;
}
rule debitPreservesLock(env e, address w, uint256 amount) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 require e.msg.sender == protocol() && e.msg.value == 0 && w != 0;
 require l <= b && b <= s;
 require to_mathint(amount) <= b - l;
 burn(e,w,amount);
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert lockedBalanceOf(w) == l && balanceOf(w) == b - amount && totalSupply() == s - amount;
 satisfy amount > 0 && l > 0 && balanceOf(w) == l;
}

rule staleLockRefreshesBeforeIncrease(env e, address w, uint256 amount) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 mathint r = modeledRequiredLock(basketId(),w);
 require e.msg.sender == protocol() && e.msg.value == 0 && w != 0;
 require l <= b && b <= s;
 require modeledBasketStatus(basketId()) == 2 && r < l; // ExitOnly
 require b - l < to_mathint(amount) && to_mathint(amount) <= b - r;
 lockCredit@withrevert(e,w,amount);
 assert !lastReverted;
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert lockedBalanceOf(w) == r + amount && balanceOf(w) == b && totalSupply() == s;
 satisfy amount > 0 && r < l;
}

rule staleDebitRefreshesLock(env e, address w, uint256 amount) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 mathint r = modeledRequiredLock(basketId(),w);
 require e.msg.sender == protocol() && e.msg.value == 0 && w != 0;
 require rewardLedger() == 0;
 require l <= b && b <= s;
 require modeledBasketStatus(basketId()) == 2 && r < l;
 require b - l < to_mathint(amount) && to_mathint(amount) <= b - r;
 burn@withrevert(e,w,amount);
 assert !lastReverted;
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert lockedBalanceOf(w) == r && balanceOf(w) == b - amount && totalSupply() == s - amount;
 satisfy amount > 0 && r > 0;
}

rule debitBeyondEffectiveLockReverts(env e, address w, uint256 amount) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 mathint r = modeledRequiredLock(basketId(),w);
 uint8 status = modeledBasketStatus(basketId());
 mathint effective = status == 2 && r < l ? r : l;
 require e.msg.sender == protocol() && e.msg.value == 0 && w != 0;
 require status <= 3 && l <= b && b <= s;
 require b - effective < to_mathint(amount) && amount <= b;
 burn@withrevert(e,w,amount);
 assert lastReverted;
 assert lockedBalanceOf(w) == l && balanceOf(w) == b && totalSupply() == s;
 satisfy status == 2 && r < l;
}

rule spendabilityUsesEffectiveLock(env e, address w) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint r = modeledRequiredLock(basketId(),w);
 uint8 status = modeledBasketStatus(basketId());
 mathint effective = status == 2 && r < l ? r : l;
 require e.msg.value == 0;
 require status <= 3 && l <= b;
 uint256 spendable = spendableBalanceOf@withrevert(e,w);
 assert !lastReverted;
 assert spendable == b - effective && lockedBalanceOf(w) == l;
 satisfy status == 2 && r < l;
}
