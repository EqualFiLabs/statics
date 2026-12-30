"""Open, trade, hand over and retire a venue through the upgraded Diamond."""

from execution_evidence import require
from lifecycle_outcomes import (
    ACCEPT_CREATOR, CREATE_VENUE, REPLACE_CONTROLLER, SET_RECIPIENT, SET_TRUST, TERMS as APPLY_TERMS, reject,
)
from phase_two_runtime import KEY, Q96, ZERO, abi, command, data, event_words, keccak

VENUE_FACTORY = "0x814a20bf22D50A622545945ac21e2A8218276873"
VENUE_FACTORY_HASH = "0x4307827181085e2a14036b3a7e04babd25e977e96b0364eb5c8a293530ab4d9d"
ANVIL_MNEMONIC = "test test test test test test test test test test test junk"
ECONOMICS = "(uint16,uint8,(uint16,uint16,uint16,uint16))"
PARAMS = f"(address,address,uint24,int24,uint160,address,address,{ECONOMICS},uint256,uint256,bytes32)"
QUOTE = f"quotePermissionedPool({PARAMS})(({KEY},bytes32,uint160,bytes32))"
VENUE = f"permissionedPool(bytes32)((bytes32,{KEY},address,address,bool,uint256,{ECONOMICS}))"
TERMS = f"(bytes32,{ECONOMICS},uint256,uint256,bytes32)"
REPLACE = "(bytes32,address,address,uint256,uint256,bytes32)"
MARKET = "canonicalMarketState(bytes32)((uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256,uint256,int256,uint40,int24,uint24,uint8,uint8))"
TREASURY = "treasuryAccrued(address)(uint256)"
FUNDED = "fundedGlobalRewards(address)(uint256)"
REWARD_BOOK = "rewardAsset(address)((uint256,uint256,uint256,uint256,uint256,uint256,uint256))"
NORMALIZED = "PermissionedRewardsNormalized(bytes32,address,address,uint256,uint256)"
VENUE_FEE = "PermissionedVenueFeeCharged(bytes32,address,uint256,uint256,uint256,uint256,uint256,uint256)"
MARKET_SWAP = "MarketSwapRecorded(bytes32,uint256,int256,uint256,int24,uint24,uint8)"
SWAP = f"swapExactInputSingle(({KEY},bool,uint128,uint128,bytes),uint256)"
BALANCE = "balanceOf(address)(uint256)"
OWNER = "ownerOf(uint256)(address)"
SWAP_SIZE = 10**17
LP_SIZE = 2 * 10**18
INITIAL_TERMS = (50, 0, (8000, 1000, 1000, 0))
UPDATED_TERMS = (60, 0, (8000, 1000, 1000, 0))
PERMISSIONED = (
    "venue-controller-create", "venue-creation-nonce-invalidate", "venue-create",
    "venue-configuration-nonce-invalidate", "venue-permissions", "venue-lp-mint", "venue-swap-before",
    "venue-recipient", "venue-creator-propose", "venue-creator-accept",
    "venue-replacement-create", "venue-replacement-halt", "venue-terms", "venue-controller-replace",
    "venue-replacement-permissions", "venue-replacement-activate", "venue-swap-after",
    "venue-reward-checkpoint", "venue-swap-normalized", "venue-halt",
    "venue-lp-unwind", "venue-retire", "venue-lp-claim-currency0", "venue-lp-claim-currency1",
    "venue-staker-claim", "venue-creator-claim-currency0", "venue-treasury-claim-currency0",
    "venue-creator-claim-currency1", "venue-treasury-claim-currency1",
)


def _wallet(action, index, *args):
    return command("cast", "wallet", action, *args, "--mnemonic", ANVIL_MNEMONIC,
                   "--mnemonic-index", str(index))


def _hash(payload):
    return "0x" + keccak(payload).hex()


def _encode(signature, *args):
    return command("cast", "abi-encode", signature, *map(abi, args))


def _tuples(value):
    if isinstance(value, (list, tuple)):
        return tuple(map(_tuples, value))
    if isinstance(value, str):
        return int(value) if value.removeprefix("-").isdecimal() else value.lower()
    return value


def _event(receipt, emitter, signature, indexed, count):
    matches = list(event_words(receipt, emitter, signature, indexed, count))
    require(len(matches) == 1, f"expected one {signature} for {indexed}")
    return matches[0]


