// SPDX-License-Identifier: MIT
pragma solidity >=0.8.24 <0.10.0;

import {Co2Registry} from "./Co2Registry.sol";

/// @notice The part of the ERC-20 standard this contract uses.
interface IERC20Minimal {
    function decimals() external view returns (uint8);
    function balanceOf(address account) external view returns (uint256);
    function transfer(address to, uint256 amount) external returns (bool);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @title SettlementRegistry
/// @notice Shared ledger of the B2B settlement between Vertt and SBB for intermodal
///         bookings, with periodic netting and payment of the net amount in a stablecoin.
/// @dev    Only flows between the two operators are recorded (export `settlement_events`
///         of type b2b_transfer, commission and reversal). Customer payments and refunds
///         stay off chain. Amounts are stored in Rappen (CHF * 100).
///
///         Each booking's net obligation in a period is escrowed before completion.
///         A closed period can pay only after all nonzero obligations are confirmed.
///
///         Prototype assumption: 1 unit of the stablecoin (testnet USDC) = 1 CHF. A CHF
///         stablecoin such as Frankencoin (ZCHF) is the intended choice for production.
///
///         Trust model: the operator that sold a booking reports all its events. It can
///         only create obligations against itself directly (transfer). Claims against
///         the other operator are limited by rules checked here: a commission must equal
///         the agreed rate of the reporter's own transfer, and a reversal must return
///         exactly the amount of an earlier event of the same booking.
contract SettlementRegistry {
    enum Operator {
        SBB,
        Vertt
    }

    enum EventType {
        Transfer, // export b2b_transfer: seller passes the other operator's share on
        Commission, // export commission: other operator pays the seller a sales commission
        Reversal // export reversal: undoes an earlier event of the booking (cancellation)
    }

    struct EventInput {
        uint8 seq;
        EventType eventType;
        uint64 amountRappen;
        uint8 refersToSeq;
    }

    struct SettlementEvent {
        EventType eventType;
        Operator payer;
        uint64 amountRappen;
        uint8 refersToSeq; // 0 = none
        uint32 period;
        uint64 recordedAt;
        bool reversed;
        bool commissioned; // a commission was charged on this transfer
        address reporter;
    }

    struct Booking {
        bool known;
        Operator seller;
        int256 netRappen; // > 0: Vertt owes SBB, < 0: SBB owes Vertt
    }

    struct RideHold {
        int256 netRappen;
        bool funded;
        bool completed;
    }

    struct Period {
        int256 netRappen; // > 0: Vertt owes SBB, < 0: SBB owes Vertt
        uint256 grossRappen; // sum of all event amounts, without netting
        uint32 eventCount;
        bool settled;
        uint64 settledAt;
    }

    uint16 public constant MAX_BPS = 10_000;

    IERC20Minimal public immutable token;
    uint256 public immutable unitsPerRappen;
    uint64 public immutable genesis;
    uint64 public immutable periodLength;

    address public immutable bookingPlatform;
    Co2Registry public immutable co2Registry;
    mapping(bytes32 => bool) private _unbilledCompleted;
    event UnbilledJourneyCompleted(string bookingId, address indexed reporter);
    error HasSettlementEvents();
    address public owner;
    mapping(Operator => address) public accountOf;
    /// @notice Commission rate in basis points that the other operator pays to `seller`
    ///         on transfers of bookings `seller` sold. 0 = no commission.
    mapping(Operator => uint16) public commissionBps;

    mapping(bytes32 => SettlementEvent) private _events;
    mapping(bytes32 => Booking) private _bookings;
    mapping(uint256 => Period) private _periods;

    // A late adjustment can belong to a different period from its original transfer.
    mapping(bytes32 => mapping(uint32 => RideHold)) private _holds;
    mapping(uint32 => uint256) public pendingRides;
    mapping(uint32 => mapping(Operator => uint256)) private _deposits;

    event RideFunded(string bookingId, uint32 indexed period, address indexed payer, uint256 tokenAmount);
    event RideCompleted(string bookingId, uint32 indexed period, address indexed reporter);

    uint256 public eventCount;
    uint256 public totalGrossRappen;
    uint256 public totalSettledRappen;

    event SettlementEventRecorded(
        bytes32 indexed eventKey,
        string bookingId,
        uint8 seq,
        EventType eventType,
        Operator indexed payer,
        uint64 amountRappen,
        uint8 refersToSeq,
        uint32 indexed period,
        address reporter
    );
    event PeriodSettled(
        uint32 indexed period, Operator indexed debtor, uint256 amountRappen, uint256 tokenAmount, address payer
    );
    event OperatorAccountSet(Operator indexed operator, address account);
    event CommissionSet(Operator indexed seller, uint16 bps);
    event OwnershipTransferred(address indexed previousOwner, address indexed newOwner);

    error NotBookingPlatform();
    error RideAlreadyFunded();
    error RideNotFunded();
    error NoObligation();
    error RidesPending(uint32 period);
    error NotOwner();
    error NotOperator();
    error ZeroAddress();
    error SameAccount();
    error InvalidPeriodLength();
    error InvalidBps();
    error UnsupportedToken();
    error EmptyBookingId();
    error InvalidSeq();
    error ZeroAmount();
    error EventAlreadyRecorded(bytes32 eventKey);
    error EventNotFound(bytes32 eventKey);
    error NotBookingSeller(Operator seller);
    error UnexpectedReference();
    error InvalidReference(bytes32 eventKey);
    error AlreadyReversed(bytes32 eventKey);
    error AlreadyCommissioned(bytes32 eventKey);
    error CommissionNotAllowed(Operator seller);
    error CommissionMismatch(uint64 expected, uint64 given);
    error AmountMismatch(uint64 expected, uint64 given);
    error PeriodNotEnded(uint32 period);
    error PeriodAlreadySettled(uint32 period);
    error NotDebtor(Operator debtor);
    error TransferFailed();

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    /// @param token_        Stablecoin used for payment (MockUSDC locally, USDC on Sepolia).
    /// @param periodLength_ Length of a netting period in seconds (e.g. 7 days; 5 minutes for demos).
    /// @param vertt         Account of Vertt (reports its bookings, pays and receives).
    /// @param sbb           Account of SBB.
    /// @param verttCommissionBps Commission SBB pays Vertt on train tickets Vertt sells (500 = 5 %).
    /// @param bookingPlatform_ Intermodal platform authorised to confirm a journey for settlement.
    /// @param co2Registry_ Registry that records the signed legs during confirmation.
    constructor(address token_, uint64 periodLength_, address vertt, address sbb, uint16 verttCommissionBps,
                address bookingPlatform_, Co2Registry co2Registry_) {
        if (address(co2Registry_).code.length == 0) revert ZeroAddress();
        co2Registry = co2Registry_;
        if (bookingPlatform_ == address(0)) revert ZeroAddress();
        bookingPlatform = bookingPlatform_;
        if (token_ == address(0) || vertt == address(0) || sbb == address(0)) revert ZeroAddress();
        if (vertt == sbb || bookingPlatform_ == vertt || bookingPlatform_ == sbb) revert SameAccount();
        if (periodLength_ == 0) revert InvalidPeriodLength();
        if (verttCommissionBps > MAX_BPS) revert InvalidBps();

        uint8 decimals = IERC20Minimal(token_).decimals();
        if (decimals < 2) revert UnsupportedToken();

        token = IERC20Minimal(token_);
        unitsPerRappen = 10 ** (decimals - 2);
        genesis = uint64(block.timestamp);
        periodLength = periodLength_;

        owner = msg.sender;
        emit OwnershipTransferred(address(0), msg.sender);
        accountOf[Operator.Vertt] = vertt;
        accountOf[Operator.SBB] = sbb;
        emit OperatorAccountSet(Operator.Vertt, vertt);
        emit OperatorAccountSet(Operator.SBB, sbb);
        commissionBps[Operator.Vertt] = verttCommissionBps;
        emit CommissionSet(Operator.Vertt, verttCommissionBps);
    }

    // ------------------------------------------------------------------ admin

    function transferOwnership(address newOwner) external onlyOwner {
        if (newOwner == address(0)) revert ZeroAddress();
        emit OwnershipTransferred(owner, newOwner);
        owner = newOwner;
    }

    function setOperatorAccount(Operator operator, address account) external onlyOwner {
        if (account == address(0)) revert ZeroAddress();
        if (account == accountOf[_other(operator)] || account == bookingPlatform) revert SameAccount();
        accountOf[operator] = account;
        emit OperatorAccountSet(operator, account);
    }

    function setCommission(Operator seller, uint16 bps) external onlyOwner {
        if (bps > MAX_BPS) revert InvalidBps();
        commissionBps[seller] = bps;
        emit CommissionSet(seller, bps);
    }

    // ------------------------------------------------------------------ write

    /// @notice Keep all events in a replayed booking, including cancellation pairs, in one period.
    function recordBooking(string calldata bookingId, EventInput[] calldata events) external {
        for (uint256 i; i < events.length; ++i) {
            EventInput calldata item = events[i];
            recordEvent(bookingId, item.seq, item.eventType, item.amountRappen, item.refersToSeq);
        }
    }

    /// @notice Record one B2B settlement event of a booking. Called by the operator that
    ///         sold the booking; the first event of a booking fixes its seller.
    /// @param bookingId    Export `booking.booking_id`.
    /// @param seq          Export `settlement_events[].seq`.
    /// @param eventType    Transfer, Commission or Reversal.
    /// @param amountRappen Export `amount_chf` * 100.
    /// @param refersToSeq  Transfer: 0. Commission: seq of the transfer it is charged on.
    ///                     Reversal: seq of the event it undoes (export `refers_to_event`).
    function recordEvent(
        string calldata bookingId,
        uint8 seq,
        EventType eventType,
        uint64 amountRappen,
        uint8 refersToSeq
    ) public returns (bytes32 key) {
        Operator reporter = _operatorOf(msg.sender);
        if (bytes(bookingId).length == 0) revert EmptyBookingId();
        if (seq == 0) revert InvalidSeq();
        if (amountRappen == 0) revert ZeroAmount();

        key = eventKeyOf(bookingId, seq);
        if (_events[key].reporter != address(0)) revert EventAlreadyRecorded(key);

        Booking storage booking = _bookings[keccak256(bytes(bookingId))];
        if (!booking.known) {
            booking.known = true;
            booking.seller = reporter;
        } else if (booking.seller != reporter) {
            revert NotBookingSeller(booking.seller);
        }

        Operator payer = eventType == EventType.Transfer
            ? _checkTransfer(refersToSeq, reporter)
            : _checkReference(bookingId, eventType, amountRappen, refersToSeq, reporter);

        uint32 period = currentPeriod();
        _events[key] = SettlementEvent({
            eventType: eventType,
            payer: payer,
            amountRappen: amountRappen,
            refersToSeq: refersToSeq,
            period: period,
            recordedAt: uint64(block.timestamp),
            reversed: false,
            commissioned: false,
            reporter: msg.sender
        });
        RideHold storage hold = _holds[keccak256(bytes(bookingId))][period];
        if (hold.funded) revert RideAlreadyFunded();
        _book(booking, hold, period, payer, amountRappen);

        emit SettlementEventRecorded(
            key, bookingId, seq, eventType, payer, amountRappen, refersToSeq, period, msg.sender
        );
    }

    /// @notice Lock this booking's net B2B share, using the validated events as the source of truth.
    function fundRide(string calldata bookingId, uint32 period) external {
        RideHold storage hold = _holds[keccak256(bytes(bookingId))][period];
        if (hold.funded) revert RideAlreadyFunded();
        int256 net = hold.netRappen;
        if (net == 0) revert NoObligation();
        Operator debtor = net > 0 ? Operator.Vertt : Operator.SBB;
        if (msg.sender != accountOf[debtor]) revert NotDebtor(debtor);

        uint256 amount = uint256(net > 0 ? net : -net) * unitsPerRappen;
        hold.funded = true;
        uint256 beforeBalance = token.balanceOf(address(this));
        if (!token.transferFrom(msg.sender, address(this), amount)) revert TransferFailed();
        if (token.balanceOf(address(this)) != beforeBalance + amount) revert TransferFailed();
        _deposits[period][debtor] += amount;
        emit RideFunded(bookingId, period, msg.sender, amount);
    }

    function getRideHold(string calldata bookingId, uint32 period) external view returns (RideHold memory) {
        return _holds[keccak256(bytes(bookingId))][period];
    }

    /// @notice The platform confirms the journey is eligible for settlement under its completion rules.
    function confirmJourneyCompletion(string calldata bookingId, uint32 period, Co2Registry.Journey calldata journey)
        external
    {
        if (msg.sender != bookingPlatform) revert NotBookingPlatform();
        RideHold storage hold = _holds[keccak256(bytes(bookingId))][period];
        if (!hold.funded) revert RideNotFunded();
        if (hold.completed) return;

        co2Registry.recordJourney(bookingId, journey);
        hold.completed = true;
        emit RideCompleted(bookingId, period, msg.sender);
        if (--pendingRides[period] == 0 && period < currentPeriod()) {
            _settle(period);
        }
    }

    /// @notice A paid journey with no B2B events can record emissions without authorising a payout.
    function confirmUnbilledJourney(string calldata bookingId, Co2Registry.Journey calldata journey) external {
        if (msg.sender != bookingPlatform) revert NotBookingPlatform();
        bytes32 key = keccak256(bytes(bookingId));
        if (_bookings[key].known) revert HasSettlementEvents();
        if (_unbilledCompleted[key]) return;
        co2Registry.recordJourney(bookingId, journey);
        _unbilledCompleted[key] = true;
        emit UnbilledJourneyCompleted(bookingId, msg.sender);
    }

    function settle(uint32 period) external {
        if (period >= currentPeriod()) revert PeriodNotEnded(period);
        _operatorOf(msg.sender);
        int256 net = _periods[period].netRappen;
        if (net != 0) {
            Operator debtor = net > 0 ? Operator.Vertt : Operator.SBB;
            if (msg.sender != accountOf[debtor]) revert NotDebtor(debtor);
        }
        _settle(period);
    }

    function _settle(uint32 period) private {
        Period storage p = _periods[period];
        if (p.settled) revert PeriodAlreadySettled(period);
        if (pendingRides[period] != 0) revert RidesPending(period);

        Operator debtor = p.netRappen > 0 ? Operator.Vertt : Operator.SBB;
        uint256 amountRappen = uint256(p.netRappen >= 0 ? p.netRappen : -p.netRappen);
        p.settled = true;
        p.settledAt = uint64(block.timestamp);
        totalSettledRappen += amountRappen;

        // Return the matched portion to both depositors and pay the difference to the creditor.
        Operator creditor = _other(debtor);
        uint256 matched = _deposits[period][creditor];
        uint256 tokenAmount = amountRappen * unitsPerRappen;
        assert(_deposits[period][debtor] == matched + tokenAmount);
        delete _deposits[period][debtor];
        delete _deposits[period][creditor];
        _release(debtor, matched);
        _release(creditor, matched + tokenAmount);
        address payer = amountRappen == 0 ? msg.sender : accountOf[debtor];
        emit PeriodSettled(period, debtor, amountRappen, tokenAmount, payer);
    }

    function _release(Operator recipient, uint256 amount) private {
        if (amount > 0 && !token.transfer(accountOf[recipient], amount)) revert TransferFailed();
    }

    // ------------------------------------------------------------------ read

    function eventKeyOf(string calldata bookingId, uint8 seq) public pure returns (bytes32) {
        return keccak256(abi.encode(bookingId, seq));
    }

    function currentPeriod() public view returns (uint32) {
        return uint32((block.timestamp - genesis) / periodLength);
    }

    function periodBounds(uint32 period) public view returns (uint64 start, uint64 end) {
        start = genesis + uint64(period) * periodLength;
        end = start + periodLength;
    }

    function getPeriod(uint32 period) external view returns (Period memory) {
        return _periods[period];
    }

    /// @notice Net amount transferred between operators after offsetting deposits.
    function tokenAmountOf(uint32 period) external view returns (uint256) {
        int256 net = _periods[period].netRappen;
        return (net >= 0 ? uint256(net) : uint256(-net)) * unitsPerRappen;
    }

    /// @notice Commission in Rappen that the other operator owes `seller` on a transfer
    ///         of `transferRappen` (rounded half up to the Rappen, as in the export).
    function commissionOf(Operator seller, uint64 transferRappen) public view returns (uint64) {
        return uint64((uint256(transferRappen) * commissionBps[seller] + MAX_BPS / 2) / MAX_BPS);
    }

    function isRecorded(string calldata bookingId, uint8 seq) external view returns (bool) {
        return _events[eventKeyOf(bookingId, seq)].reporter != address(0);
    }

    function getEvent(string calldata bookingId, uint8 seq) external view returns (SettlementEvent memory ev) {
        bytes32 key = eventKeyOf(bookingId, seq);
        ev = _events[key];
        if (ev.reporter == address(0)) revert EventNotFound(key);
    }

    /// @notice Net B2B amount of a booking in Rappen (> 0: Vertt owes SBB). Compare with
    ///         export `summary.settlement`.
    function netOfBooking(string calldata bookingId) external view returns (int256) {
        return _bookings[keccak256(bytes(bookingId))].netRappen;
    }

    // ------------------------------------------------------------------ internal

    /// A transfer is paid by the seller who reports it.
    function _checkTransfer(uint8 refersToSeq, Operator reporter) private pure returns (Operator payer) {
        if (refersToSeq != 0) revert UnexpectedReference();
        return reporter;
    }

    /// Checks a commission or reversal against the event it refers to and returns its payer.
    function _checkReference(
        string calldata bookingId,
        EventType eventType,
        uint64 amountRappen,
        uint8 refersToSeq,
        Operator reporter
    ) private returns (Operator payer) {
        bytes32 refKey = eventKeyOf(bookingId, refersToSeq);
        SettlementEvent storage ref = _events[refKey];
        if (refersToSeq == 0 || ref.reporter == address(0)) revert EventNotFound(refKey);
        if (ref.reversed) revert AlreadyReversed(refKey);

        if (eventType == EventType.Commission) {
            if (ref.eventType != EventType.Transfer) revert InvalidReference(refKey);
            if (ref.commissioned) revert AlreadyCommissioned(refKey);
            uint64 expected = commissionOf(reporter, ref.amountRappen);
            if (expected == 0) revert CommissionNotAllowed(reporter);
            if (amountRappen != expected) revert CommissionMismatch(expected, amountRappen);
            ref.commissioned = true;
            return _other(reporter);
        }

        if (ref.eventType == EventType.Reversal) revert InvalidReference(refKey);
        if (amountRappen != ref.amountRappen) revert AmountMismatch(ref.amountRappen, amountRappen);
        ref.reversed = true;
        return _other(ref.payer);
    }

    function _book(Booking storage booking, RideHold storage hold, uint32 period, Operator payer,
                   uint64 amountRappen) private {
        int256 delta = payer == Operator.Vertt ? int256(uint256(amountRappen)) : -int256(uint256(amountRappen));
        // Opposite bookings cannot cancel the completion requirement. A fully reversed
        // booking has no payment and therefore needs no ride confirmation.
        if (hold.netRappen == 0) pendingRides[period]++;
        hold.netRappen += delta;
        if (hold.netRappen == 0) pendingRides[period]--;
        booking.netRappen += delta;
        Period storage p = _periods[period];
        p.netRappen += delta;
        p.grossRappen += amountRappen;
        p.eventCount++;
        totalGrossRappen += amountRappen;
        eventCount++;
    }

    function _operatorOf(address account) private view returns (Operator) {
        if (account == accountOf[Operator.Vertt]) return Operator.Vertt;
        if (account == accountOf[Operator.SBB]) return Operator.SBB;
        revert NotOperator();
    }

    function _other(Operator operator) private pure returns (Operator) {
        return operator == Operator.Vertt ? Operator.SBB : Operator.Vertt;
    }
}
