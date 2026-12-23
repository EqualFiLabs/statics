# Shared basket conversion

One immutable `StaticsBasketConversionHook` serves registered basket/quote
PoolIds. One zap and one typed router use the same fixed-bundle execution
library. Existing General and Basket AMM hooks remain separate.

Conversion buys exact BasketToken output and sells exact BasketToken input.
It uses real constituent swaps and the existing Diamond mint/redemption paths.
There is no oracle, NAV calculation, LP inventory, rebalance, or additional outer
conversion charge. The basket's governed mint and redemption split applies
to each constituent fee, with the holder share funding mature wallet balances and the remainder funding
Treasury. Treasury receives the full fee when no shares are eligible or the
constituent is reward restricted. Ordinary
underlying and secondary swaps charge their own pool fees.

## Identity and authorization

The existing basket-market registry holds each permanent PoolKey, basket ID,
quote and lifecycle. An appended conversion flag defaults false for all existing
AMM records. AMM resolution excludes conversion entries: they receive no range
gauge, managed POL, or AMM fee administration. Existing swap quarantine controls
accept conversion identities. A decommissioned identity cannot be registered again.

The conversion facet's constructor binds the shared hook, zap, router and
PoolManager. Registration follows the existing pool-creation fee; zero makes
creation owner-only. The Diamond registers and initializes the deterministic
zero-fee, tick-spacing-one PoolKey. External initialization and liquidity
addition revert. Its initialization price is a PoolManager placeholder, not
a basket valuation or quote.

Registration requires an active finalized basket and non-basket ERC-20
constituents/quote. WETH is supported; native ETH, nested baskets and basket
quote/intermediate currencies are excluded. Phase 2 requires conversion support. Governance registers a reviewed USDG conversion
market after finalizing each initial unseeded basket.

## Settlement

Underlying swaps run within one PoolManager unlock. Required assets go directly
from PoolManager to Diamond custody. The shared Diamond guard protects requoting,
exact fresh-arrival checks, per-basket reservation and the existing retained
principal mint. Donations and old adapter inventory cannot substitute for arrival.
A consumed callback commitment binds PoolId, basket, shares, receiver and amounts.

Sells burn real shares and redeem real available backing. Wallet hook sells
explicitly prefund through the supported router and normal Diamond allowance;
the Diamond authorizes exactly that PoolManager inbound transfer. The hook uses
existing receiver/amount-bound claims and directional settlement budgets.
Zap wallet sells additionally require the zap's explicit distributor approval
and an ordinary allowance. Distributor approval does not grant mint capability.

Conversions can sell spendable wallet shares. Existing credit locks apply to
zap pulls and typed-router prefunding. Insufficient physical backing reverts
atomically.
Impairment, quarantine, decommissioning and existing action pauses remain
effective. Impaired exits use explicit `redeemImpaired`, with existing forfeiture.

## Routing and integration

Caller routes are primary. Each constituent has a quote-to-constituent V4 path
of at most four hops, with typed PoolKeys and per-hop hook data. Sells traverse
the path backwards. Zero-hop quote constituents are valid. Validation rejects
cycles, native/basket intermediates, mismatched keys, and every pool using the
conversion hook. Every swap must fill exactly; deadline, constituent bounds and
aggregate bounds remain caller-controlled.