class Venue:
    def __init__(self, run):
        self.run = run
        self.diamond, self.lp, self.trader = run.diamond, run.alice, run.bob
        self.creator, self.successor = (_wallet("address", index) for index in (10, 11))
        self.hook, self.router, self.posm, _, installed = run.call(
            self.diamond, "permissionedLiquidityIntegration()(address,address,address,address,bool)")
        require(installed and all(run.code(address) != "0x"
                                  for address in (self.hook, self.router, self.posm)),
                "permissioned integration is unavailable")
        require(_hash(bytes.fromhex(run.code(VENUE_FACTORY)[2:])) == VENUE_FACTORY_HASH,
                "unexpected deployed venue factory runtime")
        self.permit2 = run.scalar(self.router, "permit2()(address)")
        self.claims = run.scalar(self.posm, "positionClaims()(address)")
        require(self.permit2.lower() == run.scalar(self.posm, "permit2()(address)").lower()
                and run.code(self.claims) != "0x"
                and run.scalar(self.claims, "positionManager()(address)").lower() == self.posm.lower(),
                "permissioned periphery bindings disagree")
        for contract in (self.router, self.posm, self.claims):
            require(run.scalar(contract, "poolManager()(address)").lower() == run.pool_manager.lower()
                    and run.scalar(contract, "permissionedHook()(address)").lower() == self.hook.lower(),
                    "permissioned periphery points to the wrong PoolManager or hook")
        require(all(run.scalar(self.hook, "trustedPeriphery(address)(bool)", address) is True
                    for address in (self.router, self.posm)), "permissioned router or PositionManager is untrusted")
        self.assets = tuple(sorted((run.statics, run.weth), key=lambda address: int(address, 16)))
        self.updated_terms = (UPDATED_TERMS[0], 1 << self.assets.index(run.statics), UPDATED_TERMS[2])
        require(not any(self.view("rewardRestricted(address)(bool)", asset) for asset in self.assets),
                "venue rehearsal requires unrestricted protocol reward assets")
        self.key = (*self.assets, 3000, 60, self.hook)
        self.pool = run.pool_id(self.key)
        self.deadline = run.deadline()
        self.agreement = _hash(b"Phase 2 permissioned venue rehearsal")
        self.token_id = None

    def send(self, action, target, sender, signature, *args):
        return self.run.send("venue-" + action if action else None, target, data(signature, *args), sender=sender)

    def view(self, signature, *args):
        return _tuples(self.run.scalar(self.diamond, signature, *args))

    def balance(self, token, wallet):
        return int(self.run.scalar(token, BALANCE, wallet))

    def creator_credit(self, asset):
        return self.view("creatorRevenue(bytes32,address)(uint256)", self.pool, asset)

    def total_credit(self, asset):
        return self.view("totalCreatorRevenue(address)(uint256)", asset)

    def pending_weth(self):
        return self.view("pendingRewards(uint256,address[])(uint256[])", self.run.legacy_position, [self.run.weth])[0]

    def check(self, creator, controller, nonce, economics, retired=False):
        expected = (self.pool, self.key, creator, controller, retired, nonce, economics)
        require(self.view(VENUE, self.pool) == _tuples(expected),
                "permissioned venue state differs from the expected controller, creator, nonce or economics")

    def create_controller(self, owner, label):
        receipt = self.send(label, VENUE_FACTORY, owner, "createController()")
        topic = _hash(b"VenueControllerCreated(address,address)")
        owner_topic = "0x" + owner[2:].lower().zfill(64)
        matches = [entry for entry in receipt["logs"]
                   if entry["address"].lower() == VENUE_FACTORY.lower()
                   and len(entry["topics"]) == 3
                   and [part.lower() for part in entry["topics"][:2]] == [topic, owner_topic]]
        require(len(matches) == 1, "venue factory must emit one controller for its caller")
        controller = "0x" + matches[0]["topics"][2][-40:]
        require(self.run.scalar(controller, "operator()(address)").lower() == owner.lower(),
                "factory created a controller with the wrong operator")
        return controller

    def open(self):
        controller = self.create_controller(self.creator, "controller-create")
        nonce_status = "isPermissionedAuthorizationNonceUsed(address,uint256)(bool)"
        require(self.view(nonce_status, self.creator, 1) is False
                and self.view(nonce_status, self.creator, 2) is False, "venue creation nonce already used")
        self.send("creation-nonce-invalidate", self.diamond, self.creator,
                  "invalidatePermissionedAuthorizationNonce(uint256)", 2)
        require(self.view(nonce_status, self.creator, 2) is True, "venue creation nonce was not invalidated")
        params = (*self.assets, 3000, 60, Q96, self.creator, controller, INITIAL_TERMS, 1,
                  self.deadline, self.agreement)
        key, pool, price, digest = self.view(QUOTE, params)
        require(_tuples(key) == _tuples(self.key) and pool.lower() == self.pool.lower() and price == Q96,
                "venue quote does not bind the expected pool and price")
        revoked = (*params[:-3], 2, self.deadline, self.agreement)
        revoked_digest = self.view(QUOTE, revoked)[3]

        def authorization_state():
            return {
                "nonce": self.view(nonce_status, self.creator, 2),
                "freshNonce": self.view(nonce_status, self.creator, 1),
                "registered": self.view("isPermissionedPool(bytes32)(bool)", self.pool),
                "slot": self.run.call(self.run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)",
                                      self.pool),
            }

        reject(self.run, "policy-venue-creation-nonce-denied",
               (revoked, _wallet("sign", 10, "--no-hash", revoked_digest)), (self.creator, 2), authorization_state)
        self.run.govern("venue-create", CREATE_VENUE, params,
                        _wallet("sign", 10, "--no-hash", digest))
        require(self.view("isPermissionedPool(bytes32)(bool)", self.pool) is True
                and self.view(nonce_status, self.creator, 1) is True,
                "Safe creation did not register the venue and consume the authorization")
        self.check(self.creator, controller, 0, INITIAL_TERMS)
        self.send("configuration-nonce-invalidate", self.diamond, self.creator,
                  "invalidatePermissionedConfigurationNonce(bytes32,uint256)", self.pool, 0)
        self.check(self.creator, controller, 1, INITIAL_TERMS)
        return controller

    def permissions(self, controller, operator, label):
        def flags():
            return [int(self.run.scalar(controller, "permissions(bytes32,address)(uint256)", self.pool, wallet))
                    for wallet in (self.lp, self.trader)]

        require(flags() == [0, 0], "new venue controller already grants permissions")
        self.send(label, controller, operator, "setPermissions(bytes32,address[],uint256[])",
                  self.pool, [self.lp, self.trader], [2, 1])
        require(flags() == [2, 1], "venue permissions did not take effect")

    def status(self, controller, operator, halted, label):
        self.send(label, controller, operator, "setPoolStatus(bytes32,uint8)", self.pool, int(halted))
        require(int(self.run.scalar(controller, "poolStatus(bytes32)(uint8)", self.pool)) == int(halted),
                "venue controller status did not take effect")

    def permit(self, asset, spender, payer, amount):
        self.run.approve_permit2(asset, self.permit2, spender, payer=payer,
                                 amount=amount, expiry=self.deadline)

    def mint(self):
        cap = 3 * 10**18
        for asset in self.assets:
            self.permit(asset, self.posm, self.lp, cap)
        self.token_id = int(self.run.scalar(self.posm, "nextTokenId()(uint256)"))
        mint = _encode(f"f({KEY},int24,int24,uint256,uint128,uint128,address,bytes)", self.key,
                       -887220, 887220, LP_SIZE, cap, cap, self.lp, "0x")
        settle = _encode("f(address,address)", *self.assets)
        plan = _encode("f(bytes,bytes[])", "0x020d", [mint, settle])
        before = [self.balance(token, self.lp) for token in self.assets]
        self.send("lp-mint", self.posm, self.lp, "modifyLiquidities(bytes,uint256)", plan, self.deadline)
        self.check_position()
        require(all(0 < start - self.balance(token, self.lp) <= cap for start, token in zip(before, self.assets)),
                "venue liquidity did not settle both currencies from the LP")

    def check_position(self):
        require(self.run.scalar(self.posm, OWNER, self.token_id).lower() == self.lp.lower()
                and int(self.run.scalar(self.posm, "getPositionLiquidity(uint256)(uint128)", self.token_id)) == LP_SIZE,
                "venue LP ownership or liquidity drift")

    def market_checkpoint(self):
        head = self.run.rpc("eth_getBlockByNumber", ["latest", False])
        market = tuple(map(int, self.view(MARKET, self.pool)))
        require(self.run.rpc("eth_getBlockByNumber", ["latest", False])["hash"] == head["hash"],
                "venue market view crossed a block boundary")

        sequence, cumulative, last_timestamp, tick = market[8:12]
        # MarketTape projects the last recorded tick to the view's block time.
        # Compare the recorded integral so a mined revert can advance time only.
        elapsed = max(0, int(head["timestamp"], 16) - last_timestamp) if sequence else 0
        return (*market[:9], cumulative - tick * elapsed, *market[10:])

    def reject_swap(self, label, error_args, *, trader=None):
        trader = trader or self.trader
        run = self.run
        index = self.assets.index(run.statics)

        def state():
            return {
                "market": self.market_checkpoint(),
                "slot": run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", self.pool),
                "liquidity": run.scalar(run.state_view, "getLiquidity(bytes32)(uint128)", self.pool),
                "wallet": tuple(self.balance(asset, trader) for asset in self.assets),
                "fees": tuple((self.creator_credit(asset), self.total_credit(asset), self.view(TREASURY, asset))
                              for asset in self.assets),
                "permit": run.call(self.permit2, "allowance(address,address,address)(uint160,uint48,uint48)",
                                   trader, run.statics, self.router),
                "venue": self.view(VENUE, self.pool),
            }

        reject(run, label, ((self.key, index == 0, SWAP_SIZE, 1, "0x"), self.deadline), error_args, state,
               target=self.router, sender=trader, hook=self.hook)

    def check_router_permissions(self):
        run = self.run
        run.govern(None, SET_TRUST, self.router, False)
        self.reject_swap("policy-venue-untrusted-router-denied", (self.router,))
        run.govern(None, SET_TRUST, self.router, True)
        # The LP can mint into this venue with its liquidity-only permission.
        # Give it the same router allowance as the trader to isolate the swap permission.
        self.permit(run.statics, self.router, self.lp, SWAP_SIZE)
        self.reject_swap("policy-venue-unpermissioned-trader-denied", (self.pool, self.lp, 1), trader=self.lp)

    def swap(self, label, terms, input_token):
        index = self.assets.index(input_token)
        output_token = self.assets[1 - index]
        balances = [self.balance(token, self.trader) for token in (input_token, output_token)]
        market = self.view(MARKET, self.pool)
        credit, total = self.creator_credit(output_token), self.total_credit(output_token)
        treasury = self.view(TREASURY, output_token)
        receipt = self.send(label, self.router, self.trader, SWAP,
                            (self.key, index == 0, SWAP_SIZE, 1, "0x"), self.deadline)
        gross, fee, creator_fee, treasury_fee, staker_fee, basket_fee = _event(
            receipt, self.hook, VENUE_FEE, [self.pool, output_token], 6)
        creator_share, _, staker_share, _ = terms[2]
        staker_portion = fee * staker_share // 10000
        restricted = bool(terms[1] & (1 << (1 - index)))
        require(fee == (gross * terms[0] + 9999) // 10000
                and creator_fee == fee * creator_share // 10000 > 0
                and treasury_fee == fee - creator_fee - staker_portion
                and staker_fee == (0 if restricted else staker_portion) and basket_fee == 0,
                "venue receipt allocation does not match the active terms")
        require([self.balance(input_token, self.trader) - balances[0],
                 self.balance(output_token, self.trader) - balances[1]] == [-SWAP_SIZE, gross - fee],
                "venue trader wallet deltas disagree with execution")
        require(self.creator_credit(output_token) == credit + creator_fee
                and self.total_credit(output_token) == total + creator_fee
                and self.view(TREASURY, output_token) == treasury + treasury_fee,
                "venue fee allocation did not reach the exact creator and treasury liabilities")
        internal = None
        if restricted:
            amount_in, amount_out = _event(receipt, self.hook, NORMALIZED, [self.pool, output_token, input_token], 2)
            require(amount_in == staker_portion and amount_out > 0, "normalization changed the staker share")
            internal = (amount_in, amount_out)

        self.check_market(receipt, market, index, gross, fee, internal)
        return internal[1] if internal else 0

    def check_market(self, receipt, before, index, gross, fee, internal):
        after = self.view(MARKET, self.pool)
        tick = int(self.run.call(self.run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", self.pool)[1])
        external_volumes = (SWAP_SIZE, gross) if index == 0 else (gross, SWAP_SIZE)
        fees = (0, fee) if index == 0 else (fee, 0)
        counts = (1, int(internal is not None), 1 + int(internal is not None))
        internal_volumes = (0, 0)
        flags = 4 | int(index == 0)
        if internal:
            amount_in, amount_out = internal
            internal_volumes = (amount_out, amount_in) if index == 0 else (amount_in, amount_out)
            self.check_market_record(receipt, before[8] + 1, 1 - index, *internal, 0, tick, 12 | int(index == 1))
        self.check_market_record(receipt, before[8] + counts[2], index, SWAP_SIZE, gross, fees[0] | (fees[1] << 128),
                                 tick, flags)
        topic = _hash(MARKET_SWAP.encode())
        sequences = [int(entry["topics"][2], 16) for entry in receipt["logs"]
                     if entry["address"].lower() == self.diamond.lower()
                     and [part.lower() for part in entry["topics"][:2]] == [topic, self.pool.lower()]]
        require(sequences == list(range(before[8] + 1, before[8] + counts[2] + 1))
                and tuple(new - old for new, old in zip(after[:9], before[:9]))
                == (*external_volumes, *internal_volumes, *fees, *counts)
                and after[11:] == (tick, 3000, flags, 0), "canonical venue market state and execution receipt disagree")

    def check_market_record(self, receipt, sequence, index, amount_in, amount_out, fees, tick, flags):
        amount0, amount1 = (-amount_in, amount_out) if index == 0 else (amount_out, -amount_in)
        packed = ((amount0 << 128) | (amount1 & (2**128 - 1))) % 2**256
        require(_event(receipt, self.diamond, MARKET_SWAP, [self.pool, hex(sequence)], 5)
                == [packed, fees, tick % 2**256, 3000, flags], "venue market record has incorrect execution amounts")

    def normalize_reward(self):
        weth = self.run.weth
        self.permit(weth, self.router, self.trader, SWAP_SIZE)
        self.send("reward-checkpoint", self.diamond, self.trader, "checkpointRewardAssets(address[])", [weth])
        funded, indexed = self.view(FUNDED, weth), self.view(REWARD_BOOK, weth)[5]
        pending, treasury = self.pending_weth(), self.view(TREASURY, weth)
        received = self.swap("swap-normalized", self.updated_terms, weth)
        require(received > 0 and self.view(FUNDED, weth) == funded + received
                and self.view(REWARD_BOOK, weth)[5] == indexed + received
                and 0 < self.pending_weth() - pending <= received
                and self.view(TREASURY, weth) == treasury, "normalized reward is not funded and claimable as WETH")

    def handover(self, controller):
        configuration = "poolCreatorConfiguration(bytes32)(address,address,address)"

        def check_configuration(creator, pending, recipient):
            require(_tuples(self.run.call(self.diamond, configuration, self.pool))
                    == _tuples((creator, pending, recipient)), "venue creator configuration mismatch")

        def revenue():
            return tuple((self.creator_credit(asset), self.total_credit(asset)) for asset in self.assets)

        def current_terms():
            return {"venue": self.view(VENUE, self.pool),
                    "creator": self.run.call(self.diamond, configuration, self.pool),
                    "economics": self.run.scalar(self.hook, f"poolEconomics(bytes32)({ECONOMICS})", self.pool),
                    "revenue": revenue()}

        credit = revenue()
        require(credit[self.assets.index(self.run.weth)][0] > 0, "venue handover needs accrued creator credit")
        self.send("recipient", self.diamond, self.creator, SET_RECIPIENT, self.pool, self.trader)
        self.send(None, self.diamond, self.creator, "proposePoolCreator(bytes32,address)", self.pool, self.trader)
        check_configuration(self.creator, self.trader, self.trader)
        receipt = self.send("creator-cancel", self.diamond, self.creator, "proposePoolCreator(bytes32,address)",
                            self.pool, ZERO)
        require(_event(receipt, self.diamond, "PoolCreatorProposalCancelled(bytes32,address,address)",
                       [self.pool, self.creator, self.trader], 0) == [], "venue cancellation did not identify its nominee")
        check_configuration(self.creator, ZERO, self.trader)
        reject(self.run, "lifecycle-venue-cancelled-creator-denied", (self.pool,), (self.trader, ZERO), current_terms,
               target=self.diamond, sender=self.trader)
        self.check(self.creator, controller, 1, INITIAL_TERMS)
        self.send("creator-propose", self.diamond, self.creator,
                  "proposePoolCreator(bytes32,address)", self.pool, self.successor)
        check_configuration(self.creator, self.successor, self.trader)
        receipt = self.send("creator-accept", self.diamond, self.successor, ACCEPT_CREATOR, self.pool)
        check_configuration(self.successor, ZERO, self.successor)
        self.check(self.successor, controller, 2, INITIAL_TERMS)
        self.check_position()
        require(revenue() == credit, "venue creator liability changed on handover")
        require(_event(receipt, self.diamond, "PermissionedConfigurationNonceInvalidated(bytes32,uint256,uint256)",
                       [self.pool], 2) == [1, 2], "venue acceptance must invalidate one configuration nonce")

        recipient = self.lp
        reject(self.run, "lifecycle-venue-former-recipient-denied", (self.pool, recipient),
               (self.creator, self.successor), current_terms, target=self.diamond, sender=self.creator)
        receipt = self.run.send("lifecycle-venue-successor-recipient", self.diamond,
                                data(SET_RECIPIENT, self.pool, recipient), sender=self.successor)
        check_configuration(self.successor, ZERO, recipient)
        require(revenue() == credit and _event(receipt, self.diamond, "CreatorRevenueRecipientSet(bytes32,address,address)",
                [self.pool, self.successor, recipient], 0) == [], "venue recipient change altered accrued credit")

        replacement = self.create_controller(self.successor, "replacement-create")
        self.status(replacement, self.successor, True, "replacement-halt")
        stale = (self.pool, controller, replacement, 2, self.deadline, self.agreement)
        replacement_digest = "permissionedControllerReplacementDigest" + REPLACE + "(bytes32)"
        stale_signature = _wallet("sign", 11, "--no-hash", self.view(replacement_digest, *stale))

        args = (self.pool, self.updated_terms, 2, self.deadline, self.agreement)
        digest = self.view("permissionedTermsDigest" + TERMS + "(bytes32)", *args)
        authorization = _wallet("sign", 11, "--no-hash", digest)

        reject(self.run, "policy-venue-terms-former-creator-denied",
               (*args, _wallet("sign", 10, "--no-hash", digest)), (self.successor,), current_terms)
        bad_terms = (10_001, *self.updated_terms[1:])
        bad_args = (self.pool, bad_terms, *args[2:])
        bad_digest = self.view("permissionedTermsDigest" + TERMS + "(bytes32)", *bad_args)
        reject(self.run, "policy-venue-fee-over-limit",
               (*bad_args, _wallet("sign", 11, "--no-hash", bad_digest)), (), current_terms)
        self.run.govern("venue-terms", APPLY_TERMS, *args, authorization)
        self.check(self.successor, controller, 3, self.updated_terms)
        reject(self.run, "policy-venue-terms-replayed-nonce-denied",
               (*args, authorization), (self.pool, 3, 2), current_terms)

        reject(self.run, "lifecycle-venue-stale-controller-denied", (*stale, stale_signature),
               (self.pool, 3, 2), current_terms)
        args = (self.pool, controller, replacement, 3, self.deadline, self.agreement)
        digest = self.view(replacement_digest, *args)
        self.run.govern("venue-controller-replace", REPLACE_CONTROLLER, *args, _wallet("sign", 11, "--no-hash", digest))
        self.check(self.successor, replacement, 4, self.updated_terms)
        self.permissions(replacement, self.successor, "replacement-permissions")
        self.reject_swap("policy-venue-halted-swap-denied", (self.pool,))
        self.status(replacement, self.successor, False, "replacement-activate")
        return replacement

    def exit(self, controller):
        self.status(controller, self.successor, True, "halt")
        receipt = self.send("lp-unwind", self.claims, self.successor,
                            "forceUnwind(uint256,uint128,uint128,bytes)", self.token_id, 1, 1, "0x")
        _event(receipt, self.posm, "Transfer(address,address,uint256)", [self.lp, ZERO, hex(self.token_id)], 0)
        require(int(self.run.scalar(self.run.state_view, "getLiquidity(bytes32)(uint128)", self.pool)) == 0,
                "permissioned pool liquidity remained after forced unwind")
        self.run.govern("venue-retire", "decommissionPermissionedPool(bytes32)", self.pool)
        self.check(self.successor, controller, 4, self.updated_terms, retired=True)
        self.reject_swap("policy-venue-retired-swap-denied", (self.pool,))
        credit_signature = "creditOf(bytes32,address,address)(uint256)"
        for index, asset in enumerate(self.assets):
            indexed = [self.pool, self.lp, asset]
            [credit] = _event(receipt, self.claims, "PositionProceedsCredited(bytes32,address,address,uint256)", indexed, 1)
            require(credit > 0 and int(self.run.scalar(self.claims, credit_signature, *indexed)) == credit,
                    "forced unwind receipt did not create owner credit")
            before = self.balance(asset, self.lp)
            self.send(f"lp-claim-currency{index}", self.claims, self.lp, "claim(bytes32,address,address,uint256)",
                      self.pool, asset, self.lp, credit)
            require(self.balance(asset, self.lp) - before == credit
                    and int(self.run.scalar(self.claims, credit_signature, *indexed)) == 0,
                    "retired venue LP claim did not settle the exact owner credit")
        self.claim_revenue()

    def claim_revenue(self):
        weth, position = self.run.weth, self.run.legacy_position
        pending = self.pending_weth()
        before = self.balance(weth, self.lp)
        receipt = self.send("staker-claim", self.diamond, self.lp,
                            "claimRewards(uint256,address[],address,uint256[])", position, [weth], self.lp, [pending])
        require(pending > 0 and self.balance(weth, self.lp) - before == pending and self.pending_weth() == 0
                and _event(receipt, self.diamond, "RewardClaimed(uint256,address,address,uint256,uint256)",
                           [hex(position), self.lp, weth], 2) == [pending, pending],
                "legacy stake did not receive its exact claimable WETH")

        treasury = self.view("treasury()(address)")
        for index, asset in enumerate(self.assets):
            credit, total = self.creator_credit(asset), self.total_credit(asset)
            before = [self.balance(asset, account) for account in (self.lp, self.successor, self.trader)]
            receipt = self.send(f"creator-claim-currency{index}", self.diamond, self.trader,
                                "claimCreatorRevenue(bytes32,address,address,uint256)", self.pool, asset, self.lp, credit)
            after = [self.balance(asset, account) for account in (self.lp, self.successor, self.trader)]
            require(credit > 0 and [new - old for old, new in zip(before, after)] == [credit, 0, 0]
                    and self.creator_credit(asset) == 0 and self.total_credit(asset) == total - credit
                    and _event(receipt, self.diamond, "CreatorRevenueClaimed(bytes32,address,address,address,uint256,uint256)",
                               [self.pool, self.successor, asset], 3) == [int(self.lp, 16), credit, credit],
                    "retired venue creator claim did not pay the new recipient the exact credit")
            accrued, before = self.view(TREASURY, asset), self.balance(asset, treasury)
            self.send(f"treasury-claim-currency{index}", self.diamond, self.trader, "distributeTreasuryFees(address)", asset)
            require(accrued > 0 and self.balance(asset, treasury) - before == accrued and self.view(TREASURY, asset) == 0,
                    "retired venue treasury payout did not clear the aggregate accrual")


def exercise(run):
    venue = Venue(run)
    controller = venue.open()
    venue.permissions(controller, venue.creator, "permissions")
    venue.mint()
    # Alice funds the distinct trading actor through a regular ERC-20 transfer.
    funding = 3 * SWAP_SIZE
    venue.send(None, run.statics, venue.lp, "transfer(address,uint256)", venue.trader, funding)
    venue.permit(run.statics, venue.router, venue.trader, funding)
    venue.check_router_permissions()
    venue.swap("swap-before", INITIAL_TERMS, run.statics)
    replacement = venue.handover(controller)
    venue.swap("swap-after", venue.updated_terms, run.statics)
    venue.normalize_reward()
    venue.exit(replacement)
