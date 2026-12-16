// SPDX-License-Identifier: MIT
pragma solidity >=0.8.24 <0.10.0;

/// @notice The part of the ERC-20 standard this contract uses.
interface IERC20Minimal {
    function decimals() external view returns (uint8);
    function transferFrom(address from, address to, uint256 amount) external returns (bool);
}

/// @title SettlementRegistry
/// @notice Shared ledger of the B2B settlement between Vertt and SBB for intermodal
///         bookings, with periodic netting and payment of the net amount in a stablecoin.
/// @dev    Only flows between the two operators are recorded (export `settlement_events`
///         of type b2b_transfer, commission and reversal). Customer payments and refunds
///         stay off chain. Amounts are stored in Rappen (CHF * 100).
///
///         Each event is assigned to the period in which it is recorded on chain (block
///         time). A period closes automatically when its time is over; afterwards the
///         operator that owes the net amount pays it with `settle`, which moves the
///         stablecoin directly from debtor to creditor. The contract never holds funds.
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

    address public owner;
    mapping(Operator => address) public accountOf;
    /// @notice Commission rate in basis points that the other operator pays to `seller`
    ///         on transfers of bookings `seller` sold. 0 = no commission.
    mapping(Operator => uint16) public commissionBps;

    mapping(bytes32 => SettlementEvent) private _events;
    mapping(bytes32 => Booking) private _bookings;
    mapping(uint256 => Period) private _periods;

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
    constructor(address token_, uint64 periodLength_, address vertt, address sbb, uint16 verttCommissionBps) {
        if (token_ == address(0) || vertt == address(0) || sbb == address(0)) revert ZeroAddress();
        if (vertt == sbb) revert SameAccount();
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
        if (account == accountOf[_other(operator)]) revert SameAccount();
        accountOf[operator] = account;
        emit OperatorAccountSet(operator, account);
    }

    function setCommission(Operator seller, uint16 bps) external onlyOwner {
        if (bps > MAX_BPS) revert InvalidBps();
        commissionBps[seller] = bps;
        emit CommissionSet(seller, bps);
    }

    // ------------------------------------------------------------------ write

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
    ) external returns (bytes32 key) {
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
        _book(booking, period, payer, amountRappen);

        emit SettlementEventRecorded(
            key, bookingId, seq, eventType, payer, amountRappen, refersToSeq, period, msg.sender
        );
    }

    /// @notice Pay the net amount of an ended period. Must be called by the debtor's
    ///         account after approving this contract for `tokenAmountOf(period)`. The
    ///         stablecoin goes directly from debtor to creditor. A period with a net of
    ///         zero can be marked settled by either operator without any transfer.
    function settle(uint32 period) external {
        if (period >= currentPeriod()) revert PeriodNotEnded(period);
        Period storage p = _periods[period];
        if (p.settled) revert PeriodAlreadySettled(period);

        Operator debtor = p.netRappen > 0 ? Operator.Vertt : Operator.SBB;
        uint256 amountRappen = p.netRappen >= 0 ? uint256(p.netRappen) : uint256(-p.netRappen);
        if (amountRappen == 0) {
            _operatorOf(msg.sender);
        } else if (msg.sender != accountOf[debtor]) {
            revert NotDebtor(debtor);
        }

        p.settled = true;
        p.settledAt = uint64(block.timestamp);
        totalSettledRappen += amountRappen;

        uint256 tokenAmount = amountRappen * unitsPerRappen;
        if (tokenAmount > 0) {
            bool ok = token.transferFrom(msg.sender, accountOf[_other(debtor)], tokenAmount);
            if (!ok) revert TransferFailed();
        }
        emit PeriodSettled(period, debtor, amountRappen, tokenAmount, msg.sender);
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

    /// @notice Stablecoin amount the debtor of `period` has to pay (and approve).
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

    function _book(Booking storage booking, uint32 period, Operator payer, uint64 amountRappen) private {
        int256 delta = payer == Operator.Vertt ? int256(uint256(amountRappen)) : -int256(uint256(amountRappen));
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