The zap request and conversion hook data use the tuple
`(uint256 deadline, uint256 limit, bytes routeLimits, bytes32 expectedPresetHash, BasketConversionRoute[] routes)`.
Encode one quote-denominated bound per constituent in basket order using the
[packed basket amount format](../integration.md#packed-basket-amounts). A buy
sets maximum quote input for each leg and for the aggregate. A sell sets
minimum quote output for each leg and for the aggregate.

The Diamond owner sets optional presets on the shared hook by PoolId and
direction. Read `preset(poolId, buying)`, review the paths, and send their
`keccak256(abi.encode(paths))` as `expectedPresetHash` with an empty `routes`
array. This is the hash emitted by `BasketConversionPresetSet`. The hook and
zap verify it against that pool's current directional preset and execute the
resolved paths. A missing, cleared, or changed preset reverts. For explicit
routing, set `expectedPresetHash` to zero and send the full path vector.

For 16 one-hop routes with limits of 100,000,000 raw quote units, the zap buy
calldata uses 8,644 bytes with explicit paths and 452 bytes with a committed
preset. The previous array-limit request used 9,060 and 868 bytes respectively.

The typed router executes one to four same-basket/quote swap steps and requires
the selected conversion market to appear. It can atomically mint then sell to
an ordinary AMM, or buy there then redeem. Final wallet spending and minimum
quote/basket receipts are bounded. Profitable self-funded cycles use zero
prefunding, zero maximum quote input and positive minimum quote output.
No arbitrary target calls or canonical-arbitrage validation exceptions are added.

Ordinary launch and secondary AMMs retain gauges, bribes, and wallet credit
composition. The atomic borrow-to-gauge helper is a separate feature.

## Release

Install the Phase 2 facet bundle and its conversion facet in one governed cut.
The canonical selector plan includes the conversion facet and initialization
registers its interface. The updated AMM
resolver is inlined into its importing facets; an already installed older
Phase 2 bundle must receive those candidate facet replacements before conversion
registration. Installing only the new facet against an old bundle is insufficient.
Preserve the original Phase 2 fixtures and execute its existing qualification gate.

Deploy and fully verify the hook, zap, router and bound facet with solc 0.8.33,
Cancun, optimizer 200, no IR and IPFS metadata. Freeze and reproduce exact source,
creation/runtime bytes, constructor arguments, permission bits and selectors.
Prepare the combined Diamond cut for owner execution. For each initial basket,
prepare the token and obtain full-match verification. Finalize with zero seed
and POL disabled, register the USDG market, and approve the zap for that basket.
The combined initializer sets basket creation and shared pool registration fees
to zero for owner-only creation and registration.
Verify routing, per-basket authorization and a USDG buy and sell before listing.
No deployment or owner transaction is implied by local qualification.

Qualify fresh pinned Robinhood fork execution and mined conversion transactions,
including 2/3/4/7/16 constituents and eligible reward histories. Receipt gas must
retain 10% headroom below the 16,777,216 target transaction cap. Bounds apply to
the tested liquidity, routes and histories; arbitrary token behavior, liquidity
depth or gauge-boundary density does not have a universal gas guarantee.

## Local qualification and release

Run the local conversion tests and real-PoolManager invariant normally. Fork work
loads the canonical private RPC environment in the same shell. Then run
`scripts/basket-conversion/run-fork.py`; it checks chain ID, block number and block
hash before executing the maintained Robinhood strategy suite.

`scripts/basket-conversion/execution.py` exports production-contract fixtures and
mines user transactions exclusively on fresh loopback Anvil instances. Its full
matrix covers 2, 3, 4, 7 and 16 constituents; hook/zap buys and sells; both AMM
arbitrage directions; first and repeated execution after 0, 1 and 26 hours. The
four-asset fixture includes USDG as a zero-hop constituent. Other constituents use
the real pinned USDG markets. Secondary basket AMM mispricing is constructed in
the fixture, with recorded liquidity; it is not a claim of live arbitrage profit.
Each trade targets 100 USDG of basket shares at the initial conversion quote.
Arbitrage fixtures use 1e15 full-range secondary liquidity plus a 1e13 gauge leg.
Exports record each underlying PoolId and its active liquidity at preparation.
Repeated trades use the resulting pool state without restoring its price.

The additional `execution.py --counts 16 --modes buy sell --route-hops 4` gate
measures hook/zap buys and sells, first and repeated, after 26 hours of reward
history. Each constituent route uses one pinned real hop followed by three
locally funded ERC-20 bridge hops with distinct bridge tokens. This is a bounded
maximum-depth execution fixture, not evidence of four-hop live-market liquidity.

`scripts/basket-conversion/upgrade.py` starts from the original Phase 1 Diamond
fixture upgraded to Phase 2 on the same pin. It mines the conversion batch through
the actual Safe with ordinary owner hash approvals and delegatecall batching,
then creates a conversion market and exercises zap buying, router buying,
wallet-prefunded selling and conversion/AMM arbitrage. Late spend, sell-output
and profit-bound failures require exact errors, mined receipts and call traces,
unchanged custody, backing, allowances, rewards and pool state, then successful
retries. One underlying route uses a V2 General pool. Funding its fees
must preserve the generation-time reward index.

`scripts/basket-conversion/release.py <new-isolated-directory>` runs the original
Phase 2 freeze, bytecode reproduction and Cast/Anvil rehearsal unchanged, then
adds the conversion upgrade, strategy and receipt gates. The conversion extension
has 51 facets and 359 selectors (50/353 before extension). Every qualified user
transaction must consume less than 90% of 16,777,216 gas. The gate checks actual
receipt status, gas, transaction and call-trace binding; exact shared hook identity;
constructor/immutable values and CREATE2 permission bits; metadata and reproduced
creation/runtime bytecode. Evidence is candidate-specific; prototype results do
not satisfy this gate.

Use `DeployStaticsBasketConversion` to deploy the shared hook, zap, router and
constructor-bound facet only. It does not cut the Diamond or approve distributors.
Use `PrepareStaticsPublicHookUpgrade.buildCombined` for deployment from Phase 1.
`PrepareStaticsBasketConversionUpgrade.buildSafeJson` remains a migration helper
for an earlier basket-only state. It adds conversion selectors and replaces any
overlapping selectors still running older facets. Governance approves the zap
separately for each finalized basket. Existing General routes keep their V1 keys.
New General pools use V2 after the combined upgrade.
