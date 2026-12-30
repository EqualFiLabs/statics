"""Exercise Genesis governance, rewards and secured recovery on the existing Phase 2 fork."""
import json

from accounting_outcomes import GENESIS_BATCH, HANDOFF, LINK
from chain_gas_policy import transaction_limit
from execution_evidence import calls, capture, read_inside, require, save
from lifecycle_outcomes import GENESIS_ACCRUE, GENESIS_REGISTER, TRANSFER_POSITION, reject
from phase_two_runtime import KEY, OWNER, STAKE_POSITION, UNIT, ZERO, abi, command, data, event_words, keccak, selector
from position_lifecycle import _owner_positions


MANDATORY = (
    "genesis-initialize", "genesis-fund-purchase", "genesis-interim-distributor",
    "genesis-interim-consumer", "genesis-first-purchase", "genesis-first-credit",
    "genesis-predecessor-recovery", "genesis-accept-distributor", "genesis-accept-consumer",
    "genesis-bind-protocol", "genesis-repurchase", "genesis-register", "genesis-reward-share",
    "genesis-stake-position", "genesis-link", "genesis-activate-tier", "genesis-transfer-locked",
    "genesis-recovery-caller-rejected",
    "genesis-accrue", "genesis-claim-token", "genesis-treasury-caller-rejected", "genesis-claim-treasury", "genesis-unlink",
    "genesis-transfer-token", "genesis-claim-owner", "genesis-claim-token-batch", "genesis-claim-treasury-batch",
    "genesis-transfer-position", "genesis-relink", "genesis-open-credit", "genesis-linked-recovery",
    "genesis-migrate-recovery",
)

TOKEN_ID = 101
PRINCIPAL = 100_000 * UNIT
BASE = 10_000
BALANCE = "balanceOf(address)(uint256)"
WEIGHT = "genesisEffectiveWeight(uint256)(uint256)"
TOTAL = "genesisTotalWeight()(uint256)"
PENDING_RECOVERY = "pendingGenesisRecovery()(uint256)"
PENDING_REWARD = "pendingGenesisRewards(uint256,address)(uint256)"
OWNER_REWARD = "genesisOwnerClaimable(address,address)(uint256)"
SHARE = "genesisRewardShareBps()(uint16)"
BOOK = "genesisRewardBook(address)((uint256,uint256,uint256,uint256,uint256,uint256,uint256))"
PURCHASE = "quoteGenesisPurchase()((uint256,uint256,uint256,uint256,bool))"
RECOVERY = "quoteGenesisCreditRecovery(uint256)((uint256,uint256,uint256,uint256,uint40))"
ATTRIBUTION = "cumulativeDistributorAttributed(address,address)(uint256)"
CLAIMABLE = "distributorClaimable(address,address)(uint256)"
RECEIVER_LIABILITY = "totalDistributorLiability(address)(uint256)"
DISTRIBUTOR = "activeDistributor()(address)"
CONSUMER = "activeConsumer()(address)"
FINALIZED = "finalized()(bool)"
READY = "genesisRecoveryReady()(bool)"
INTEGRATION_READY = "genesisIntegrationReady()(bool)"
LINKED_POSITION = "linkedPosition(uint256)(uint256)"
LINKED_GENESIS = "linkedGenesis(uint256)(uint256)"
REGISTERED = "genesisRegistered(uint256)(bool)"
LOCKED = "locked(uint256)(bool)"
HAS_CREDIT = "creditActive(uint256)(bool)"
TRANSITION = "onGenesisTransition(uint256,address,address,uint16,uint16)"
RECOVERY_CALLBACK = "onGenesisRecovery(uint256,address)"
TRANSFER_NFT = "transferFrom(address,address,uint256)"
MIGRATE = "migratePendingGenesisRecovery(address)"
ACCEPT_PENDING = "acceptPendingGenesisRecovery(uint256)"
RECEIVED_EVENT = "PendingGenesisRecoveryReceived(address,uint256)"
MIGRATED_EVENT = "PendingGenesisRecoveryMigrated(address,uint256)"
ACCRUED_EVENT = "GenesisRevenueAccrued(address,uint256,uint256,uint256,uint256)"
FEES_CLAIMED_EVENT = "DistributorFeesClaimed(address,address,address,uint256)"


def verify_reward_reserve(book, reserve, pending):
    """Reconcile outstanding wallet and treasury rewards with segregated custody."""
    _, _, indexed, crystallized, claimable, claimed, treasury = book
    require(indexed >= crystallized == claimable + claimed, "Genesis reward book does not conserve distributed rewards")
    require(reserve == indexed - claimed + treasury + pending, "Genesis reward custody does not reconcile")


def verify_payout(before, after, amounts):
    """The same amount leaves the reserve and Diamond and reaches the requested receiver."""
    require(any(amounts.values()), "Genesis claim paid zero")
    for asset, amount in amounts.items():
        old_wallet, old_reserve, old_diamond = before[asset]
        new_wallet, new_reserve, new_diamond = after[asset]
        require((new_wallet - old_wallet, old_reserve - new_reserve, old_diamond - new_diamond) == (amount,) * 3,
                "Genesis claim does not reconcile recipient, reserve and Diamond balances")


def check_nested_call(run, receipt, sender, target, signature, *args):
    field = "execution/" + receipt["blockHash"] + "-" + receipt["transactionHash"] + "-trace.json"
    payload = data(signature, *args).lower()
    trace = read_inside(run.root, field)
    require(any(path and ancestors_ok and not frame.get("error")
                and frame.get("type") in ("CALL", "STATICCALL")
                and frame.get("from", "").lower() == sender.lower()
                and frame.get("to", "").lower() == target.lower()
                and frame.get("input", "").lower() == payload
                for path, frame, ancestors_ok in calls(trace)), "Genesis callback missing from " + signature)


