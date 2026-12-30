"""Cast ABI operations and recorded transactions on a pinned disposable Anvil."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from chain_gas_policy import transaction_limit, validate as validate_gas_policy
from execution_evidence import at_path, view_block, append, calls, capture, local_rpc, require, save, validate_cases
from phase_two_pin import CANDIDATE_ROLES, FACET_COUNT, SELECTOR_COUNT, fork_pin

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from packed_amounts import pack_amounts_hex

ZERO = "0x" + "00" * 20
MAX = 2**256 - 1
Q96 = 2**96
KEY = "(address,address,uint24,int24,address)"
GENERAL = "(address,address,uint24,int24,uint160,(uint16,uint16),address,bool,uint256,uint256)"
BASKET = "(string,string,address[],uint256[],(uint256,uint256)[],(uint256,uint256)[],uint16,uint16,uint16,uint16,uint16,uint40)"
LAUNCH = "(uint24,int24,uint160,uint256,bool)[]"
POOL = "protocolPool(bytes32)((bytes32," + KEY + ",uint8,bool,uint256,address,address,bool,bool,uint16,uint256))"
ALLOCATIONS = "gaugePositionAllocations(uint256)(uint40,uint256,(bytes32,uint256,bytes32)[],uint256)"
GAUGE_RESERVE = (
    "gaugeReserve()((bool,uint16,uint16,uint40,uint40,uint40,uint40,uint40,uint40,uint64,"
    "uint40,uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256))"
)
LP_LEG = "lpLeg(uint256,bytes32)((address,uint256,int24,int24,uint128,uint256[5],uint256[5],uint256[5]))"
LP_REWARDS = "previewLpRewards(uint256,bytes32)((uint8,address[5],uint256[5]))"
ALLOCATOR_REWARDS = "previewGaugeAllocatorRewards(uint256,bytes32,uint8[])((uint8,address,uint256,uint256)[])"
POSITION_STATE = "positionState(uint256)((bool,uint256,uint256,uint256))"
OWNER = "ownerOf(uint256)(address)"
STAKE_POSITION = "stakePosition(uint256)((uint256,uint16,uint256,uint256))"
UNIT = 10**18
DAY = 86400
POL_POSITION = "protocolPolPosition(uint256)((uint256,bytes32,address,uint256,int24,int24,uint128,bool))"
REVENUE = "pendingFeeDistribution(bytes32,address)((uint256,uint256,uint256,uint256))"
RESERVED = "reservedByAccount(bytes32,address)(uint256)"
UNFUNDED = "unfundedSwapRewards(address)(uint256)"
FEE_ACCOUNT = "feeCustodyAccount()(bytes32)"
FEES_COLLECTED = "ManagedLiquidityFeesCollected(uint256,bytes32,uint256,address,uint256,uint256)"
LP_CHANGED = (
    "ManagedLiquidityChanged(uint256,bytes32,uint256,(uint128,uint128,address,address,uint256,uint256,uint256,uint256))"
)
FIELDS = ["topology", "custody", "tokens", "pools", "identities", "positions"]


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.PIPE).strip()


def abi(value):
    if isinstance(value, (tuple, list)):
        left, right = ("(", ")") if isinstance(value, tuple) else ("[", "]")
        return left + ",".join(map(abi, value)) + right
    if isinstance(value, bool):
        return str(value).lower()
    return str(value)


def decoded(output):
    value = json.loads(output)
    if isinstance(value, dict):
        require(value.get("success") is True and not value.get("errors"), "Cast decoding failed")
        value = value["data"]
    require(isinstance(value, list), "Cast output is not decoded data")
    return value


def data(signature, *args):
    return command("cast", "calldata", signature, *map(abi, args))


def selector(signature):
    return command("cast", "sig", signature)


def keccak(value):
    from Crypto.Hash import keccak as ethereum_keccak
    return ethereum_keccak.new(digest_bits=256, data=value).digest()


REWARD_SWAPS = {
    "generalFirst": ("general-swap-in", "general-swap-out"),
    "generalSecond": ("general-second-swap",),
    "basket": ("basket-swap-in", "basket-swap-out", "basket-exact-output"),
}


def event_words(receipt, emitter, signature, indexed, count):
    topic = "0x" + keccak(signature.encode()).hex()
    topics = ["0x" + value.removeprefix("0x").lower().zfill(64) for value in indexed]
    for log in receipt["logs"]:
        if (log["address"].lower() == emitter.lower()
                and [value.lower() for value in log["topics"]] == [topic, *topics]):
            raw = log["data"].removeprefix("0x")
            require(len(raw) == 64 * count, "unexpected event data length: " + signature)
            yield [int(raw[start:start + 64], 16) for start in range(0, len(raw), 64)]


SWAP_LEG = "SwapLegFeeAccrued(bytes32,address,bool,uint256,uint256,uint256,uint256,uint256,uint256,uint256)"


def swap_leg_fees(receipts, hook, pool, currency):
    for receipt in receipts:
        for specified in ("0x00", "0x01"):
            yield from event_words(receipt, hook, SWAP_LEG, [pool, currency, specified], 7)


def swap_reward(receipts, hook, pool, currency):
    return sum(words[4] for words in swap_leg_fees(receipts, hook, pool, currency))


def validate_reward_funding(evidence, receipt, source_receipts, candidate):
    diamond, weth, before, after = (evidence[name] for name in ("diamond", "weth", "before", "after"))
    require(diamond.lower() == candidate["diamond"].lower()
            and weth.lower() == candidate.get("weth", weth).lower(), "funding Diamond or WETH binding drift")
    sources = evidence["poolIds"]
    require(set(sources) == set(REWARD_SWAPS) and len(set(sources.values())) == len(REWARD_SWAPS),
            "funding requires two distinct General pools and one Basket pool")
    earned = {name: swap_reward((source_receipts[label] for label in labels),
                                candidate["basketHook" if name == "basket" else "generalHookV2"],
                                sources[name], weth if name == "basket" else ZERO)
              for name, labels in REWARD_SWAPS.items()}
    initial = before["sources"]
    legacy_native, legacy_weth = (initial[name]["pending"] for name in ("legacyNative", "legacyWeth"))
    require(legacy_native > 0 and all(value > 0 for value in earned.values()),
            "reward funding must cover every source")
    amounts = {"legacyNative": legacy_native, "legacyWeth": legacy_weth,
               "generalNative": earned["generalFirst"] + earned["generalSecond"], "basketWeth": earned["basket"]}
    total = sum(amounts.values())
    require(evidence["transactionHash"] == receipt["transactionHash"], "funding receipt mismatch")
    require(before["unfunded"] == total and after["unfunded"] == 0, "unfunded WETH does not equal the source total")
    for name, amount in amounts.items():
        old, new = initial[name], after["sources"][name]
        require(old["pending"] == amount and new["pending"] == 0 and old["claims"] == old["liability"]
                and new["claims"] == new["liability"] == old["liability"] - amount,
                "funding source claims do not reconcile: " + name)
    for name in ("balance", "globalReserve", "feeReserve"):
        require(after[name] - before[name] == total, "funded WETH delta drift: " + name)
    for name in ("nativeBalance", "rewardBook", "positionRewards"):
        require(after[name] == before[name], "funding changed reward ownership or native custody: " + name)
    remaining = total
    expected_funded = []
    for amount in (legacy_native + legacy_weth, earned["generalFirst"], earned["generalSecond"], earned["basket"]):
        remaining -= amount
        expected_funded.append([amount, remaining])
    actual_funded = list(event_words(receipt, diamond, "SwapRewardFunded(address,uint256,uint256)", [weth], 2))
    require(actual_funded == expected_funded, "funding receipt does not match the source order and amounts")
    wraps = list(event_words(receipt, diamond, "NativeRevenueWrappedToWeth(address,uint256)", [weth], 1))
    require(wraps == [[legacy_native], [earned["generalFirst"]], [earned["generalSecond"]]],
            "funding receipt does not reconcile the native-to-WETH wrap amounts")
    return dict(earned, legacyNative=legacy_native, legacyWeth=legacy_weth, funded=total)


def create3(factory, salt):
    create_x = bytes.fromhex("ba5ed099633d3b313e4d5f7bdc1305d3c28ba5ed")
    proxy_hash = bytes.fromhex("21c35dbe1b344a2488cf3321d6ce542f8e9f305544ff09e4993a62319a497c1f")
    effective = keccak(bytes.fromhex(factory[2:]).rjust(32, b"\0") + (4663).to_bytes(32, "big") + salt)
    proxy = keccak(b"\xff" + create_x + effective + proxy_hash)[-20:]
    return "0x" + keccak(b"\xd6\x94" + proxy + b"\x01")[-20:].hex()


def mine(factory, seed, word, mask, prepared=False, start=0):
    seed = bytearray.fromhex(seed.removeprefix("0x"))
    prefix = (int(factory, 16) << 96) | (1 << 88)
    for nonce in range(start, start + 1_000_000):
        seed[word * 32:(word + 1) * 32] = nonce.to_bytes(32, "big")
        entropy = int.from_bytes(keccak(seed)[-11:], "big") | ((1 << 87) if prepared else 0)
        salt = (prefix | entropy).to_bytes(32, "big")
        predicted = create3(factory, salt)
        if int(predicted, 16) & 0x3fff == mask:
            return nonce, predicted, "0x" + salt.hex()
    raise ValueError("bounded offchain salt search exhausted")


class Rehearsal:
    def __init__(self):
        self.root = Path(os.environ["RUN_DIR"])
        self.url = os.environ["RPC_URL"]
        self.repo = Path(__file__).resolve().parents[3]
        self.candidate = json.loads((self.root / "candidate.json").read_text())
        self.fixture = json.loads((self.repo / "test/fixtures/immutable-hooks-phase-one.json").read_text())
        self.fork_block, self.fork_hash = fork_pin(os.environ)
        require((int(os.environ["FORK_BLOCK"]), os.environ["FORK_BLOCK_HASH"]) == (self.fork_block, self.fork_hash),
                "rehearsal process pin differs from the exported Anvil pin")
        self.diamond = self.fixture["diamond"]
        self.owner = self.fixture["owner"]
        self.rpc("anvil_nodeInfo", [])
        require(int(self.rpc("eth_chainId", []), 16) == 4663, "wrong fork chain")
        self.alice = command("cast", "wallet", "address", "--mnemonic", "test test test test test test test test test test test junk", "--mnemonic-index", "4")
        self.bob = command("cast", "wallet", "address", "--mnemonic", "test test test test test test test test test test test junk", "--mnemonic-index", "5")
        self.liquidator = command("cast", "wallet", "address", "--mnemonic", "test test test test test test test test test test test junk", "--mnemonic-index", "6")
        self.executor = command("cast", "wallet", "address", "--mnemonic", "test test test test test test test test test test test junk", "--mnemonic-index", "0")
        self.pool_manager, self.legacy_hook, _ = self.call(self.diamond, "liquidityIntegration()(address,address,bool)")
        require(self.candidate["generalHook"].lower() == self.fixture["legacyHook"].lower()
                == self.legacy_hook.lower(), "pre-cut General hook address drift")
        require("0x" + keccak(bytes.fromhex(self.code(self.legacy_hook)[2:])).hex()
                == self.fixture["legacyHookRuntimeCodeHash"], "pre-cut General hook runtime drift")
        require(self.candidate["generalHookV2"].lower() not in
                (ZERO, self.legacy_hook.lower(), self.candidate["basketHook"].lower()),
                "General V2 hook must be a separate deployment")
        self.weth = self.scalar(self.legacy_hook, "weth()(address)")
        self.statics = self.scalar(self.diamond, "stakingToken()(address)")
        chain = json.loads((self.repo / "deployments/robinhood-chain-4663.json").read_text())
        self.state_view = chain["contracts"]["stateView"]["address"]
        self.assets = [self.weth, self.statics]
        self.baskets = []
        self.pools = {}
        self.identities = [self.candidate[role] for role in
                           ("generalHook", *CANDIDATE_ROLES)]
        self.preparations = []
        self.positions = []
        self.required = {}
        self.done = set()
        self.owners = sorted(self.scalar(self.owner, "getOwners()(address[])"), key=lambda x: int(x, 16))
        self.threshold = int(self.scalar(self.owner, "getThreshold()(uint256)"))
        require(0 < self.threshold <= len(self.owners), "invalid Safe threshold")
        self.verify_old()
        header = self.rpc("eth_getBlockByNumber", [hex(self.fork_block), False])
        require(header["number"] == hex(self.fork_block) and header["hash"] == self.fork_hash,
                "local Anvil does not match the reviewed fork block")
        for account in [self.owner, self.executor, self.liquidator, *self.owners]:
            if int(self.rpc("eth_getBalance", [account, "latest"]), 16) < 100 * 10**18:
                self.rpc("anvil_setBalance", [account, hex(10000 * 10**18)])

    def rpc(self, method, params):
        return local_rpc(self.url, method, params)

    def call(self, address, signature, *args):
        result = decoded(command("cast", "call", address, signature, *map(abi, args), "--rpc-url", self.url, "--json"))
        request = dict(to=address, data=data(signature, *args))
        block = self.rpc("eth_getBlockByNumber", ["latest", False])
        raw = self.rpc("eth_call", [request, block["number"]])
        append(self.root / "observed-views.jsonl", dict(status="0x1", request=request, result=raw, blockHash=block["hash"],
               blockFile=view_block(self.root, block), blockNumber=block["number"], selector=request["data"][:10], to=address, scenario="phase-two"))
        return result

    def scalar(self, *args):
        return self.call(*args)[0]

    def approve_permit2(self, token, permit2, spender, *, payer, amount, expiry):
        token_allowance = "allowance(address,address)(uint256)"
        # Some tokens expose a fixed unlimited allowance to Permit2.
        if int(self.scalar(token, token_allowance, payer, permit2)) < amount:
            self.send(None, token, data("approve(address,uint256)", permit2, amount), sender=payer)
            require(int(self.scalar(token, token_allowance, payer, permit2)) >= amount,
                    "ERC-20 allowance to Permit2 is below the requested amount")
        self.send(None, permit2, data("approve(address,address,uint160,uint48)", token, spender, amount, expiry),
                  sender=payer)
        permitted, expiration, _ = self.call(permit2, "allowance(address,address,address)(uint160,uint48,uint48)",
                                             payer, token, spender)
        require((int(permitted), int(expiration)) == (amount, expiry), "Permit2 allowance or expiry readback mismatch")

    def code(self, address):
        return self.rpc("eth_getCode", [address, "latest"])

    def warp(self, seconds):
        self.rpc("evm_increaseTime", [seconds])
        self.rpc("anvil_mine", [1])

    def deadline(self):
        return int(self.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16) + 172800

    def record_gas(self, label, receipt):
        block = self.rpc("eth_getBlockByNumber", [receipt["blockNumber"], False])
        used = int(receipt["gasUsed"], 16)
        block_limit = int(block["gasLimit"], 16)
        policy = validate_gas_policy(json.loads((self.root / "chain-gas-policy.json").read_text()), self.fork_hash)
        transaction = self.rpc("eth_getTransactionByHash", [receipt["transactionHash"]])
        transaction_gas = int(transaction["gas"], 16)
        limit = min(block_limit, policy["transactionGasLimit"], policy["blockGasLimit"], transaction_gas)
        require(used <= transaction_gas <= limit, "mined transaction exceeds chain gas policy")
        minimum = int(os.environ.get("STATICS_REHEARSAL_MIN_GAS_HEADROOM_BPS", "1000"))
        require(0 <= minimum < 10_000, "invalid gas headroom policy")
        headroom = (limit - used) * 10_000 // limit
        require(headroom >= minimum, f"{label} has only {headroom} bps effective transaction gas headroom")
        append(self.root / "gas-evidence.jsonl", dict(
            case=label, transactionHash=receipt["transactionHash"], blockHash=receipt["blockHash"],
            gasUsed=used, blockGasLimit=block_limit, transactionGasLimit=transaction_gas,
            chainTransactionGasLimit=policy["transactionGasLimit"], effectiveGasLimit=limit,
            gasHeadroomBps=headroom, minimumHeadroomBps=minimum))
        return headroom

    def reward_ledger(self, token):
        ledger = self.scalar(token, "rewardLedger()(address)")
        require(ledger != ZERO, "basket reward ledger missing")
        return ledger

    def holder_earned(self, basket, wallet, asset):
        return int(self.scalar(self.diamond, "basketHolderEarned(uint256,address,address)(uint256)",
                               basket, wallet, asset))

    def holder_reserve(self, basket, asset):
        return int(self.scalar(self.diamond, "basketHolderRewardReserve(uint256,address)(uint256)", basket, asset))

    def wallet_state(self, token, wallet):
        return dict(eligibility=self.scalar(self.reward_ledger(token),
                    "walletEligibility(address)((uint256,uint256,uint40,uint40))", wallet),
                    locked=self.scalar(token, "lockedBalanceOf(address)(uint256)", wallet),
                    spendable=self.scalar(token, "spendableBalanceOf(address)(uint256)", wallet))

    def snapshot(self):
        topology = dict(owner=self.scalar(self.diamond, "owner()(address)"),
                        facets=self.scalar(self.diamond, "facets()((address,bytes4[])[])"),
                        fee=self.scalar(self.diamond, "poolCreationFee()(uint256)"),
                        integration=self.call(self.diamond, "liquidityIntegration()(address,address,bool)"),
                        manager=self.call(self.diamond, "liquidityManager()(address,bool)"))
        state = dict(topology=topology, custody={}, tokens={}, pools={}, identities={}, positions={})
        state["custody"][ZERO] = {account: self.rpc("eth_getBalance", [account, "latest"])
            for account in (self.diamond, self.owner, self.pool_manager, self.candidate["manager"],
                            self.candidate["router"], self.liquidator)}
        state["positions"]["next"] = self.scalar(self.diamond, "nextPositionId()(uint256)")
        registered = self.scalar(self.diamond, "facetAddress(bytes4)(address)", selector("isBasketDistributor(uint256,address)")) != ZERO
        if registered:
            state["topology"]["distributors"] = {
                str(basket_id): {account: self.scalar(self.diamond, "isBasketDistributor(uint256,address)(bool)", basket_id, account)
                    for account in (self.owner, self.diamond, self.alice, self.bob, self.pool_manager, self.candidate["actor"])}
                for basket_id, _ in self.baskets
            }
            state["topology"]["basketCount"] = self.scalar(self.diamond, "basketCount()(uint256)")
            state["topology"]["preparations"] = {key: self.call(self.diamond,
                "preparedBasketContracts(bytes32)(uint256,address,bool)", key) for key in self.preparations}
        accounts = [self.diamond, self.owner, self.alice, self.bob, self.liquidator, self.pool_manager,
                    self.candidate["manager"], self.candidate["router"], self.candidate["actor"]]
        for asset in self.assets:
            state["custody"][asset] = self.call(self.diamond, "globalReservedByToken(address)(uint256)", asset)
            state["tokens"][asset] = dict(supply=self.scalar(asset, "totalSupply()(uint256)"),
                balances={account: self.scalar(asset, "balanceOf(address)(uint256)", account) for account in accounts},
                treasury=self.scalar(self.diamond, "treasuryAccrued(address)(uint256)", asset),
                unfunded=self.scalar(self.diamond, "unfundedSwapRewards(address)(uint256)", asset),
                claims=self.scalar(self.pool_manager, "balanceOf(address,uint256)(uint256)", self.candidate["router"], int(asset, 16)),
                rewards=self.scalar(self.diamond, "rewardAsset(address)((uint256,uint256,uint256,uint256,uint256,uint256,uint256))", asset),
                allowances={spender: self.scalar(asset, "allowance(address,address)(uint256)", self.alice, spender)
                            for spender in (self.diamond, self.bob, self.candidate["router"])})
        for pool, key in self.pools.items():
            state["pools"][pool] = dict(view=self.scalar(self.diamond, POOL, pool),
                slot=self.call(self.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", pool),
                liquidity=self.scalar(self.state_view, "getLiquidity(bytes32)(uint128)", pool),
                gauge=self.scalar(self.diamond, "gaugePool(bytes32)((bool,bool,uint40,int24,uint128,uint64,uint64))", pool),
                pol=self.scalar(self.diamond, "protocolPolPositionIds(bytes32)(uint256[])", pool))
        for address in self.identities:
            state["identities"][address] = self.code(address)
        for position in self.positions:
            state["positions"][str(position)] = self.scalar(self.diamond,
                STAKE_POSITION, position)
            state["positions"][str(position)] = dict(stake=state["positions"][str(position)],
                legs={pool: self.scalar(self.diamond, LP_LEG, position, pool) for pool in self.pools})
        for basket_id, token in self.baskets:
            state["tokens"][token]["status"] = self.scalar(self.diamond, "basketStatus(uint256)(uint8)", basket_id)
            state["tokens"][token]["launchProgress"] = self.call(self.diamond, "basketLaunchProgress(uint256)(uint256,uint256,uint256[])", basket_id)
            state["tokens"][token]["vault"] = [self.scalar(self.diamond, "vaultBalance(uint256,address)(uint256)",
                                                          basket_id, asset) for asset in (self.weth, self.statics)]
            state["tokens"][token]["wallets"] = {
                wallet: self.wallet_state(token, wallet) for wallet in (self.alice, self.bob)
            }
        if getattr(self, "observe_upgrade_rollback", False):
            state["upgradeHooks"] = self.upgrade_hook_state()
        if hasattr(self, "morpho_context"):
            context = self.morpho_context
            state["morpho"] = dict(
                position=self.scalar(self.diamond, "morphoPositionMarket(uint256,bytes32)((uint256,uint256,uint256,uint256,bool))",
                                     context["position"], context["market"]),
                stake=self.scalar(self.diamond, STAKE_POSITION,
                                  context["position"]),
                wallet=self.wallet_state(self.token, self.alice),
                rewards={asset: self.holder_earned(self.basket_id, self.alice, asset)
                         for asset in (self.weth, self.statics, self.token)},
                balances={asset: self.scalar(asset, "balanceOf(address)(uint256)", context["address"]) for asset in self.assets})
        if hasattr(self, "impairment_context"):
            context = self.impairment_context
            basket, asset, token = context["basket"], context["asset"], context["token"]
            account = self.scalar(self.diamond, "basketCustodyAccount(uint256)(bytes32)", basket)
            state["impairment"] = dict(asset=asset,
                flagged=self.scalar(self.diamond, "isBasketAssetImpaired(uint256,address)(bool)", basket, asset),
                frozen=self.scalar(asset, "frozen()(bool)"),
                vault=self.scalar(self.diamond, "vaultBalance(uint256,address)(uint256)", basket, asset),
                reserved=self.scalar(self.diamond, "reservedByAccount(bytes32,address)(uint256)", account, asset),
                globalReserved=self.scalar(self.diamond, "globalReservedByToken(address)(uint256)", asset),
                principal=self.scalar(self.diamond, "outstandingPrincipal(uint256,address)(uint256)", basket, asset),
                wallet=self.wallet_state(token, self.alice),
                rewards={reward: self.holder_earned(basket, self.alice, reward)
                         for reward in (token, self.weth, asset)},
                rewardReserve=self.holder_reserve(basket, asset),
                feeReserved=self.scalar(self.diamond, "reservedByAccount(bytes32,address)(uint256)",
                    "0x" + keccak(b"statics.custody.account.fees").hex(), asset))
        return state

    def send(self, label, target, calldata, sender=None, value=0, error=None, case_target=None,
             case_data=None, required_calls=(), snapshot=True, gas_limit=None, exact_error=False, rollback_state=None):
        sender = sender or self.alice
        require(rollback_state is None or (label and error and snapshot), "scoped rollback requires a named rejection")
        before = self.snapshot() if error and snapshot else None
        if rollback_state is not None:
            before["caseState"] = rollback_state()
            require(isinstance(before["caseState"], dict) and before["caseState"], "empty scoped rollback state")
        transaction_gas = transaction_limit(self.root, self.rpc)
        if gas_limit is not None:
            require(0 < gas_limit <= transaction_gas, "case gas limit exceeds target cap")
            transaction_gas = gas_limit
        self.rpc("anvil_impersonateAccount", [sender])
        tx_hash = self.rpc("eth_sendTransaction", [dict(to=target, data=calldata, value=hex(value),
                            **{"from": sender}, gas=hex(transaction_gas))])
        for _ in range(100):
            if self.rpc("eth_getTransactionReceipt", [tx_hash]) is not None:
                break
            time.sleep(.1)
        receipt, trace, rows = capture(self.root, self.url, tx_hash, "phase-two")
        require(receipt["status"] == ("0x0" if error else "0x1"), "unexpected mined outcome: " + str(label))
        if label:
            case_target, case_data = case_target or target, case_data or calldata
            matching = [row for row in rows if row["to"].lower() == case_target.lower()
                        and row["calldata"].lower() == case_data.lower()
                        and row["status"] == receipt["status"]]
            require(bool(matching), "mandatory call absent from transaction: " + str(label))
            row = dict(matching[0], case=label)
            requirement = dict(to=case_target, selector=case_data[:10], status=receipt["status"],
                               sender=row["sender"], calldata=case_data)
            if error:
                error_data = error if error.startswith("0x") else selector(error)
                if exact_error:
                    failed_call, _ = at_path(trace, row["callPath"])
                    require(failed_call.get("output", "").lower() == error_data.lower(),
                            "wrong exact EVM revert data: " + label)
                after = self.snapshot()
                # An included payer still pays gas for a mined revert.
                native = after["custody"][ZERO]
                for account in native:
                    if account.lower() == sender.lower():
                        gas_paid = int(receipt["gasUsed"], 16) * int(receipt["effectiveGasPrice"], 16)
                        native[account] = hex(int(native[account], 16) + gas_paid)
                if rollback_state is not None:
                    after["caseState"] = rollback_state()
                require(before == after, "financial rollback failed: " + label)
                state_file = "execution/" + receipt["blockHash"] + "-" + tx_hash + "-state.json"
                save(self.root / state_file, dict(before=before, after=after))
                row.update(expectedError=error_data, stateFile=state_file,
                           requiredState=[*FIELDS, *(key for key in
                               ("upgradeHooks", "morpho", "impairment", "caseState") if key in before)],
                           requiredCalls=list(required_calls))
                requirement.update(expectedError=error_data, requiredState=row["requiredState"],
                                   requiredCalls=list(required_calls))
                if exact_error:
                    row["exactError"] = requirement["exactError"] = True
            require(label not in self.required, "duplicate mandatory case")
            self.required[label] = requirement
            append(self.root / "case-evidence.jsonl", row)
            print("[phase-two] " + label, flush=True)
        return receipt

    def safe(self, label, targets, payloads, values=None, error=None, case_target=None, case_data=None,
             required_calls=(), gas_limit=None, exact_error=False, safe_account=None, rollback_state=None):
        account = safe_account or self.owner
        owners, threshold = self.owners, self.threshold
        if account.lower() != self.owner.lower():
            owners = sorted(self.scalar(account, "getOwners()(address[])"), key=lambda owner: int(owner, 16))
            threshold = int(self.scalar(account, "getThreshold()(uint256)"))
            require(0 < threshold <= len(owners), "invalid alternate Safe threshold")
            for signer in owners[:threshold]:
                if int(self.rpc("eth_getBalance", [signer, "latest"]), 16) < 10**18:
                    self.rpc("anvil_setBalance", [signer, hex(10**18)])
        payload = data("execute(address[],uint256[],bytes[])", targets, values or [0] * len(targets), payloads)
        nonce = self.scalar(account, "nonce()(uint256)")
        tx_args = (self.candidate["batch"], 0, payload, 1, 0, 0, 0, ZERO, ZERO)
        digest = self.scalar(account,
            "getTransactionHash(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,uint256)(bytes32)",
            *tx_args, nonce)
        signatures = "0x"
        for owner in owners[:threshold]:
            self.send(None, account, data("approveHash(bytes32)", digest), sender=owner)
            signatures += owner[2:].rjust(64, "0") + "00" * 32 + "01"
        return self.send(label, account,
            data("execTransaction(address,uint256,bytes,uint8,uint256,uint256,uint256,address,address,bytes)",
                 *tx_args, signatures), sender=self.executor, error=error, case_target=case_target,
            case_data=case_data, required_calls=required_calls, gas_limit=gas_limit, exact_error=exact_error,
            rollback_state=rollback_state)

    def govern(self, label, signature, *args, error=None, exact_error=False, rollback_state=None):
        payload = data(signature, *args)
        return self.safe(label, [self.diamond], [payload], error=error, case_target=self.diamond,
                         case_data=payload, exact_error=exact_error, rollback_state=rollback_state)

    def verify_old(self):
        require(self.scalar(self.diamond, "owner()(address)").lower() == self.owner.lower(), "old owner drift")
        actual = self.scalar(self.diamond, "facets()((address,bytes4[])[])")
        require(len(actual) == 32, "old facet count drift")
        for (address, selectors), expected in zip(actual, self.fixture["facets"]):
            require(address.lower() == expected["address"].lower() and selectors == expected["selectors"], "old routes drift")
            require("0x" + keccak(bytes.fromhex(self.code(address)[2:])).hex() == expected["runtimeCodeHash"],
                    "old facet runtime drift")
        require(sum(len(x[1]) for x in actual) == 226, "old selector count drift")

    def artifacts(self):
        if not hasattr(self, "_artifacts"):
            self._artifacts = []
            build = Path(os.environ["PHASE_TWO_OUT"]).parent
            for path in (build / "info").glob("*.json"):
                info = json.loads(path.read_text())
                for source, contracts in info.get("output", {}).get("contracts", {}).items():
                    for name, value in contracts.items():
                        evm = value.get("evm", {})
                        if not evm.get("deployedBytecode", {}).get("object"):
                            continue
                        self._artifacts.append((name, dict(abi=value.get("abi", []),
                            bytecode=evm["bytecode"], deployedBytecode=evm["deployedBytecode"],
                            methodIdentifiers=evm.get("methodIdentifiers", {}),
                            metadata=json.loads(value["metadata"]))))
        return self._artifacts

    def verify_candidate(self):
        spec = importlib.util.spec_from_file_location("release", self.repo / "scripts/public-hooks/release.py")
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        self.release_gate = release
        verified = []
        for role, name in CANDIDATE_ROLES.items():
            runtime = bytes.fromhex(self.code(self.candidate[role])[2:])
            matching = []
            for label, artifact in self.artifacts():
                if label != name:
                    continue
                try:
                    release.enforce_ipfs_metadata(
                        artifact["metadata"]["settings"],
                        release.hexbytes(artifact["bytecode"]["object"]),
                        release.hexbytes(artifact["deployedBytecode"]["object"]),
                    )
                    release.check_runtime(artifact, runtime)
                except ValueError:
                    continue
                matching.append(artifact)
            require(bool(matching), "candidate differs from isolated build: " + name)
            require(len(runtime) <= 24576, "candidate EIP-170 violation")
            verified.append(dict(role=role, address=self.candidate[role], runtimeKeccak="0x" + keccak(runtime).hex()))
        general = self.candidate["generalHookV2"]
        require(int(general, 16) & 0x3fff == 0x10ec
                and self.scalar(general, "staticsDiamond()(address)").lower() == self.diamond.lower()
                and self.scalar(general, "poolManager()(address)").lower() == self.pool_manager.lower()
                and self.scalar(general, "weth()(address)").lower() == self.weth.lower(),
                "General V2 hook binding drift")
        for role in ("generalHookV2", "basketHook"):
            rate = self.call(self.candidate[role], "defaultFeeRate()(uint16,uint16)")
            require(list(map(int, rate)) == [0, 0], role + " staged fee rate drift")
        factory = self.candidate["basketTokenFactory"]
        runtime = bytes.fromhex(self.code(factory)[2:])
        creation_hash = self.scalar(factory, "tokenCreationCodeHash()(bytes32)").lower()
        require(any(bytes.fromhex(artifact["bytecode"]["object"].removeprefix("0x")) in runtime
                    and "0x" + keccak(bytes.fromhex(artifact["bytecode"]["object"].removeprefix("0x"))).hex() == creation_hash
                    for name, artifact in self.artifacts() if name == "StaticsBasketToken"),
                "token factory runtime differs from isolated token creation code")
        save(self.root / "candidate-runtime-checks.json", verified)

    def finish(self, mandatory):
        require(set(self.required) == set(mandatory), "mandatory scenarios missing: " + str(set(mandatory) - set(self.required)))
        validate_cases(self.root, self.required)
        save(self.root / "case-requirements.json", self.required)
        save(self.root / "summary.json", dict(kind="local-anvil-fork", sourceCommit=os.environ["HEAD_COMMIT"],
            forkBlock=self.fork_block, forkBlockHash=self.fork_hash,
            phase=2, facetCount=FACET_COUNT, selectorCount=SELECTOR_COUNT, mandatoryCases=len(self.required),
            candidateFile="candidate.json", candidateRuntimeChecks="candidate-runtime-checks.json",
            selectorInventory="phase-two-selector-inventory.json", gasEvidence="gas-evidence.jsonl",
            laterMorpho="later-morpho/summary.json", walletCases=self.wallet_evidence, creditCases=self.credit_evidence,
            status="pass"))
