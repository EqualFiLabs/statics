"""Static links between existing specification properties and fork witnesses."""

from hashlib import sha256
import re

from execution_evidence import require
from phase_two_pin import ROOT

# Each row gives the source, the declared rules, representative mined cases,
# and the main assumptions or coverage limits that prevent equivalence claims.
PROPERTIES = (
    ("test/formal/PhaseOneEmergencyControls.halmos.t.sol",
     ("check_guardianCannotRestoreProtocolSwaps", "check_poolQuarantineRemainsIsolatedUntilGlobalPause",
      "check_guardianStakePauseCannotSetOwnerOnlyAction"),
     ("main:policy-guardian-unpause-denied", "main:policy-quarantine-swap-denied",
      "main:policy-quarantine-swap-resumed", "main:policy-global-pause-swap-denied",
      "main:policy-global-pause-swap-resumed", "main:policy-stake-pause-denied", "main:config-stake"),
     "Two-pool production-storage harness with configured owner and guardian. "
     "Fork cases exercise representative swap and stake enforcement and restoration."),
    ("test/formal/PhaseOnePermissionedPolicy.halmos.t.sol",
     ("check_onlyGuardianOrOwnerCanAddRewardRestriction", "check_onlyOwnerCanRemoveRewardRestriction",
      "check_bothRestrictedDistributionConservesFee"),
     ("main:policy-reward-opt-in-restricted", "main:policy-reward-opt-in-restored"),
     "The release exercises reward opt-in enforcement against a configured restriction. "
     "Those receipts do not establish caller authority or conservation for every fee distribution."),
    ("test/formal/GenesisPosition.halmos.t.sol",
     ("check_linkCreatesBijectionWithoutMovingEitherOwner", "check_recoveryRemovesDirectWeightAndBoostBeforeAcknowledgement"),
     ("main:genesis-link", "main:accounting-genesis-duplicate-link", "main:genesis-recovery-caller-rejected"),
     "Bounded Genesis and PositionNFT link fixture. Fork checks a real link and its duplicate, "
     "and exercises recovery caller authority separately from the weight removal property."),
    ("test/formal/GenesisLaunchDistributor.halmos.t.sol",
     ("check_transferAssignsPreCheckpointRewardsToPreviousOwner", "check_batchClaimConservesBothRewardAssets"),
     ("main:genesis-claim-owner", "main:accounting-genesis-previous-owner",
      "main:genesis-claim-token-batch", "main:accounting-genesis-paid-replay"),
     "The harness uses bounded reward amounts and an initialized distributor. "
     "The mined transfer history and batch payout sample specific holders and rewards."),
    ("test/formal/GaugeReserve.halmos.t.sol",
     ("check_releaseCommitmentPreservesReservePartition", "check_continuousReleaseIsCheckpointInvariant"),
     ("main:accounting-gauge-before-boundary", "main:accounting-gauge-at-boundary",
      "main:accounting-gauge-after-boundary"),
     "The harness uses bounded reserve amounts and release rates and a seven-day arithmetic example. "
     "Fork cases observe a production reserve partition and cutoff exactly before, at and after one boundary."),
    ("test/formal/GaugeAllocatorRewards.halmos.t.sol",
     ("check_claimRoundingCannotExceedBudget", "check_prorationAndTreasuryConserveBudget"),
     ("main:accounting-batch-aggregated", "main:accounting-batch-late-allocator-minimum",
      "main:composed-allocator-claim"),
     "Bounded formula and payout-lane checks. They do not model combined-batch staging or a late revert; "
     "the fork covers one funded mix of global, LP and allocator payouts."),
    ("verification/wallet/proof/ClaimHistoryFV.t.sol",
     ("check_BeneficiaryBatchRollback", "check_MaskedClaimAfterMaturity"),
     ("wallet:batch-at-limit-blocked-payout", "wallet:batch-at-limit-skips-opt-out",
      "wallet:claim-for-opted-out", "wallet:claim-for-re-enabled", "wallet:direct-claim-after-exit"),
     "The batch rule uses a controlled token and two beneficiary orders with duplicate and opted-out accounts. "
     "The fork uses a rejectable token at the batch limit and checks late failure and payout retry."),
    ("verification/wallet/proof/AccrualFV.t.sol",
     ("check_DeferredActivationAfterIdleAndReuse", "check_ClosedPeriodFractionsStayDiscarded"),
     ("wallet:fund-pending-only", "wallet:fund-first-period", "wallet:sync-closed-period-dust",
      "wallet:fund-cold-after-all-exit", "wallet:fund-new-period-only"),
     "Symbolic fixture with bounded accrual and token balances; fork uses one real schedule of funding, exit and reuse."),
    ("verification/wallet/proof/CreditBackingFV.t.sol",
     ("check_LockedRedemption", "check_ExtensionRollback"),
     ("main:impaired-locked", "main:impaired-repay", "main:impaired-wallet-exit",
      "credit-4:route-extend-bound", "credit-4:quote-extend"),
     "The backing fixture uses a small multi-loan book. The credit matrix samples quote-funded extension while "
     "the main fork checks the lock and impairment exit using a frozen asset."),
    ("verification/wallet/quote_credit.py",
     ("quoteCreditThirdPartyRepayFrame", "quoteCreditExtendMaturity", "quoteCreditRepayImpairedWriteOff"),
     ("credit-4:third-party-repay", "credit-4:quote-extend", "credit-4:impaired-repay"),
     "The integer model assumes representable books and measured fills. The fork observes real liquidity "
     "and explicit approval use for the selected quote routes."),
    ("verification/wallet/proof/CreditRevenueFV.t.sol",
     ("check_CreditRevenueSplit", "check_DefaultCreditRevenueSplit"),
     ("credit-4:quote-borrow", "credit-4:overlapping-borrow", "credit-4:quote-extend"),
     "Bounded arithmetic for configured and default splits under eligibility flags. "
     "The rehearsal checks measured production fee deltas and the frozen witness rechecks selected obligations."),
    ("verification/wallet/proof/ConversionCustodyFV.t.sol",
     ("check_CompactRoundTrip",),
     ("main:conversion-buy", "main:conversion-sell"),
     "Two compact request sizes with a controlled manager, including pre-existing adapter inventory. "
     "The fork round trip uses mined PoolManager, zap and original Diamond calls."),
)


def property_map(main, wallet, credit, root=ROOT):
    names = {f"main:{name}" for name in main} | {f"wallet:{name}" for name in wallet}
    names.update(f"{branch}:{name}" for branch, cases in credit.items() for name in cases)
    mapped = []
    for source, rules, cases, limit in PROPERTIES:
        require(set(cases) <= names, "formal map references an undeclared fork outcome: " + source)
        path = root / source
        require(path.is_file(), "formal map source missing: " + source)
        text = path.read_text()
        for rule in rules:
            identifier = re.escape(rule)
            pattern = (rf"\bobligation\(\s*[\"']{identifier}[\"']" if path.suffix == ".py"
                       else rf"\b(?:function|rule)\s+{identifier}\s*\(")
            require(re.search(pattern, text) is not None, "formal map identifier missing: " + rule)
        mapped.append(dict(source=source, sourceSha256=sha256(text.encode()).hexdigest(),
                           properties=list(rules), outcomes=list(cases), limit=limit))
    return mapped
