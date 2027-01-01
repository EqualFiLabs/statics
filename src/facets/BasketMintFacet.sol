// SPDX-License-Identifier: BUSL-1.1
// ============================================================================
//                              STATICS PROTOCOL
//                         Markets that work for you.
//                       https://staticsprotocol.com
//                              EqualFi Labs
// ============================================================================
pragma solidity 0.8.33;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {LibBasket} from "../libraries/LibBasket.sol";
import {LibBasketMint} from "../libraries/LibBasketMint.sol";

contract BasketMintFacet is ReentrancyGuard {
    error OnlyDiamondSelf(address caller);
    error InvalidPoolLaunchParameters();

    /// @dev Unchanged launch selector; share mint code here instead of duplicating it in the liquidity facet.
    function mintBasketLaunch(
        uint256 basketId,
        address payer,
        uint256 basketShares,
        uint256[] calldata assetAmounts,
        uint256[] calldata maxAmountsIn
    ) external {
        if (msg.sender != address(this)) revert OnlyDiamondSelf(msg.sender);
        uint256 length = assetAmounts.length;
        if (maxAmountsIn.length != length) revert InvalidPoolLaunchParameters();
        uint256[] memory mintMaximums = new uint256[](length);
        for (uint256 i; i < length; ++i) {
            mintMaximums[i] = maxAmountsIn[i] - assetAmounts[i];
        }
        LibBasketMint.mintFromArray(basketId, basketShares, payer, address(this), mintMaximums, true);
    }

    function mint(uint256 basketId, uint256 shares, address receiver, bytes calldata packedMaxAmountsIn)
        external
        nonReentrant
        returns (uint256[] memory amountsIn)
    {
        return LibBasketMint.mintFromPacked(basketId, shares, msg.sender, receiver, packedMaxAmountsIn);
    }

    function quoteMint(uint256 basketId, uint256 shares) external view returns (uint256[] memory amountsIn) {
        LibBasket.Basket storage configured = LibBasket.requireBasket(basketId);
        amountsIn = LibBasketMint.quote(configured, shares, IERC20(configured.token).totalSupply(), false).amountsIn;
    }
}
