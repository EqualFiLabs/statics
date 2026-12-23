"""Open, trade, hand over and retire a venue through the upgraded Diamond."""

from execution_evidence import require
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
    "venue-recipient", "venue-creator-propose", "venue-creator-accept", "venue-terms",
    "venue-replacement-create", "venue-replacement-halt", "venue-controller-replace",
    "venue-replacement-permissions", "venue-replacement-activate", "venue-swap-after", "venue-halt",
    "venue-lp-unwind", "venue-retire", "venue-lp-claim-currency0", "venue-lp-claim-currency1",
    "venue-creator-claim",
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
        self.assets = tuple(sorted((run.statics, run.weth), key=lambda address: int(address, 16)))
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

    def creator_credit(self):
        return int(self.view("creatorRevenue(bytes32,address)(uint256)", self.pool, self.run.weth))

    def total_credit(self):
        return int(self.view("totalCreatorRevenue(address)(uint256)", self.run.weth))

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
        self.run.govern("venue-create", f"createPermissionedPool({PARAMS},bytes)", params,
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
        self.send(label, controller, operator, "setPermissions(bytes32,address[],uint256[])",
                  self.pool, [self.lp, self.trader], [2, 1])
        require([int(self.run.scalar(controller, "permissions(bytes32,address)(uint256)", self.pool, wallet))
                 for wallet in (self.lp, self.trader)] == [2, 1], "venue permissions did not take effect")

    def status(self, controller, operator, halted, label):
        self.send(label, controller, operator, "setPoolStatus(bytes32,uint8)", self.pool, int(halted))
        require(int(self.run.scalar(controller, "poolStatus(bytes32)(uint8)", self.pool)) == int(halted),
                "venue controller status did not take effect")

    def permit(self, asset, spender, payer, amount):
        self.run.approve(asset, self.permit2, sender=payer, amount=amount)
        self.send(None, self.permit2, payer, "approve(address,address,uint160,uint48)",
                  asset, spender, amount, self.deadline)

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

    def swap(self, label, terms):
        run, input_token, output_token = self.run, self.run.statics, self.run.weth
        zero_for_one = self.assets[0].lower() == input_token.lower()
        balances = [self.balance(token, self.trader) for token in (input_token, output_token)]
        market = self.view(MARKET, self.pool)
        credit, total = self.creator_credit(), self.total_credit()
        receipt = self.send(label, self.router, self.trader, SWAP,
                            (self.key, zero_for_one, SWAP_SIZE, 1, "0x"), self.deadline)
        gross, fee, creator_fee, *_ = _event(receipt, self.hook, VENUE_FEE, [self.pool, output_token], 6)
        require(fee == (gross * terms[0] + 9999) // 10000 and creator_fee > 0,
                "venue receipt fee does not match the active terms")
        require([self.balance(input_token, self.trader) - balances[0],
                 self.balance(output_token, self.trader) - balances[1]] == [-SWAP_SIZE, gross - fee],
                "venue trader wallet deltas disagree with execution")
        require(self.creator_credit() == credit + creator_fee and self.total_credit() == total + creator_fee,
                "venue fee did not accrue exact creator liability")
        after = self.view(MARKET, self.pool)
        flags = 4 | int(zero_for_one)
        deltas = [SWAP_SIZE, gross] if zero_for_one else [gross, SWAP_SIZE]
        fee_deltas = [0, fee] if zero_for_one else [fee, 0]
        amount0, amount1 = (-SWAP_SIZE, gross) if zero_for_one else (gross, -SWAP_SIZE)
        packed = ((amount0 << 128) | (amount1 & (2**128 - 1))) % 2**256
        tick = int(run.call(run.state_view, "getSlot0(bytes32)(uint160,int24,uint24,uint24)", self.pool)[1])
        tape = _event(receipt, self.diamond, MARKET_SWAP, [self.pool, hex(after[8])], 5)
        require([after[i] - market[i] for i in (0, 1, 4, 5, 6)] == [*deltas, *fee_deltas, 1]
                and after[8] - market[8] == 1 + after[7] - market[7]
                and tape == [packed, fee_deltas[0] | (fee_deltas[1] << 128), tick % 2**256, 3000, flags]
                and after[11:] == (tick, 3000, flags, 0),
                "canonical venue market state and execution receipt disagree")

    def handover(self, controller):
        configuration = "poolCreatorConfiguration(bytes32)(address,address,address)"

        def check_configuration(creator, pending, recipient):
            require(_tuples(self.run.call(self.diamond, configuration, self.pool))
                    == _tuples((creator, pending, recipient)), "venue creator configuration mismatch")

        credit = (self.creator_credit(), self.total_credit())
        self.send("recipient", self.diamond, self.creator,
                  "setCreatorRevenueRecipient(bytes32,address)", self.pool, self.trader)
        check_configuration(self.creator, ZERO, self.trader)
        self.send("creator-propose", self.diamond, self.creator,
                  "proposePoolCreator(bytes32,address)", self.pool, self.successor)
        check_configuration(self.creator, self.successor, self.trader)
        self.send("creator-accept", self.diamond, self.successor, "acceptPoolCreator(bytes32)", self.pool)
        check_configuration(self.successor, ZERO, self.successor)
        self.check(self.successor, controller, 2, INITIAL_TERMS)
        self.check_position()
        require((self.creator_credit(), self.total_credit()) == credit, "venue creator liability changed on handover")

        args = (self.pool, UPDATED_TERMS, 2, self.deadline, self.agreement)
        digest = self.view("permissionedTermsDigest" + TERMS + "(bytes32)", *args)
        self.run.govern("venue-terms", "applyPermissionedPoolTerms" + TERMS[:-1] + ",bytes)",
                        *args, _wallet("sign", 11, "--no-hash", digest))
        self.check(self.successor, controller, 3, UPDATED_TERMS)

        replacement = self.create_controller(self.successor, "replacement-create")
        self.status(replacement, self.successor, True, "replacement-halt")
        args = (self.pool, controller, replacement, 3, self.deadline, self.agreement)
        digest = self.view("permissionedControllerReplacementDigest" + REPLACE + "(bytes32)", *args)
        self.run.govern("venue-controller-replace", "replacePermissionedPoolController" + REPLACE[:-1] + ",bytes)",
                        *args, _wallet("sign", 11, "--no-hash", digest))
        self.check(self.successor, replacement, 4, UPDATED_TERMS)
        self.permissions(replacement, self.successor, "replacement-permissions")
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
        self.check(self.successor, controller, 4, UPDATED_TERMS, retired=True)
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
        credit, total = self.creator_credit(), self.total_credit()
        before = self.balance(self.run.weth, self.successor)
        self.send("creator-claim", self.diamond, self.trader, "claimCreatorRevenue(bytes32,address,address,uint256)",
                  self.pool, self.run.weth, self.successor, credit)
        require(credit > 0 and self.balance(self.run.weth, self.successor) - before == credit
                and self.creator_credit() == 0 and self.total_credit() == total - credit,
                "retired venue creator claim did not settle the successor's exact credit")


def exercise(run):
    venue = Venue(run)
    controller = venue.open()
    venue.permissions(controller, venue.creator, "permissions")
    venue.mint()
    # Alice funds the distinct trading actor through a regular ERC-20 transfer.
    funding = 2 * SWAP_SIZE
    venue.send(None, run.statics, venue.lp, "transfer(address,uint256)", venue.trader, funding)
    venue.permit(run.statics, venue.router, venue.trader, funding)
    venue.swap("swap-before", INITIAL_TERMS)
    replacement = venue.handover(controller)
    venue.swap("swap-after", UPDATED_TERMS)
    venue.exit(replacement)