def deploy(run, name, args=()):
    """Deploy the exact Phase 2 build artifact as an ordinary fork transaction."""
    gate = run.release_gate
    artifacts = [(artifact, gate.hexbytes(artifact["bytecode"]["object"])) for label, artifact in run.artifacts()
                 if label == name]
    # A repeated compiler build may emit the same artifact more than once.
    distinct = {creation: artifact for artifact, creation in artifacts}
    require(len(distinct) == 1, "expected one pinned Genesis build artifact: " + name)
    creation, artifact = next(iter(distinct.items()))
    gate.enforce_ipfs_metadata(artifact["metadata"]["settings"], creation,
                               gate.hexbytes(artifact["deployedBytecode"]["object"]))
    if args:
        encoded = command("cast", "abi-encode", "constructor(address,address,address,address,address,uint16)",
                          *map(abi, args))
        creation += gate.hexbytes(encoded)
    run.rpc("anvil_nodeInfo", [])
    gas = transaction_limit(run.root, run.rpc)
    run.rpc("anvil_impersonateAccount", [run.executor])
    tx_hash = run.rpc("eth_sendTransaction", [{"from": run.executor, "data": "0x" + creation.hex(), "gas": hex(gas)}])
    # CREATE has no outer target. Keep the deployment journal independent of Diamond executions.
    root = run.root / "genesis-deployments"
    root.mkdir(exist_ok=True)
    receipt, trace, rows = capture(root, run.url, tx_hash, "phase-two-genesis")
    prefix = f'execution/{receipt["blockHash"]}-{tx_hash}'
    tx = read_inside(root, prefix + "-transaction.json")
    block = read_inside(root, prefix + "-block.json")
    address = receipt["contractAddress"]
    require(receipt["status"] == "0x1" and address and trace["type"] == "CREATE" and not trace.get("error"),
            "Genesis deployment did not mine successfully: " + name)
    require(receipt["transactionHash"] == tx["hash"] == tx_hash and tx_hash in block["transactions"]
            and receipt["blockHash"] == tx["blockHash"] == block["hash"]
            and receipt["blockNumber"] == tx["blockNumber"] == block["number"]
            and tx["to"] is None and receipt["to"] is None
            and tx["from"].lower() == receipt["from"].lower() == trace["from"].lower() == run.executor.lower()
            and trace["to"].lower() == address.lower()
            and gate.hexbytes(tx["input"]) == gate.hexbytes(trace["input"]) == creation,
            "Genesis deployment transaction or CREATE trace does not match its artifact")
    require(all(row["to"].lower() != run.diamond.lower() for row in rows),
            "Genesis constructor may not call the Diamond")
    runtime = gate.hexbytes(run.code(address))
    require(gate.hexbytes(trace["output"]) == runtime, "Genesis CREATE return differs from deployed runtime")
    gate.check_runtime(artifact, runtime)
    return {"address": address, "contract": name, "transactionHash": tx_hash, "blockHash": receipt["blockHash"],
            "runtimeKeccak": "0x" + keccak(runtime).hex(), "compiler": artifact["metadata"]["compiler"]["version"],
            "traceFile": "genesis-deployments/" + prefix + "-trace.json"}


