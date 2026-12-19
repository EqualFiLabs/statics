methods {
 function balanceOf(address) external returns (uint256) envfree;
 function totalSupply() external returns (uint256) envfree;
 function lockedBalanceOf(address) external returns (uint256) envfree;
 function _.onBalanceChange(address,address,uint256,uint256,uint256) external => NONDET;
}
rule lockOnlyMovesSpendability(env e, address w, uint256 amount) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
 require l <= b && b <= s;
 lockCredit(e,w,amount);
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert lockedBalanceOf(w) == l + amount && balanceOf(w) == b && totalSupply() == s;
 satisfy amount > 0 && lockedBalanceOf(w) == b;
}
rule closePreservesSibling(env e, address w, uint256 locked, uint256 burned) {
 mathint b = balanceOf(w);
 mathint l = lockedBalanceOf(w);
 mathint s = totalSupply();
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
 require l <= b && b <= s;
 burn(e,w,amount);
 assert lockedBalanceOf(w) <= balanceOf(w);
 assert lockedBalanceOf(w) == l && balanceOf(w) == b - amount && totalSupply() == s - amount;
 satisfy amount > 0 && l > 0 && balanceOf(w) == l;
}
