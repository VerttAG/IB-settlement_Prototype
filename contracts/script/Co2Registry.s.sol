// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Script, console} from "forge-std/Script.sol";
import {Co2Registry} from "../src/Co2Registry.sol";

/// Deploy the registry and register the operator reporters.
///   VERTT_REPORTER, SBB_REPORTER  addresses allowed to report rides
contract DeployCo2Registry is Script {
    function run() external returns (Co2Registry registry) {
        address vertt = vm.envAddress("VERTT_REPORTER");
        address sbb = vm.envAddress("SBB_REPORTER");

        vm.startBroadcast();
        registry = new Co2Registry();
        registry.setReporter(vertt, Co2Registry.Operator.Vertt, true);
        registry.setReporter(sbb, Co2Registry.Operator.SBB, true);
        vm.stopBroadcast();

        console.log("Co2Registry deployed at", address(registry));
    }
}

/// Record the CO2 of one ride. Run with the reporter's key.
///   REGISTRY    deployed Co2Registry address
///   BOOKING_ID  e.g. BK-683206
///   LEG_SEQ     legs[].seq
///   LEG_TYPE    0 = Train, 1 = VerttRide
///   CO2_GRAMS   legs[].co2_kg * 1000
///   BOOKED_AT   booking.booked_at as unix seconds
contract RecordRide is Script {
    function run() external {
        Co2Registry registry = Co2Registry(vm.envAddress("REGISTRY"));
        string memory bookingId = vm.envString("BOOKING_ID");
        uint8 legSeq = uint8(vm.envUint("LEG_SEQ"));
        Co2Registry.LegType legType = Co2Registry.LegType(vm.envUint("LEG_TYPE"));
        uint32 co2Grams = uint32(vm.envUint("CO2_GRAMS"));
        uint64 bookedAt = uint64(vm.envUint("BOOKED_AT"));

        vm.startBroadcast();
        bytes32 key = registry.recordRide(bookingId, legSeq, legType, co2Grams, bookedAt);
        vm.stopBroadcast();

        console.log("Ride recorded, key:");
        console.logBytes32(key);
    }
}
