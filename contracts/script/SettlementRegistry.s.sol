// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console} from "forge-std/Script.sol";
import {SettlementRegistry} from "../src/SettlementRegistry.sol";
import {Co2Registry} from "../src/Co2Registry.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";

/// Deploy the settlement registry.
///   VERTT_REPORTER, SBB_REPORTER  operator accounts (report, pay and receive)
///   USDC_ADDRESS     stablecoin to pay with; if unset, a MockUSDC is deployed and
///                    MOCK_MINT_USDC (default 1000) USDC is minted to each operator
///   PERIOD_SECONDS   netting period (default 604800 = 1 week; 300 for demos)
///   COMMISSION_BPS   commission SBB pays Vertt on train tickets Vertt sells (default 500 = 5 %)
contract DeploySettlementRegistry is Script {
    function run() external returns (SettlementRegistry registry, address token) {
        address vertt = vm.envAddress("VERTT_REPORTER");
        address sbb = vm.envAddress("SBB_REPORTER");
        address bookingPlatform = vm.envAddress("BOOKING_PLATFORM");
        Co2Registry co2 = Co2Registry(vm.envAddress("REGISTRY_ADDRESS"));
        token = vm.envOr("USDC_ADDRESS", address(0));
        uint64 period = uint64(vm.envOr("PERIOD_SECONDS", uint256(7 days)));
        uint16 bps = uint16(vm.envOr("COMMISSION_BPS", uint256(500)));

        vm.startBroadcast();
        if (token == address(0)) {
            MockUSDC usdc = new MockUSDC();
            uint256 mint = vm.envOr("MOCK_MINT_USDC", uint256(1000)) * 1e6;
            usdc.mint(vertt, mint);
            usdc.mint(sbb, mint);
            token = address(usdc);
            console.log("MockUSDC deployed at", token);
        }
        registry = new SettlementRegistry(token, period, vertt, sbb, bps, bookingPlatform, co2);
        co2.linkSettlement(address(registry));
        vm.stopBroadcast();

        console.log("SettlementRegistry deployed at", address(registry));
    }
}
