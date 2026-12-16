// SPDX-License-Identifier: MIT
pragma solidity >=0.8.24 <0.10.0;

/// @title Co2Registry
/// @notice Append-only on-chain record of the CO2 emitted by single rides (journey legs)
///         of intermodal Vertt x SBB bookings.
/// @dev    A ride is identified by (bookingId, legSeq), matching `booking.booking_id` and
///         `legs[].seq` in the booking export (schema v2). CO2 is stored in whole grams
///         as Solidity has no decimals.
///         Each reporter address is bound to one operator and may only record that
///         operator's rides. No customer data is written on chain.
contract Co2Registry {
    enum Operator {
        SBB,
        Vertt
    }

    enum LegType {
        Train,
        VerttRide
    }

    struct Ride {
        Operator operator;
        LegType legType;
        uint32 co2Grams;
        uint64 bookedAt; // unix seconds, from booking.booked_at
        uint64 recordedAt; // block timestamp of the write
        address reporter;
    }

    struct Reporter {
        bool active;
        Operator operator;
    }

    address public owner;

    mapping(address => Reporter) public reporters;
    mapping(bytes32 => Ride) private _rides;
    mapping(bytes32 => uint256) public bookingCo2Grams;
    mapping(Operator => uint256) public operatorCo2Grams;
    uint256 public rideCount;

    event RideRecorded(
        bytes32 indexed rideKey,
        string bookingId,
        uint8 legSeq,
        Operator indexed operator,
        LegType legType,
        uint32 co2Grams,
        uint64 bookedAt,
        address indexed reporter
    );
    event ReporterSet(address indexed account, Operator operator, bool active);
    event OwnershipTransferred(address indexed previousOwner, address indexed newOwner);

    error NotOwner();
    error NotReporter();
    error ZeroAddress();
    error EmptyBookingId();
    error InvalidLegSeq();
    error InvalidLegType(Operator operator, LegType legType);
    error RideAlreadyRecorded(bytes32 rideKey);
    error RideNotFound(bytes32 rideKey);

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }

    constructor() {
        owner = msg.sender;
        emit OwnershipTransferred(address(0), msg.sender);
    }

    // ------------------------------------------------------------------ admin

    function transferOwnership(address newOwner) external onlyOwner {
        if (newOwner == address(0)) revert ZeroAddress();
        emit OwnershipTransferred(owner, newOwner);
        owner = newOwner;
    }

    /// @notice Authorise (or revoke) an address to report rides for one operator.
    function setReporter(address account, Operator operator, bool active) external onlyOwner {
        if (account == address(0)) revert ZeroAddress();
        reporters[account] = Reporter({active: active, operator: operator});
        emit ReporterSet(account, operator, active);
    }

    // ------------------------------------------------------------------ write

    /// @notice Write the CO2 of one ride on chain. Each ride can be recorded once.
    /// @param bookingId Export `booking.booking_id`, e.g. "BK-683206".
    /// @param legSeq    Export `legs[].seq` (starts at 1).
    /// @param legType   Train (SBB) or VerttRide (Vertt); must match the reporter's operator.
    /// @param co2Grams  Export `legs[].co2_kg` * 1000.
    /// @param bookedAt  Export `booking.booked_at` as unix seconds.
    function recordRide(string calldata bookingId, uint8 legSeq, LegType legType, uint32 co2Grams, uint64 bookedAt)
        external
        returns (bytes32 rideKey)
    {
        Reporter memory reporter = reporters[msg.sender];
        if (!reporter.active) revert NotReporter();
        if (bytes(bookingId).length == 0) revert EmptyBookingId();
        if (legSeq == 0) revert InvalidLegSeq();
        if (legType != _legTypeOf(reporter.operator)) revert InvalidLegType(reporter.operator, legType);

        rideKey = rideKeyOf(bookingId, legSeq);
        if (_rides[rideKey].reporter != address(0)) revert RideAlreadyRecorded(rideKey);

        _rides[rideKey] = Ride({
            operator: reporter.operator,
            legType: legType,
            co2Grams: co2Grams,
            bookedAt: bookedAt,
            recordedAt: uint64(block.timestamp),
            reporter: msg.sender
        });
        bookingCo2Grams[keccak256(bytes(bookingId))] += co2Grams;
        operatorCo2Grams[reporter.operator] += co2Grams;
        rideCount++;

        emit RideRecorded(rideKey, bookingId, legSeq, reporter.operator, legType, co2Grams, bookedAt, msg.sender);
    }

    // ------------------------------------------------------------------ read

    function rideKeyOf(string calldata bookingId, uint8 legSeq) public pure returns (bytes32) {
        return keccak256(abi.encode(bookingId, legSeq));
    }

    function isRecorded(string calldata bookingId, uint8 legSeq) external view returns (bool) {
        return _rides[rideKeyOf(bookingId, legSeq)].reporter != address(0);
    }

    function getRide(string calldata bookingId, uint8 legSeq) external view returns (Ride memory ride) {
        bytes32 key = rideKeyOf(bookingId, legSeq);
        ride = _rides[key];
        if (ride.reporter == address(0)) revert RideNotFound(key);
    }

    /// @notice Sum of all recorded rides of a booking (compare with export `summary.co2_kg.total`).
    function co2OfBooking(string calldata bookingId) external view returns (uint256) {
        return bookingCo2Grams[keccak256(bytes(bookingId))];
    }

    function _legTypeOf(Operator operator) private pure returns (LegType) {
        return operator == Operator.SBB ? LegType.Train : LegType.VerttRide;
    }
}
