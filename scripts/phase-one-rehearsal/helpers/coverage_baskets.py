"""Read committed launch terms and exercise cancellation of a real staged basket."""

from execution_evidence import require
from phase_two_runtime import BASKET, LAUNCH, Q96, data, event_words

CANCEL = "coverage-cancel-basket-launch"
PREPARE = "prepareBasketToken(" + BASKET + "," + LAUNCH + ",uint256[],uint256,uint256)"
STAGED = "createBasketStaged(" + BASKET + "," + LAUNCH + ",uint256[],uint256,bytes32,uint256)"
CONFIG = "basketCreationConfigurationHash(" + BASKET + "," + LAUNCH + ",uint256[],uint256)(bytes32)"
TOKEN_ID = "basketIdOf(address)(uint256,bool)"
STATUS = "basketStatus(uint256)(uint8)"
PROGRESS = "basketLaunchProgress(uint256)(uint256,uint256,uint256[])"
HOLDER_SHARE = "basketMintRedemptionStakerShareBps(uint256)(uint16)"
ACCRUAL = "canAccrueBasketRewards(bytes32)(bool)"
UNWOUND = "basketLiquidityUnwound(uint256,address)(bool)"


def cancel_staged_launch(run):
    diamond, safe = run.diamond, run.owner
    assets = [run.weth, run.statics]
    params = ("Rehearsal Cancelled Basket", "rCANCEL", assets, [10**12, 10**12],
              [(10, 1), (100, 2)], [(10, 3), (100, 4)], 5, 100, 25, 9500, 500, 2592000)
    pools = [(3000, 60, Q96, 0, False)] * 2
    caps, nonce, deadline = [0, 0], 72001, run.deadline()
    terms = run.scalar(diamond, CONFIG, params, pools, caps, deadline)
    amended = run.scalar(diamond, CONFIG, params, pools, caps, deadline + 1)
    require(int(terms, 16) != 0 and terms != amended, "configuration hash does not commit the deadline")
    prepared = run.scalar(run.candidate["basketTokenFactory"], "preparedSaltFor(address,bytes32,uint256)(bytes32)",
                          safe, terms, nonce)
    expected_basket = int(run.scalar(diamond, "basketCount()(uint256)"))
    run.govern(None, PREPARE, params, pools, caps, deadline, nonce)
    basket_id, token, finalized = run.call(diamond, "preparedBasketContracts(bytes32)(uint256,address,bool)", prepared)
    basket_id = int(basket_id)
    require(basket_id == expected_basket and not finalized and run.code(token) != "0x",
            "launch configuration did not derive the actual preparation and token")
    mapped_id, exists = run.call(diamond, TOKEN_ID, token)
    other_id, other_exists = run.call(diamond, TOKEN_ID, run.statics)
    require((int(mapped_id), exists, int(other_id), other_exists) == (basket_id, True, 0, False),
            "reverse basket lookup did not distinguish the prepared token from its constituent")

    stage = data(STAGED, params, pools, caps, deadline, prepared, 1)
    fee = int(run.scalar(diamond, "creationFee()(uint256)"))
    run.safe(None, [diamond], [stage], values=[fee])
    require(int(run.scalar(diamond, STATUS, basket_id)) == 3
            and int(run.call(diamond, PROGRESS, basket_id)[0]) == 1, "rehearsal basket did not enter partial launch")
    fees = "feeSharesFor(uint256,bool,uint256)(uint256)"
    for mint, at_lowest, at_highest in ((True, 1, 2), (False, 3, 4)):
        require([int(run.scalar(diamond, fees, basket_id, mint, shares)) for shares in (9, 10, 99, 100)]
                == [0, at_lowest, at_lowest, at_highest], "basket fee tiers did not change at configured thresholds")

    require(int(run.scalar(diamond, HOLDER_SHARE, basket_id)) == 10000, "fresh basket default staker fee share drift")
    run.govern(None, "setBasketMintRedemptionStakerShareBps(uint256,uint16)", basket_id, 4300)
    require(int(run.scalar(diamond, HOLDER_SHARE, basket_id)) == 4300, "basket staker fee share update missing")

    def balances():
        return (int(run.scalar(token, "totalSupply()(uint256)")),
                [int(run.scalar(diamond, "vaultBalance(uint256,address)(uint256)", basket_id, asset)) for asset in assets],
                run.call(diamond, PROGRESS, basket_id))

    before = balances()
    receipt = run.govern(CANCEL, "cancelBasketLaunch(uint256)", basket_id)
    require(int(run.scalar(diamond, STATUS, basket_id)) == 2 and balances() == before
            and list(event_words(receipt, diamond, "BasketLaunchCancelled(uint256)", [hex(basket_id)], 0)) == [[]],
            "partial basket cancellation must transition to ExitOnly and preserve its launch balances")
