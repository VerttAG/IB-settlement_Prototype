// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {Co2Registry} from "../src/Co2Registry.sol";

/// Uses booking BK-683206 from the export:
///   leg 1  Vertt  vertt_ride  1.150 kg
///   leg 2  SBB    train       0.817 kg   (summary total 1.967 kg)
///   booked_at 2026-10-26T14:01:51+01:00 = 1793019711
contract Co2RegistryTest is Test {
    Co2Registry registry;

    address vertt = makeAddr("vertt");
    address sbb = makeAddr("sbb");
    address stranger = makeAddr("stranger");

    string constant BOOKING = "BK-683206";
    uint64 constant BOOKED_AT = 1793019711;

    function setUp() public {
        registry = new Co2Registry();
        registry.setReporter(vertt, Co2Registry.Operator.Vertt, true);
        registry.setReporter(sbb, Co2Registry.Operator.SBB, true);
    }

    function test_RecordRide_StoresData() public {
        vm.warp(1_800_000_000);
        vm.prank(vertt);
        bytes32 key = registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);

        assertEq(key, registry.rideKeyOf(BOOKING, 1));
        assertTrue(registry.isRecorded(BOOKING, 1));
        assertFalse(registry.isRecorded(BOOKING, 2));

        Co2Registry.Ride memory ride = registry.getRide(BOOKING, 1);
        assertEq(uint8(ride.operator), uint8(Co2Registry.Operator.Vertt));
        assertEq(uint8(ride.legType), uint8(Co2Registry.LegType.VerttRide));
        assertEq(ride.co2Grams, 1150);
        assertEq(ride.bookedAt, BOOKED_AT);
        assertEq(ride.recordedAt, 1_800_000_000);
        assertEq(ride.reporter, vertt);
        assertEq(registry.rideCount(), 1);
    }

    function test_RecordRide_EmitsEvent() public {
        bytes32 key = registry.rideKeyOf(BOOKING, 1);
        vm.expectEmit(address(registry));
        emit Co2Registry.RideRecorded(
            key, BOOKING, 1, Co2Registry.Operator.Vertt, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT, vertt
        );
        vm.prank(vertt);
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
    }

    function test_Totals_MatchExportSummary() public {
        vm.prank(vertt);
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
        vm.prank(sbb);
        registry.recordRide(BOOKING, 2, Co2Registry.LegType.Train, 817, BOOKED_AT);

        assertEq(registry.co2OfBooking(BOOKING), 1967);
        assertEq(registry.operatorCo2Grams(Co2Registry.Operator.Vertt), 1150);
        assertEq(registry.operatorCo2Grams(Co2Registry.Operator.SBB), 817);
    }

    function test_RevertWhen_RecordedTwice() public {
        vm.startPrank(vertt);
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
        vm.expectRevert(abi.encodeWithSelector(Co2Registry.RideAlreadyRecorded.selector, registry.rideKeyOf(BOOKING, 1)));
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 999, BOOKED_AT);
        vm.stopPrank();
    }

    function test_RevertWhen_NotReporter() public {
        vm.prank(stranger);
        vm.expectRevert(Co2Registry.NotReporter.selector);
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
    }

    function test_RevertWhen_ReporterRevoked() public {
        registry.setReporter(vertt, Co2Registry.Operator.Vertt, false);
        vm.prank(vertt);
        vm.expectRevert(Co2Registry.NotReporter.selector);
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
    }

    function test_RevertWhen_OperatorReportsOtherOperatorsRide() public {
        vm.prank(sbb);
        vm.expectRevert(
            abi.encodeWithSelector(
                Co2Registry.InvalidLegType.selector, Co2Registry.Operator.SBB, Co2Registry.LegType.VerttRide
            )
        );
        registry.recordRide(BOOKING, 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
    }

    function test_RevertWhen_InvalidInput() public {
        vm.startPrank(vertt);
        vm.expectRevert(Co2Registry.EmptyBookingId.selector);
        registry.recordRide("", 1, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
        vm.expectRevert(Co2Registry.InvalidLegSeq.selector);
        registry.recordRide(BOOKING, 0, Co2Registry.LegType.VerttRide, 1150, BOOKED_AT);
        vm.stopPrank();
    }

    function test_RevertWhen_GetUnknownRide() public {
        vm.expectRevert(abi.encodeWithSelector(Co2Registry.RideNotFound.selector, registry.rideKeyOf(BOOKING, 1)));
        registry.getRide(BOOKING, 1);
    }

    function test_OnlyOwnerAdmin() public {
        vm.startPrank(stranger);
        vm.expectRevert(Co2Registry.NotOwner.selector);
        registry.setReporter(stranger, Co2Registry.Operator.Vertt, true);
        vm.expectRevert(Co2Registry.NotOwner.selector);
        registry.transferOwnership(stranger);
        vm.stopPrank();
    }

    function testFuzz_RecordRide(uint8 legSeq, uint32 co2Grams) public {
        vm.assume(legSeq > 0);
        vm.prank(sbb);
        registry.recordRide(BOOKING, legSeq, Co2Registry.LegType.Train, co2Grams, BOOKED_AT);
        assertEq(registry.getRide(BOOKING, legSeq).co2Grams, co2Grams);
        assertEq(registry.co2OfBooking(BOOKING), co2Grams);
    }
}
