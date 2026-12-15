// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

interface IStaticsBasketHolderRewards {
    event BasketHolderRewardsFunded(
        uint256 indexed basketId, address indexed asset, address indexed funder, uint256 amount
    );
    event BasketHolderRewardClaimed(
        uint256 indexed basketId, address indexed asset, address indexed account, uint256 amount
    );
    event BasketHolderThirdPartyClaimsPreferenceSet(address indexed account, bool allowed);
    event BasketHolderRewardDustRouted(uint256 indexed basketId, address indexed asset, uint256 amount);

    function fundBasketHolderRewards(uint256 basketId, address asset, uint256 amount)
        external
        returns (uint256 received);
    function basketHolderEarned(uint256 basketId, address account, address asset) external view returns (uint256 amount);

    function claimBasketHolderReward(uint256 basketId, address asset) external returns (uint256 paid);
    function claimBasketHolderRewardFor(uint256 basketId, address account, address asset)
        external
        returns (uint256 paid);
    function claimForMany(uint256 basketId, address asset, address[] calldata accounts)
        external
        returns (uint256 totalPaid);

    function basketHolderThirdPartyClaimsAllowed(address account) external view returns (bool);
    function setBasketHolderThirdPartyClaimsAllowed(bool allowed) external;

    function basketHolderRewardReserve(uint256 basketId, address asset) external view returns (uint256 amount);
    function syncBasketHolderRewardDust(uint256 basketId, address asset) external returns (uint256 amount);
}
