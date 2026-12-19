rule fractionPreserved(env e,uint256 weight,uint256 rayDelta,uint96 prior) {
 require e.msg.value==0;
 require prior < 1000000000000000000000000000;
 uint256 payment;uint256 next;
 payment,next=settle(e,weight,rayDelta,prior);
 assert next < 1000000000000000000000000000;
 assert weight==0 => (payment==0 && next==prior);
 satisfy payment>0 && prior>0 && next>0 && next<prior;
}