class GenesisLifecycle:
    def __init__(self, run):
        self.run = run
        self.diamond = run.diamond
        self.alice = run.alice
        self.bob = run.bob
        self.statics = run.statics
        self.weth = run.weth
        self.assets = (self.statics, self.weth)
        manifest = json.loads((run.repo / "deployments/robinhood-mainnet-genesis.json").read_text())
        contracts = manifest["contracts"]
        self.genesis = contracts["operatorsNft"]["address"]
        self.vault = contracts["genesisVault"]["address"]
        self.registry = contracts["activationRegistry"]["address"]
        self.receiver = contracts["feeReceiver"]["address"]
        self.launch = contracts["launchDistributor"]["address"]
        self.treasury = self.read("treasury()(address)")
        self.quoter = manifest["externalDependencies"]["quoter"]["address"]
        pool = manifest["canonicalPool"]["poolKey"]
        self.key = (pool["currency0"], pool["currency1"], pool["fee"], pool["tickSpacing"], pool["hooks"])
        require(self.key[0].lower() == self.weth.lower() and self.key[1].lower() == self.statics.lower(),
                "Genesis market assets differ from the established fork assets")
        require(self.run.scalar(self.receiver, "poolId()(bytes32)") == manifest["canonicalPool"]["poolId"]
                == self.run.pool_id(self.key), "Genesis fee receiver market binding differs from deployment")
        for role in ("operatorsNft", "genesisVault", "activationRegistry", "feeReceiver", "launchDistributor"):
            address = contracts[role]["address"]
            expected_hash = contracts[role]["runtimeCodeHash"]
            require("0x" + keccak(bytes.fromhex(run.code(address)[2:])).hex() == expected_hash,
                    "Genesis production runtime drift: " + role)
            require(run.scalar(address, "owner()(address)").lower() == run.owner.lower(),
                    "Genesis owner differs from the fork governance Safe: " + role)
        for contract in (self.vault, self.registry, self.launch):
            require(run.scalar(contract, "treasury()(address)").lower() == self.treasury.lower(),
                    "Genesis contracts and Diamond use different treasuries")
        self.original_share = self.num(SHARE, target=self.launch)
        require(0 < self.original_share < BASE, "pinned Genesis fee split must serve both wallets and treasury")
        self.deployments = []

    def read(self, signature, *args, target=None):
        return self.run.scalar(target or self.diamond, signature, *args)

    def num(self, signature, *args, target=None):
        return int(self.read(signature, *args, target=target))

    def token_owner(self):
        return self.read(OWNER, TOKEN_ID, target=self.genesis).lower()

    def balance(self, token, account):
        return self.num(BALANCE, account, target=token)

    def reserve(self, asset):
        return self.num("reservedByAccount(bytes32,address)(uint256)", self.account, asset)

    def book(self, asset):
        return tuple(map(int, self.read(BOOK, asset)))

    def check_reserves(self):
        for asset in self.assets:
            pending = self.num(PENDING_RECOVERY) if asset == self.statics else 0
            verify_reward_reserve(self.book(asset), self.reserve(asset), pending)

    def transact(self, label, target, signature, *args, sender=None, value=0, error=None):
        return self.run.send(label, target, data(signature, *args), sender=sender, value=value, error=error)

    def govern(self, label, targets, payloads, *, safe_account=None, case_target=None, case_payload=None):
        return self.run.safe(label, targets, payloads, case_target=case_target or targets[-1],
                             case_data=case_payload or payloads[-1], safe_account=safe_account)

    def deployed(self, name, args=()):
        evidence = deploy(self.run, name, args)
        self.deployments.append(evidence)
        return evidence["address"]

    def new_distributor(self):
        distributor = self.deployed("GenesisLaunchDistributor",
            (self.receiver, self.genesis, self.registry, self.treasury, self.run.owner, self.original_share))
        for getter, expected in (("feeReceiver", self.receiver), ("genesis", self.genesis),
                                 ("activationRegistry", self.registry), ("treasury", self.treasury),
                                 ("owner", self.run.owner), ("statics", self.statics), ("numeraire", self.weth),
                                 ("genesisRecoveryVault", self.vault)):
            require(self.read(getter + "()(address)", target=distributor).lower() == expected.lower(),
                    "Genesis distributor constructor binding drift: " + getter)
        require(self.num("totalWeight()(uint256)", target=distributor) == 0
                and self.num(PENDING_RECOVERY, target=distributor) == 0
                and self.num(SHARE, target=distributor) == self.original_share,
                "new Genesis distributor has unexpected initial accounting")
        return distributor

    def initialize(self):
        require(self.read("genesisCollection()(address)") == ZERO and not self.read(READY)
                and not self.read(INTEGRATION_READY)
                and self.read("protocol()(address)", target=self.genesis) == ZERO,
                "Genesis handoff requires the pinned unconfigured Diamond and collection")
        require(self.read(DISTRIBUTOR, target=self.receiver).lower() == self.launch.lower()
                == self.read(CONSUMER, target=self.registry).lower() and not self.read(FINALIZED, target=self.launch),
                "Genesis launch distributor differs from the pinned active predecessor")
        initializer = self.deployed("StaticsGenesisIntegrationInit")
        args = (self.genesis, self.vault, self.registry, self.receiver, self.statics, self.weth, self.original_share)
        self.run.govern("genesis-initialize", "diamondCut((address,uint8,bytes4[])[],address,bytes)",
                        [], initializer, data("initialize((address,address,address,address,address,address,uint16))", args))
        for signature, expected in (("genesisCollection()(address)", self.genesis),
                                    ("genesisRecoveryVault()(address)", self.vault),
                                    ("genesisRecoveryAsset()(address)", self.statics)):
            require(self.read(signature).lower() == expected.lower(), "Diamond Genesis configuration drift")
        require(self.num(SHARE) == self.original_share and not self.read(READY),
                "Genesis initialization incorrectly changed readiness or reward shares")
        require(self.read("genesisRecoveryCallback()(bytes4)") == selector(RECOVERY_CALLBACK),
                "Genesis callback acknowledgement differs from the implemented recovery selector")
        self.account = self.read("genesisRewardCustodyAccount()(bytes32)")
        require(self.account == "0x" + keccak(b"statics.custody.account.genesis.rewards").hex(),
                "Genesis reward custody account identifier drift")
        self.check_reserves()

    def fund_purchase(self):
        price = int(self.read(PURCHASE, target=self.vault)[0])
        tier = self.num("tierCost(uint8)(uint256)", 1, target=self.registry)
        # Both credit payouts plus unused credit return price less the recovery residual.
        residual = self.num("RECOVERY_RESIDUAL()(uint256)", target=self.vault)
        amount = price + residual + tier + 1000 * UNIT
        quoted, _ = self.run.call(self.quoter, "quoteExactOutputSingle((" + KEY + ",bool,uint128,bytes))(uint256,uint256)",
                                  (self.key, True, amount, "0x"))
        quoted = int(quoted)
        require(0 < quoted <= 100 * UNIT, "pinned Genesis purchase exceeds the fixture's market funding bound")
        before_statics = self.balance(self.statics, self.alice)
        available = self.balance(self.weth, self.alice)
        if available < quoted + UNIT:
            self.transact(None, self.weth, "deposit()", value=quoted + UNIT - available)
        self.run.approve(self.weth, self.run.candidate["router"])
        before_weth = self.balance(self.weth, self.alice)
        self.run.swap("genesis-fund-purchase", self.key, True, amount)
        require(self.balance(self.statics, self.alice) - before_statics == amount
                and before_weth - self.balance(self.weth, self.alice) == quoted,
                "real Genesis market acquisition differs from its quote")

    def buy(self, label):
        require(self.token_owner() == self.vault.lower()
                and self.read("isVaultInventory(uint256)(bool)", TOKEN_ID, target=self.vault),
                "reviewed Genesis token is no longer available in the pinned vault")
        price, _, _, required_native, epoch = self.read(PURCHASE, target=self.vault)
        require(not epoch, "Genesis credit requires the post-epoch vault")
        self.run.approve(self.statics, self.vault)
        before = self.balance(self.statics, self.alice)
        self.transact(label, self.vault, "buyGenesis(uint256,address)", TOKEN_ID, self.alice, value=int(required_native))
        require(self.token_owner() == self.alice.lower() and before - self.balance(self.statics, self.alice) == int(price),
                "Genesis purchase fails to settle ownership and STATICS cost")

    def open_credit(self, label, owner):
        before = self.balance(self.statics, owner)
        fee = self.num("creditOriginationFee()(uint256)", target=self.vault)
        self.transact(label, self.vault, "openGenesisCredit(uint256,uint256)", TOKEN_ID, PRINCIPAL, sender=owner, value=fee)
        require(self.read(HAS_CREDIT, TOKEN_ID, target=self.vault) and self.read(LOCKED, TOKEN_ID, target=self.genesis)
                and self.balance(self.statics, owner) - before == PRINCIPAL, "Genesis credit principal does not settle")
        return tuple(map(int, self.read(RECOVERY, TOKEN_ID, target=self.vault)))

    def recover(self, label, quote, owner):
        unused, residual, incentive, distribution, recoverable_at = quote
        require(residual == incentive + distribution and distribution > 0 and incentive > 0,
                "Genesis recovery quote does not fund both caller and rewards")
        timestamp = int(self.run.rpc("eth_getBlockByNumber", ["latest", False])["timestamp"], 16)
        require(timestamp < recoverable_at, "Genesis credit maturity did not advance")
        self.run.warp(recoverable_at - timestamp + 1)
        owner_before = self.balance(self.statics, owner)
        caller = self.run.liquidator
        caller_before = self.balance(self.statics, caller)
        receipt = self.transact(label, self.vault, "recoverGenesisCredit(uint256)", TOKEN_ID, sender=caller)
        require(self.token_owner() == self.vault.lower() and not self.read(HAS_CREDIT, TOKEN_ID, target=self.vault)
                and self.balance(self.statics, owner) - owner_before == unused
                and self.balance(self.statics, caller) - caller_before == incentive,
                "Genesis recovery does not reconcile vault ownership and borrower/caller payouts")
        return receipt

    def activate_interim(self, predecessor):
        self.govern("genesis-interim-distributor", [self.receiver, predecessor],
                    [data("proposeDistributor(address)", predecessor), data("acceptFeeReceiverRole()")])
        self.govern("genesis-interim-consumer", [self.launch, self.registry, predecessor],
                    [data("finalizeLaunchRewards()"), data("proposeConsumer(address)", predecessor),
                     data("acceptActivationConsumer()")])
        require(self.read(FINALIZED, target=self.launch) and self.read(READY, target=predecessor)
                and self.read(DISTRIBUTOR, target=self.receiver).lower() == predecessor.lower()
                == self.read(CONSUMER, target=self.registry).lower(),
                "launch distributor handoff did not activate both interim roles")

    def handoff_state(self, predecessor):
        return dict(
            distributor=self.read(DISTRIBUTOR, target=self.receiver),
            consumer=self.read(CONSUMER, target=self.registry),
            predecessorFinalized=self.read(FINALIZED, target=predecessor),
            recoveryReady=self.read(READY), integrationReady=self.read(INTEGRATION_READY),
            pending=[self.num(PENDING_RECOVERY, target=target) for target in (predecessor, self.diamond)],
            custody=self.claim_state(predecessor),
        )

    def reject_handoff(self, label, error, predecessor):
        self.run.govern(label, HANDOFF, error=data(error, predecessor), exact_error=True,
                        rollback_state=lambda: self.handoff_state(predecessor))

    def accrual_state(self):
        return dict(ready=self.read(READY), integration=self.read(INTEGRATION_READY),
                    distributor=self.read(DISTRIBUTOR, target=self.receiver),
                    consumer=self.read(CONSUMER, target=self.registry), pending=self.num(PENDING_RECOVERY),
                    weight=self.num(TOTAL), books={asset: self.book(asset) for asset in self.assets},
                    custody=self.claim_state(self.receiver), receiver={asset: (
                        self.num(ATTRIBUTION, self.diamond, asset, target=self.receiver),
                        self.num(CLAIMABLE, self.diamond, asset, target=self.receiver),
                        self.num(RECEIVER_LIABILITY, asset, target=self.receiver),
                    ) for asset in self.assets})

    def reject_early_accrual(self):
        self.trade_for_fees()
        self.transact(None, self.receiver, "harvest()")
        before = self.accrual_state()
        require(not before["ready"] and before["distributor"].lower() == self.diamond.lower()
                and all(asset_state[1] > 0 for asset_state in before["receiver"].values()),
                "accrual readiness needs real harvested fees owned by the active distributor")
        reject(self.run, "lifecycle-genesis-accrue-not-ready", (), (), self.accrual_state,
               target=self.diamond, sender=self.alice)

    def settle_ready_accrual(self):
        before = self.accrual_state()
        require(before["ready"] and not before["integration"] and before["weight"] == 0,
                "recovery must become ready before binding and enrollment")
        receipt = self.transact("lifecycle-genesis-accrue-ready", self.diamond, GENESIS_ACCRUE)
        settled = self.accrual_state()
        for asset in self.assets:
            attributed, amount, liability = before["receiver"][asset]
            receiver, reserve, diamond = before["custody"][asset]
            old_book, book = before["books"][asset], settled["books"][asset]
            require(amount > 0 and settled["receiver"][asset] == (attributed, 0, liability - amount)
                    and settled["custody"][asset] == (receiver - amount, reserve + amount, diamond + amount)
                    and book == (*old_book[:6], old_book[6] + amount)
                    and list(event_words(receipt, self.receiver, FEES_CLAIMED_EVENT,
                                         [self.diamond, asset, self.diamond], 1)) == [[amount]]
                    and list(event_words(receipt, self.diamond, ACCRUED_EVENT, [asset], 4))
                    == [[amount, 0, amount, book[0]]],
                    "ready Genesis accrual did not settle the actual receiver claim, reserve and treasury liability")
        require(settled["pending"] == before["pending"], "accrual consumed unindexed recovery")
        self.check_reserves()
        empty = self.transact("lifecycle-genesis-accrue-empty", self.diamond, GENESIS_ACCRUE)
        require(self.accrual_state() == settled and all(
                not list(event_words(empty, self.diamond, ACCRUED_EVENT, [asset], 4))
                and not list(event_words(empty, self.receiver, FEES_CLAIMED_EVENT, [self.diamond, asset, self.diamond], 1))
                for asset in self.assets), "empty Genesis accrual repeated payment or allocation")

    def receive_recovery(self, predecessor, amount):
        self.reject_handoff("accounting-genesis-inactive-distributor", "GenesisDistributorNotActive(address)",
                            predecessor)
        predecessor_before = self.balance(self.statics, predecessor)
        diamond_before = self.balance(self.statics, self.diamond)
        reserve_before = self.reserve(self.statics)
        receipt = self.govern("genesis-accept-distributor", [self.receiver, self.diamond],
                             [data("proposeDistributor(address)", self.diamond), data("acceptGenesisDistributorRole()")])
        check_nested_call(self.run, receipt, self.receiver, predecessor, MIGRATE, self.diamond)
        check_nested_call(self.run, receipt, predecessor, self.diamond, ACCEPT_PENDING, amount)
        require(self.read(DISTRIBUTOR, target=self.receiver).lower() == self.diamond.lower()
                and not self.read(READY) and not self.read(INTEGRATION_READY),
                "Genesis consumer or collection appears active before handoff")
        require(self.num(PENDING_RECOVERY, target=predecessor) == 0 and self.num(PENDING_RECOVERY) == amount
                and predecessor_before - self.balance(self.statics, predecessor) == amount
                and self.balance(self.statics, self.diamond) - diamond_before == amount
                and self.reserve(self.statics) - reserve_before == amount,
                "incoming Genesis recovery migration does not reconcile token balances and reserves")
        require(list(event_words(receipt, self.diamond, RECEIVED_EVENT, [predecessor], 1)) == [[amount]],
                "Diamond receipt does not emit incoming recovery amount")
        self.reject_handoff("accounting-genesis-unfinalized-consumer",
                            "GenesisConsumerPredecessorNotFinalized(address)", predecessor)
        self.reject_early_accrual()
        self.govern("genesis-accept-consumer", [predecessor, self.registry, self.diamond],
                    [data("finalizeLaunchRewards()"), data("proposeConsumer(address)", self.diamond),
                     data("acceptGenesisConsumerRole()")])
        require(self.read(FINALIZED, target=predecessor) and self.read(READY) and not self.read(INTEGRATION_READY)
                and self.read(CONSUMER, target=self.registry).lower() == self.diamond.lower(),
                "Genesis consumer handoff did not activate recovery independently of collection binding")
        self.settle_ready_accrual()
        self.check_reserves()

    def register(self, inherited):
        def enrollment_state():
            return dict(ready=self.read(READY), integration=self.read(INTEGRATION_READY),
                        protocol=self.read("protocol()(address)", target=self.genesis), owner=self.token_owner(),
                        enrollment=(self.read(REGISTERED, TOKEN_ID), self.num(WEIGHT, TOKEN_ID), self.num(TOTAL)),
                        pending=self.num(PENDING_RECOVERY),
                        rewards={asset: (self.num(PENDING_REWARD, TOKEN_ID, asset), self.book(asset)) for asset in self.assets},
                        custody=self.claim_state(self.alice))

        require(self.read(READY) and not self.read(INTEGRATION_READY) and self.token_owner() == self.alice.lower(),
                "registration rejection needs a token owner after consumer acceptance and before collection binding")
        reject(self.run, "lifecycle-genesis-register-unbound", (TOKEN_ID,), (), enrollment_state,
               target=self.diamond, sender=self.alice)
        self.govern("genesis-bind-protocol", [self.genesis], [data("bindProtocol(address)", self.diamond)])
        require(self.read(INTEGRATION_READY) and self.read("protocol()(address)", target=self.genesis).lower()
                == self.diamond.lower(), "Genesis collection binding is not active")
        self.check_reserves()
        require(self.num(TOTAL) == 0 and not self.read(REGISTERED, TOKEN_ID)
                and self.num(WEIGHT, TOKEN_ID) == 0 and self.num(PENDING_RECOVERY) == inherited,
                "unregistered repurchase altered Genesis reward weight or consumed deferred recovery")
        receipt = self.transact("genesis-register", self.diamond, GENESIS_REGISTER, TOKEN_ID)
        require(self.read(REGISTERED, TOKEN_ID) and self.num(WEIGHT, TOKEN_ID) == self.num(TOTAL) == BASE
                and self.num(PENDING_RECOVERY) == 0 and self.num(PENDING_REWARD, TOKEN_ID, self.statics) == inherited
                and list(event_words(receipt, self.diamond, "GenesisRegistered(uint256,uint256,uint256)",
                                     [hex(TOKEN_ID)], 2)) == [[BASE, BASE]],
                "sole registration does not index the inherited recovery distribution")
        reject(self.run, "lifecycle-genesis-register-replay", (TOKEN_ID,), (TOKEN_ID,), enrollment_state,
               target=self.diamond, sender=self.alice)
        new_share = self.original_share // 2
        self.run.govern("genesis-reward-share", "setGenesisRewardShareBps(uint16)", new_share)
        require(self.num(SHARE) == new_share
                and self.num(PENDING_REWARD, TOKEN_ID, self.statics) == inherited,
                "governed Genesis split changed past rewards")

    def position_link(self, position, multiplier, linked):
        observed = (self.num(LINKED_GENESIS, position), self.num(LINKED_POSITION, TOKEN_ID))
        require(observed == ((TOKEN_ID, position) if linked else (0, 0)), "Genesis position links disagree")
        require(self.read(LOCKED, position) == linked
                and self.read(LOCKED, TOKEN_ID, target=self.genesis) == linked, "Genesis pair lock status differs from links")
        state = self.read(STAKE_POSITION, position)
        require(tuple(map(int, state[:2])) == (UNIT, multiplier), "Genesis multiplier modified staking principal or weight")

    def stake_and_activate(self):
        position = self.num("nextPositionId()(uint256)")
        fee = self.num("positionCreationFee()(uint256)")
        self.run.approve(self.statics, self.diamond, amount=UNIT)
        self.transact("genesis-stake-position", self.diamond, "createAndStake(uint256,address,address[])",
                      UNIT, self.alice, [], value=fee)
        self.position_link(position, BASE, False)
        self.transact("genesis-link", self.diamond, LINK, position, TOKEN_ID)
        self.position_link(position, BASE, True)

        def linked_state():
            return dict(
                tokenOwner=self.token_owner(), positionOwner=self.read(OWNER, position),
                link=[self.num(LINKED_GENESIS, position), self.num(LINKED_POSITION, TOKEN_ID)],
                locks=[self.read(LOCKED, position), self.read(LOCKED, TOKEN_ID, target=self.genesis)],
                stake=self.read(STAKE_POSITION, position), total=self.num(TOTAL),
                weight=self.num(WEIGHT, TOKEN_ID), pending=self.num(PENDING_RECOVERY),
                custody=self.claim_state(self.alice),
            )

        self.run.send("accounting-genesis-duplicate-link", self.diamond, data(LINK, position, TOKEN_ID),
                      error=data("GenesisAlreadyLinked(uint256,uint256)", TOKEN_ID, position),
                      exact_error=True, rollback_state=linked_state)
        tier_cost = self.num("tierCost(uint8)(uint256)", 1, target=self.registry)
        self.run.approve(self.statics, self.registry, amount=tier_cost)
        treasury_before = self.balance(self.statics, self.treasury)
        receipt = self.transact("genesis-activate-tier", self.registry, "activate(uint256,uint8)", TOKEN_ID, 1)
        multiplier = self.num("multiplierBps(uint256)(uint16)", TOKEN_ID, target=self.registry)
        require(multiplier > BASE and self.num(WEIGHT, TOKEN_ID) == self.num(TOTAL) == multiplier
                and self.balance(self.statics, self.treasury) - treasury_before == tier_cost,
                "Genesis activation does not reconcile registry multiplier, reward weight and tier payment")
        check_nested_call(self.run, receipt, self.registry, self.diamond, TRANSITION,
                          TOKEN_ID, self.alice, self.alice, BASE, multiplier)
        self.position_link(position, multiplier, True)
        self.transact("genesis-transfer-locked", self.genesis, TRANSFER_NFT, self.alice, self.bob, TOKEN_ID,
                      error=data("GenesisLocked(uint256)", TOKEN_ID))
        self.transact("genesis-recovery-caller-rejected", self.diamond, RECOVERY_CALLBACK, TOKEN_ID, self.alice,
                      sender=self.bob, error=data("UnauthorizedGenesis(address)", self.bob))
        require(self.token_owner() == self.alice.lower(), "rejected Genesis transfer or callback changed ownership")
        self.position_link(position, multiplier, True)
        return position, multiplier

    def trade_for_fees(self):
        self.run.approve(self.statics, self.run.candidate["router"], amount=10 * UNIT)
        self.run.swap(None, self.key, True, -(UNIT // 10))
        self.run.swap(None, self.key, False, -10 * UNIT)

    def accrue_fees(self, label=None):
        self.trade_for_fees()
        before = {asset: (self.num(ATTRIBUTION, self.diamond, asset, target=self.receiver),
                          self.reserve(asset), self.book(asset)) for asset in self.assets}
        self.transact(label, self.diamond, "accrueGenesisRewards()")
        share = self.num(SHARE)
        for asset, (attribution, reserved, book) in before.items():
            gross = self.num(ATTRIBUTION, self.diamond, asset, target=self.receiver) - attribution
            indexed = gross * share // BASE
            updated = self.book(asset)
            require(indexed > 0 and self.reserve(asset) - reserved == gross
                    and updated[2] - book[2] == indexed and updated[6] - book[6] == gross - indexed,
                    "Genesis fees from the deployed Doppler market do not reconcile with the Diamond reward split")
        self.check_reserves()

    def claim_state(self, receiver):
        return {asset: (self.balance(asset, receiver), self.reserve(asset), self.balance(asset, self.diamond))
                for asset in self.assets}

    def token_claim(self):
        amount = self.num(PENDING_REWARD, TOKEN_ID, self.weth)
        before = self.claim_state(self.alice)
        self.transact("genesis-claim-token", self.diamond, "claimGenesisRewards(uint256,address,address)",
                      TOKEN_ID, self.weth, self.alice)
        verify_payout(before, self.claim_state(self.alice), {self.statics: 0, self.weth: amount})
        require(self.num(PENDING_REWARD, TOKEN_ID, self.weth) == 0, "Genesis token reward remains after claim")
        self.check_reserves()

    def treasury_claim(self, label, batch=False):
        amounts = {asset: self.book(asset)[6] for asset in self.assets}
        if batch:
            require(all(amounts.values()), "paired Genesis treasury claim requires value in both asset ledgers")
            payload = data("claimAllGenesisTreasuryRewards(address)", self.treasury)
        else:
            amounts[self.statics] = 0
            payload = data("claimGenesisTreasuryRewards(address,address)", self.weth, self.treasury)
        before = self.claim_state(self.treasury)
        if not batch:
            self.run.send("genesis-treasury-caller-rejected", self.diamond, payload, sender=self.bob,
                          error=data("UnauthorizedTreasury(address)", self.bob))
            require(self.claim_state(self.treasury) == before and self.book(self.weth)[6] == amounts[self.weth],
                    "rejected Treasury claim changed Genesis rewards")
        self.govern(label, [self.diamond], [payload], safe_account=self.treasury)
        verify_payout(before, self.claim_state(self.treasury), amounts)
        require(all(not self.book(asset)[6] for asset, amount in amounts.items() if amount),
                "paid Genesis treasury liability remains outstanding")
        self.check_reserves()

    def transfer_and_claim(self, position, multiplier):
        def position_state():
            return dict(positionOwner=self.read(OWNER, position),
                        ownerIndices=[sorted(_owner_positions(self.run, wallet)) for wallet in (self.alice, self.bob)],
                        links=[self.num(LINKED_GENESIS, position), self.num(LINKED_POSITION, TOKEN_ID)],
                        locks=[self.read(LOCKED, position), self.read(LOCKED, TOKEN_ID, target=self.genesis)],
                        stake=self.read(STAKE_POSITION, position), custody=self.claim_state(self.alice),
                        entitlement={asset: (self.num(PENDING_REWARD, TOKEN_ID, asset),
                                             self.num(OWNER_REWARD, self.alice, asset),
                                             self.num(OWNER_REWARD, self.bob, asset)) for asset in self.assets})

        linked = position_state()
        require(linked["positionOwner"].lower() == self.alice.lower() and linked["locks"] == [True, True]
                and position in linked["ownerIndices"][0] and position not in linked["ownerIndices"][1]
                and linked["entitlement"][self.statics][0] > 0,
                "linked PositionNFT transfer needs the current owner, a Genesis lock and unclaimed rewards")
        transfer = (self.alice, self.bob, position)
        reject(self.run, "lifecycle-genesis-position-transfer-locked", transfer, (position,), position_state,
               target=self.diamond, sender=self.alice)
        self.transact("genesis-unlink", self.diamond, "unlinkGenesis(uint256,uint256)", position, TOKEN_ID)
        self.position_link(position, BASE, False)
        unlinked = position_state()
        receipt = self.transact("genesis-transfer-position", self.diamond, TRANSFER_POSITION, *transfer)
        transferred = position_state()
        require(transferred["positionOwner"].lower() == self.bob.lower()
                and set(transferred["ownerIndices"][0]) == set(unlinked["ownerIndices"][0]) - {position}
                and set(transferred["ownerIndices"][1]) == set(unlinked["ownerIndices"][1]) | {position}
                and all(transferred[key] == unlinked[key] for key in ("links", "locks", "stake", "entitlement", "custody"))
                and self.token_owner() == self.alice.lower()
                and list(event_words(receipt, self.diamond, "Transfer(address,address,uint256)",
                                     [self.alice, self.bob, hex(position)], 0)) == [[]],
                "unlinked PositionNFT did not transfer independently of past Genesis rewards and collection ownership")
        pending = {asset: self.num(PENDING_REWARD, TOKEN_ID, asset) for asset in self.assets}
        require(pending[self.statics] > 0 and all(self.num(OWNER_REWARD, self.alice, asset) == 0 for asset in self.assets),
                "Genesis transfer requires unclaimed token rewards and a clean owner ledger")
        receipt = self.transact("genesis-transfer-token", self.genesis, TRANSFER_NFT, self.alice, self.bob, TOKEN_ID)
        check_nested_call(self.run, receipt, self.registry, self.diamond, TRANSITION,
                          TOKEN_ID, self.alice, self.bob, multiplier, BASE)
        require(self.token_owner() == self.bob.lower() and self.num(WEIGHT, TOKEN_ID) == self.num(TOTAL) == BASE
                and self.num("tierOf(uint256)(uint8)", TOKEN_ID, target=self.registry) == 0,
                "Genesis transfer did not reset activation and update reward weight")
        for asset, amount in pending.items():
            require(self.num(OWNER_REWARD, self.alice, asset) == amount
                    and self.num(OWNER_REWARD, self.bob, asset) == self.num(PENDING_REWARD, TOKEN_ID, asset) == 0,
                    "Genesis transfer moved previous owner's rewards to the transferee")

        before = self.claim_state(self.alice)
        self.transact("genesis-claim-owner", self.diamond, "claimGenesisOwnerRewards(address,address)",
                      self.statics, self.alice)
        verify_payout(before, self.claim_state(self.alice), {self.statics: pending[self.statics], self.weth: 0})
        require(self.num(OWNER_REWARD, self.alice, self.statics) == 0, "Genesis prior owner balance remains after claim")

        self.accrue_fees()
        bob_amounts = {asset: self.num(PENDING_REWARD, TOKEN_ID, asset) for asset in self.assets}
        require(all(bob_amounts.values()), "paired Genesis token claim requires value in both asset ledgers")
        before = self.claim_state(self.bob)
        def reward_state():
            return dict(owner=self.token_owner(), weight=self.num(WEIGHT, TOKEN_ID), total=self.num(TOTAL),
                        claims={asset: [self.num(PENDING_REWARD, TOKEN_ID, asset),
                                        self.num(OWNER_REWARD, self.alice, asset),
                                        self.num(OWNER_REWARD, self.bob, asset)] for asset in self.assets},
                        books={asset: self.book(asset) for asset in self.assets},
                        alice=self.claim_state(self.alice), bob=self.claim_state(self.bob))

        self.run.send("accounting-genesis-previous-owner", self.diamond, data(GENESIS_BATCH, [TOKEN_ID], self.alice),
                      error=data("NotGenesisOwner(uint256,address,address)", TOKEN_ID, self.alice, self.bob),
                      exact_error=True, rollback_state=reward_state)
        self.transact("genesis-claim-token-batch", self.diamond, GENESIS_BATCH, [TOKEN_ID], self.bob, sender=self.bob)
        verify_payout(before, self.claim_state(self.bob), bob_amounts)
        require(all(self.num(PENDING_REWARD, TOKEN_ID, asset) == 0 for asset in self.assets),
                "batched Genesis token claims remain pending")
        self.run.send("accounting-genesis-paid-replay", self.diamond, data(GENESIS_BATCH, [TOKEN_ID], self.bob),
                      sender=self.bob, error="NoRewards()", exact_error=True, rollback_state=reward_state)
        self.treasury_claim("genesis-claim-treasury-batch", batch=True)

    def recover_linked(self, position):
        self.transact("genesis-relink", self.diamond, "linkGenesis(uint256,uint256)", position, TOKEN_ID, sender=self.bob)
        self.position_link(position, BASE, True)
        quote = self.open_credit("genesis-open-credit", self.bob)
        reserve_before = self.reserve(self.statics)
        receipt = self.recover("genesis-linked-recovery", quote, self.bob)
        amount = quote[3]
        check_nested_call(self.run, receipt, self.vault, self.diamond, "checkpointGenesisRecovery(uint256,address)",
                          TOKEN_ID, self.bob)
        check_nested_call(self.run, receipt, self.genesis, self.diamond, RECOVERY_CALLBACK, TOKEN_ID, self.bob)
        check_nested_call(self.run, receipt, self.registry, self.diamond, TRANSITION,
                          TOKEN_ID, self.bob, self.vault, BASE, BASE)
        check_nested_call(self.run, receipt, self.vault, self.diamond, "accrueGenesisRecovery(uint256)", amount)
        require(self.read(REGISTERED, TOKEN_ID) and self.num(WEIGHT, TOKEN_ID) == self.num(TOTAL) == 0
                and self.num(PENDING_RECOVERY) == amount and self.reserve(self.statics) - reserve_before == amount
                and self.read(OWNER, position).lower() == self.bob.lower(),
                "linked recovery failed to preserve enrollment or PositionNFT while deferring reward custody")
        self.position_link(position, BASE, False)
        self.check_reserves()
        return amount

    def migrate_recovery(self, successor, amount):
        before = (self.balance(self.statics, self.diamond), self.balance(self.statics, successor), self.reserve(self.statics))
        payload = data(MIGRATE, successor)
        receipt = self.govern("genesis-migrate-recovery", [self.receiver, successor, self.registry, successor],
            [data("proposeDistributor(address)", successor), data("acceptFeeReceiverRole()"),
             data("proposeConsumer(address)", successor), data("acceptActivationConsumer()")],
            case_target=self.diamond, case_payload=payload)
        check_nested_call(self.run, receipt, self.diamond, successor, ACCEPT_PENDING, amount)
        after = (self.balance(self.statics, self.diamond), self.balance(self.statics, successor), self.reserve(self.statics))
        require((before[0] - after[0], after[1] - before[1], before[2] - after[2]) == (amount,) * 3
                and self.num(PENDING_RECOVERY) == 0 and self.num(PENDING_RECOVERY, target=successor) == amount,
                "outgoing Genesis recovery migration does not reconcile token balances and reserves")
        require(list(event_words(receipt, self.diamond, MIGRATED_EVENT, [successor], 1)) == [[amount]]
                and list(event_words(receipt, successor, RECEIVED_EVENT, [self.diamond], 1)) == [[amount]],
                "Genesis migration receipt does not identify both distributors and the same amount")
        require(self.read(DISTRIBUTOR, target=self.receiver).lower() == successor.lower()
                == self.read(CONSUMER, target=self.registry).lower() and self.read(READY, target=successor)
                and not self.read(INTEGRATION_READY) and not self.read(READY),
                "Genesis recovery successor did not assume both roles")
        self.check_reserves()


def run_genesis(run):
    genesis = GenesisLifecycle(run)
    genesis.initialize()
    genesis.fund_purchase()
    predecessor = genesis.new_distributor()
    genesis.activate_interim(predecessor)
    genesis.buy("genesis-first-purchase")
    quote = genesis.open_credit("genesis-first-credit", run.alice)
    genesis.recover("genesis-predecessor-recovery", quote, run.alice)
    inherited = quote[3]
    require(genesis.num(PENDING_RECOVERY, target=predecessor) == inherited
            and genesis.balance(genesis.statics, predecessor) >= inherited,
            "actual vault recovery did not produce a funded predecessor liability")
    genesis.receive_recovery(predecessor, inherited)
    genesis.buy("genesis-repurchase")
    genesis.register(inherited)
    position, multiplier = genesis.stake_and_activate()
    genesis.accrue_fees("genesis-accrue")
    genesis.token_claim()
    genesis.treasury_claim("genesis-claim-treasury")
    genesis.transfer_and_claim(position, multiplier)
    amount = genesis.recover_linked(position)
    successor = genesis.new_distributor()
    genesis.migrate_recovery(successor, amount)
    save(run.root / "genesis-lifecycle.json", dict(deployments=genesis.deployments, tokenId=TOKEN_ID,
         positionId=position, receivedRecovery=inherited, migratedRecovery=amount))
