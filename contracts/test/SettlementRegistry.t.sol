// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import {Test} from "forge-std/Test.sol";
import {SettlementRegistry} from "../src/SettlementRegistry.sol";
import {Co2Registry} from "../src/Co2Registry.sol";
import {MockUSDC} from "../src/mocks/MockUSDC.sol";

/// Uses bookings from the export:
///   BK-683206  sold by Vertt, paid
///     ev2 b2b_transfer  Vertt -> SBB  26.50
///     ev3 commission    SBB -> Vertt   1.33  (5 % of 26.50, rounded half up)
///     summary: Vertt pays SBB 25.17
///   BK-388001  sold by SBB, cancelled
///     ev2 b2b_transfer  SBB -> Vertt  16.30
///     ev4 reversal      Vertt -> SBB  16.30  (refers to ev2)
///     summary: 0
contract SettlementRegistryTest is Test {
    SettlementRegistry registry;
    MockUSDC usdc;
    Co2Registry co2;
    uint256 verttKey = 101;
    uint256 sbbKey = 102;

    address owner = address(this);
    address vertt = vm.addr(verttKey);
    address sbb = vm.addr(sbbKey);
    address bookingPlatform = makeAddr("bookingPlatform");
    address stranger = makeAddr("stranger");

    uint64 constant PERIOD = 5 minutes;
    uint256 constant START = 1_800_000_000;

    SettlementRegistry.EventType constant TRANSFER = SettlementRegistry.EventType.Transfer;
    SettlementRegistry.EventType constant COMMISSION = SettlementRegistry.EventType.Commission;
    SettlementRegistry.EventType constant REVERSAL = SettlementRegistry.EventType.Reversal;

    function setUp() public {
        vm.warp(START);
        usdc = new MockUSDC();
        co2 = new Co2Registry();
        co2.setReporter(vertt, Co2Registry.Operator.Vertt, true);
        co2.setReporter(sbb, Co2Registry.Operator.SBB, true);
        registry = new SettlementRegistry(address(usdc), PERIOD, vertt, sbb, 500, bookingPlatform, co2);
        co2.linkSettlement(address(registry));
        usdc.mint(vertt, 1_000e6);
        usdc.mint(sbb, 1_000e6);
    }

    // ------------------------------------------------------------------ helpers

    function _recordVerttBooking() internal {
        vm.startPrank(vertt);
        registry.recordEvent("BK-683206", 2, TRANSFER, 2650, 0);
        registry.recordEvent("BK-683206", 3, COMMISSION, 133, 2);
        vm.stopPrank();
    }

    function _recordCancelledSbbBooking() internal {
        vm.startPrank(sbb);
        registry.recordEvent("BK-388001", 2, TRANSFER, 1630, 0);
        registry.recordEvent("BK-388001", 4, REVERSAL, 1630, 2);
        vm.stopPrank();
    }

    // ------------------------------------------------------------------ setup

    function test_Constructor_SetsUp() public view {
        assertEq(registry.owner(), owner);
        assertEq(registry.accountOf(SettlementRegistry.Operator.Vertt), vertt);
        assertEq(registry.accountOf(SettlementRegistry.Operator.SBB), sbb);
        assertEq(registry.commissionBps(SettlementRegistry.Operator.Vertt), 500);
        assertEq(registry.commissionBps(SettlementRegistry.Operator.SBB), 0);
        assertEq(registry.unitsPerRappen(), 10_000); // 6 decimals: 0.01 USDC = 10_000 units
        assertEq(registry.currentPeriod(), 0);
    }

    function test_Constructor_RejectsSameAccount() public {
        vm.expectRevert(SettlementRegistry.SameAccount.selector);
        new SettlementRegistry(address(usdc), PERIOD, vertt, vertt, 500, bookingPlatform, co2);
    }

    // ------------------------------------------------------------------ recording

    function test_Booking_NetMatchesExportSummary() public {
        _recordVerttBooking();
        _recordCancelledSbbBooking();

        assertEq(registry.netOfBooking("BK-683206"), 2517); // Vertt pays SBB 25.17
        assertEq(registry.netOfBooking("BK-388001"), 0); // cancelled
        assertEq(registry.eventCount(), 4);

        SettlementRegistry.Period memory p = registry.getPeriod(0);
        assertEq(p.netRappen, 2517);
        assertEq(p.grossRappen, 2650 + 133 + 1630 + 1630);
        assertEq(p.eventCount, 4);
    }

    function test_Event_StoresDirection() public {
        _recordVerttBooking();
        SettlementRegistry.SettlementEvent memory t = registry.getEvent("BK-683206", 2);
        SettlementRegistry.SettlementEvent memory c = registry.getEvent("BK-683206", 3);
        assertEq(uint8(t.payer), uint8(SettlementRegistry.Operator.Vertt));
        assertEq(uint8(c.payer), uint8(SettlementRegistry.Operator.SBB));
        assertTrue(t.commissioned);
        assertEq(c.refersToSeq, 2);
        assertEq(t.reporter, vertt);
    }

    function test_Record_RevertsForStranger() public {
        vm.prank(stranger);
        vm.expectRevert(SettlementRegistry.NotOperator.selector);
        registry.recordEvent("BK-683206", 2, TRANSFER, 2650, 0);
    }

    function test_Record_RevertsTwice() public {
        _recordVerttBooking();
        bytes32 key = registry.eventKeyOf("BK-683206", 2);
        vm.prank(vertt);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.EventAlreadyRecorded.selector, key));
        registry.recordEvent("BK-683206", 2, TRANSFER, 2650, 0);
    }

    function test_Record_OnlySellerAddsToBooking() public {
        _recordVerttBooking();
        vm.prank(sbb);
        vm.expectRevert(
            abi.encodeWithSelector(SettlementRegistry.NotBookingSeller.selector, SettlementRegistry.Operator.Vertt)
        );
        registry.recordEvent("BK-683206", 4, TRANSFER, 100, 0);
    }

    // ------------------------------------------------------------------ commission rule

    function test_Commission_RejectsWrongAmount() public {
        vm.startPrank(vertt);
        registry.recordEvent("BK-683206", 2, TRANSFER, 2650, 0);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.CommissionMismatch.selector, 133, 500));
        registry.recordEvent("BK-683206", 3, COMMISSION, 500, 2);
        vm.stopPrank();
    }

    function test_Commission_NotAllowedForSbbSales() public {
        vm.startPrank(sbb);
        registry.recordEvent("BK-388001", 2, TRANSFER, 1630, 0);
        vm.expectRevert(
            abi.encodeWithSelector(SettlementRegistry.CommissionNotAllowed.selector, SettlementRegistry.Operator.SBB)
        );
        registry.recordEvent("BK-388001", 3, COMMISSION, 82, 2);
        vm.stopPrank();
    }

    function test_Commission_OnlyOncePerTransfer() public {
        _recordVerttBooking();
        bytes32 key = registry.eventKeyOf("BK-683206", 2);
        vm.prank(vertt);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.AlreadyCommissioned.selector, key));
        registry.recordEvent("BK-683206", 4, COMMISSION, 133, 2);
    }

    function test_Commission_NeedsExistingTransfer() public {
        bytes32 key = registry.eventKeyOf("BK-683206", 2);
        vm.prank(vertt);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.EventNotFound.selector, key));
        registry.recordEvent("BK-683206", 3, COMMISSION, 133, 2);
    }

    function testFuzz_Commission_RoundsHalfUp(uint64 transferRappen) public view {
        transferRappen = uint64(bound(transferRappen, 1, 1e12));
        uint256 exact = uint256(transferRappen) * 500; // in 1/10_000 Rappen
        uint64 c = registry.commissionOf(SettlementRegistry.Operator.Vertt, transferRappen);
        assertLe(uint256(c) * 10_000, exact + 5_000);
        assertGt(uint256(c) * 10_000 + 5_000, exact);
    }

    // ------------------------------------------------------------------ reversal rule

    function test_Reversal_MustMatchAmount() public {
        vm.startPrank(sbb);
        registry.recordEvent("BK-388001", 2, TRANSFER, 1630, 0);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.AmountMismatch.selector, 1630, 1600));
        registry.recordEvent("BK-388001", 4, REVERSAL, 1600, 2);
        vm.stopPrank();
    }

    function test_Reversal_OnlyOnce() public {
        _recordCancelledSbbBooking();
        bytes32 key = registry.eventKeyOf("BK-388001", 2);
        vm.prank(sbb);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.AlreadyReversed.selector, key));
        registry.recordEvent("BK-388001", 5, REVERSAL, 1630, 2);
    }

    function test_Reversal_OfTransferAndCommissionNetsToZero() public {
        _recordVerttBooking();
        vm.startPrank(vertt);
        registry.recordEvent("BK-683206", 5, REVERSAL, 2650, 2);
        registry.recordEvent("BK-683206", 6, REVERSAL, 133, 3);
        vm.stopPrank();
        assertEq(registry.netOfBooking("BK-683206"), 0);
    }

    function test_Reversal_CannotReverseReversal() public {
        _recordCancelledSbbBooking();
        bytes32 key = registry.eventKeyOf("BK-388001", 4);
        vm.prank(sbb);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.InvalidReference.selector, key));
        registry.recordEvent("BK-388001", 5, REVERSAL, 1630, 4);
    }

    // ------------------------------------------------------------------ periods

    function test_Periods_FollowBlockTime() public {
        vm.prank(vertt);
        registry.recordEvent("BK-683206", 2, TRANSFER, 2650, 0);

        vm.warp(START + PERIOD); // next period: late commission lands here
        vm.prank(vertt);
        registry.recordEvent("BK-683206", 3, COMMISSION, 133, 2);

        assertEq(registry.currentPeriod(), 1);
        assertEq(registry.getPeriod(0).netRappen, 2650);
        assertEq(registry.getPeriod(1).netRappen, -133);
        assertEq(registry.getEvent("BK-683206", 3).period, 1);
        (uint64 start, uint64 end) = registry.periodBounds(1);
        assertEq(start, START + PERIOD);
        assertEq(end, START + 2 * PERIOD);
    }

    // ------------------------------------------------------------------ settlement

    function _fund(string memory bookingId, address payer, uint256 amount) internal {
        vm.startPrank(payer);
        usdc.approve(address(registry), amount);
        registry.fundRide(bookingId, 0);
        vm.stopPrank();
    }

    function _journey(string memory bookingId) internal view returns (Co2Registry.Journey memory journey) {
        journey.bookedAt = 1793019711;
        journey.legs = new Co2Registry.Leg[](2);
        journey.legs[0] = Co2Registry.Leg(1, Co2Registry.LegType.VerttRide, 1150);
        journey.legs[1] = Co2Registry.Leg(2, Co2Registry.LegType.Train, 817);
        bytes32 manifest = keccak256(abi.encode(block.chainid, address(co2), bookingId, journey.bookedAt, journey.legs));
        bytes32 digest = keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n32", manifest));
        journey.signatures = new Co2Registry.Signature[](2);
        for (uint256 i; i < 2; ++i) {
            (uint8 v, bytes32 r, bytes32 s) = vm.sign(i == 0 ? verttKey : sbbKey, digest);
            journey.signatures[i] = Co2Registry.Signature(v, r, s);
        }
    }

    function _complete(string memory bookingId) internal {
        Co2Registry.Journey memory journey = _journey(bookingId);
        vm.prank(bookingPlatform);
        registry.confirmJourneyCompletion(bookingId, 0, journey);
    }

    function test_Completion_ReleasesClosedPeriodOnce() public {
        _recordVerttBooking();
        _recordCancelledSbbBooking();
        assertEq(registry.tokenAmountOf(0), 25.17e6);
        _fund("BK-683206", vertt, 25.17e6);
        assertEq(usdc.balanceOf(address(registry)), 25.17e6);
        assertEq(usdc.balanceOf(sbb), 1_000e6);
        vm.warp(START + PERIOD);

        vm.prank(vertt);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.RidesPending.selector, 0));
        registry.settle(0);
        vm.prank(sbb);
        vm.expectRevert(SettlementRegistry.NotBookingPlatform.selector);
        registry.confirmJourneyCompletion("BK-683206", 0, _journey("BK-683206"));
        assertFalse(registry.getPeriod(0).settled);
        assertEq(usdc.balanceOf(sbb), 1_000e6);

        vm.expectEmit(true, true, false, true, address(registry));
        emit SettlementRegistry.PeriodSettled(0, SettlementRegistry.Operator.Vertt, 2517, 25.17e6, vertt);
        _complete("BK-683206");
        _complete("BK-683206");
        vm.prank(stranger);
        vm.expectRevert(SettlementRegistry.NotBookingPlatform.selector);
        registry.confirmJourneyCompletion("BK-683206", 0, _journey("BK-683206"));
        assertEq(usdc.balanceOf(vertt), 1_000e6 - 25.17e6);
        assertEq(usdc.balanceOf(sbb), 1_000e6 + 25.17e6);
        assertEq(usdc.balanceOf(address(registry)), 0);
        assertTrue(registry.getPeriod(0).settled);
        assertEq(registry.totalSettledRappen(), 2517);
        assertEq(registry.eventCount(), 4);
        assertEq(co2.rideCount(), 2);
        assertEq(co2.co2OfBooking("BK-683206"), 1967);
        assertEq(co2.getRide("BK-683206", 1).reporter, vertt);
        assertEq(co2.getRide("BK-683206", 2).reporter, sbb);
    }

    function test_Completion_RejectsSeparateWritesAndInvalidSecondLeg() public {
        _recordVerttBooking();
        _fund("BK-683206", vertt, 25.17e6);
        Co2Registry.Journey memory journey = _journey("BK-683206");
        vm.prank(vertt);
        vm.expectRevert(Co2Registry.SettlementOnly.selector);
        co2.recordRide("BK-683206", 1, Co2Registry.LegType.VerttRide, 1150, 1793019711);
        vm.prank(bookingPlatform);
        vm.expectRevert(Co2Registry.SettlementOnly.selector);
        co2.recordJourney("BK-683206", journey);

        journey.signatures[1] = journey.signatures[0];
        vm.prank(bookingPlatform);
        vm.expectRevert(abi.encodeWithSelector(Co2Registry.InvalidLegType.selector,
            Co2Registry.Operator.Vertt, Co2Registry.LegType.Train));
        registry.confirmJourneyCompletion("BK-683206", 0, journey);
        assertEq(co2.rideCount(), 0);
        assertEq(co2.operatorCo2Grams(Co2Registry.Operator.Vertt), 0);
        assertFalse(registry.getRideHold("BK-683206", 0).completed);
        assertEq(registry.pendingRides(0), 1);
        _complete("BK-683206");
        assertEq(co2.rideCount(), 2);
    }

    function test_Completion_RejectsEmptyAndTamperedJourney() public {
        _recordVerttBooking();
        _fund("BK-683206", vertt, 25.17e6);
        Co2Registry.Journey memory empty;
        vm.prank(bookingPlatform);
        vm.expectRevert(Co2Registry.InvalidJourney.selector);
        registry.confirmJourneyCompletion("BK-683206", 0, empty);
        Co2Registry.Journey memory journey = _journey("BK-683206");
        journey.legs[1].co2Grams++;
        vm.prank(bookingPlatform);
        vm.expectRevert(Co2Registry.NotReporter.selector);
        registry.confirmJourneyCompletion("BK-683206", 0, journey);
        assertEq(co2.rideCount(), 0);
        assertFalse(registry.getRideHold("BK-683206", 0).completed);
    }

    function test_Completion_NoPaymentPathCannotBypassFunding() public {
        _recordVerttBooking();
        Co2Registry.Journey memory journey = _journey("BK-683206");
        vm.prank(bookingPlatform);
        vm.expectRevert(SettlementRegistry.HasSettlementEvents.selector);
        registry.confirmUnbilledJourney("BK-683206", journey);
        _recordCancelledSbbBooking();
        vm.prank(bookingPlatform);
        vm.expectRevert(SettlementRegistry.HasSettlementEvents.selector);
        registry.confirmUnbilledJourney("BK-388001", journey);
        assertEq(co2.rideCount(), 0);
        journey = _journey("BK-340045");
        vm.startPrank(bookingPlatform);
        registry.confirmUnbilledJourney("BK-340045", journey);
        registry.confirmUnbilledJourney("BK-340045", journey);
        vm.stopPrank();
        assertEq(co2.rideCount(), 2);
        assertEq(registry.pendingRides(0), 1);
        assertEq(registry.totalSettledRappen(), 0);
    }

    function test_Completion_RequiresActualFundingAndCorrectBooking() public {
        _recordVerttBooking();
        vm.prank(vertt);
        usdc.approve(address(registry), 25.17e6);
        vm.prank(bookingPlatform);
        vm.expectRevert(SettlementRegistry.RideNotFunded.selector);
        registry.confirmJourneyCompletion("BK-683206", 0, _journey("BK-683206"));
        vm.prank(vertt);
        registry.fundRide("BK-683206", 0);
        vm.prank(bookingPlatform);
        vm.expectRevert(SettlementRegistry.RideNotFunded.selector);
        registry.confirmJourneyCompletion("different", 0, _journey("different"));
        vm.prank(vertt);
        vm.expectRevert(SettlementRegistry.RideAlreadyFunded.selector);
        registry.fundRide("BK-683206", 0);
        vm.prank(vertt);
        vm.expectRevert(SettlementRegistry.RideAlreadyFunded.selector);
        registry.recordEvent("BK-683206", 4, TRANSFER, 100, 0);
        assertEq(registry.pendingRides(0), 1);
    }

    function test_Completion_MixedPeriodWaitsForAllAndReturnsMatchedDeposits() public {
        _recordVerttBooking();
        vm.prank(sbb);
        registry.recordEvent("BK-729930", 2, TRANSFER, 1500, 0);
        _fund("BK-683206", vertt, 25.17e6);
        _fund("BK-729930", sbb, 15e6);
        _complete("BK-729930");
        _complete("BK-729930");
        assertEq(registry.pendingRides(0), 1);
        vm.warp(START + PERIOD);
        vm.prank(vertt);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.RidesPending.selector, 0));
        registry.settle(0);
        assertEq(usdc.balanceOf(address(registry)), 40.17e6);
        _complete("BK-683206");
        assertEq(usdc.balanceOf(vertt), 1_000e6 - 10.17e6);
        assertEq(usdc.balanceOf(sbb), 1_000e6 + 10.17e6);
        assertEq(registry.totalSettledRappen(), 1017);
        assertEq(usdc.balanceOf(address(registry)), 0);
    }

    function test_Completion_BatchedEventsAndZeroNetStillRequireBothRides() public {
        SettlementRegistry.EventInput[] memory events = new SettlementRegistry.EventInput[](2);
        events[0] = SettlementRegistry.EventInput(2, TRANSFER, 2650, 0);
        events[1] = SettlementRegistry.EventInput(3, COMMISSION, 133, 2);
        vm.prank(vertt);
        registry.recordBooking("BK-683206", events);
        vm.prank(sbb);
        registry.recordEvent("opposite", 2, TRANSFER, 2517, 0);
        assertEq(registry.tokenAmountOf(0), 0);
        _fund("BK-683206", vertt, 25.17e6);
        _complete("BK-683206");
        vm.warp(START + PERIOD);
        vm.prank(sbb);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.RidesPending.selector, 0));
        registry.settle(0);
        _fund("opposite", sbb, 25.17e6);
        _complete("opposite");
        assertTrue(registry.getPeriod(0).settled);
        assertEq(usdc.balanceOf(address(registry)), 0);
        assertEq(usdc.balanceOf(vertt), 1_000e6);
        assertEq(usdc.balanceOf(sbb), 1_000e6);
    }

    function test_Completion_FailedReleaseCanBeRetried() public {
        _recordVerttBooking();
        _fund("BK-683206", vertt, 25.17e6);
        vm.warp(START + PERIOD);
        vm.mockCall(address(usdc), abi.encodeCall(usdc.transfer, (sbb, 25.17e6)), abi.encode(false));
        vm.prank(bookingPlatform);
        vm.expectRevert(SettlementRegistry.TransferFailed.selector);
        registry.confirmJourneyCompletion("BK-683206", 0, _journey("BK-683206"));
        assertFalse(registry.getRideHold("BK-683206", 0).completed);
        assertEq(registry.pendingRides(0), 1);
        assertEq(registry.totalSettledRappen(), 0);
        assertEq(co2.rideCount(), 0);
        assertEq(co2.co2OfBooking("BK-683206"), 0);
        vm.clearMockedCalls();
        _complete("BK-683206");
        assertEq(usdc.balanceOf(sbb), 1_000e6 + 25.17e6);
    }

    function test_Settle_SbbPaysWhenItOwes() public {
        vm.prank(sbb);
        registry.recordEvent("BK-388001", 2, TRANSFER, 1630, 0);
        _fund("BK-388001", sbb, 16.3e6);
        _complete("BK-388001");
        assertEq(usdc.balanceOf(vertt), 1_000e6);
        vm.warp(START + PERIOD);
        vm.prank(sbb);
        registry.settle(0);
        assertEq(usdc.balanceOf(vertt), 1_000e6 + 16.3e6);
    }

    function test_Settle_RevertsBeforePeriodEnds() public {
        _recordVerttBooking();
        vm.prank(vertt);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.PeriodNotEnded.selector, 0));
        registry.settle(0);
    }

    function test_Settle_OnlyDebtor() public {
        _recordVerttBooking();
        vm.warp(START + PERIOD);
        vm.prank(sbb);
        vm.expectRevert(
            abi.encodeWithSelector(SettlementRegistry.NotDebtor.selector, SettlementRegistry.Operator.Vertt)
        );
        registry.settle(0);
    }

    function test_Settle_RevertsWithoutApproval() public {
        _recordVerttBooking();
        vm.prank(vertt);
        vm.expectRevert(bytes("allowance"));
        registry.fundRide("BK-683206", 0);
        assertFalse(registry.getRideHold("BK-683206", 0).funded);
        assertFalse(registry.getPeriod(0).settled);
    }

    function test_Settle_OnlyOnce() public {
        _recordVerttBooking();
        _fund("BK-683206", vertt, 25.17e6);
        _complete("BK-683206");
        vm.warp(START + PERIOD);
        vm.startPrank(vertt);
        registry.settle(0);
        vm.expectRevert(abi.encodeWithSelector(SettlementRegistry.PeriodAlreadySettled.selector, 0));
        registry.settle(0);
        vm.stopPrank();
    }

    function test_Settle_ZeroNetMovesNothing() public {
        _recordCancelledSbbBooking();
        vm.warp(START + PERIOD);
        vm.prank(vertt);
        registry.settle(0);
        assertTrue(registry.getPeriod(0).settled);
        assertEq(usdc.balanceOf(vertt), 1_000e6);
        assertEq(usdc.balanceOf(sbb), 1_000e6);
    }

    // ------------------------------------------------------------------ admin

    function test_Admin_OnlyOwner() public {
        vm.prank(stranger);
        vm.expectRevert(SettlementRegistry.NotOwner.selector);
        registry.setCommission(SettlementRegistry.Operator.Vertt, 1000);
    }
}
