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

    struct Leg {
        uint8 seq;
        LegType legType;
        uint32 co2Grams;
    }

    struct Signature {
        uint8 v;
        bytes32 r;
        bytes32 s;
    }

    struct Journey {
        uint64 bookedAt;
        Leg[] legs;
        Signature[] signatures;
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
    address public settlementRegistry;
    mapping(bytes32 => bytes32) private _journeyHashes;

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

    error InvalidJourney();
    error SettlementOnly();
    error AlreadyLinked();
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

    /// @notice Permanently switch a fresh registry from standalone to settlement-only reporting.
    function linkSettlement(address registry) external onlyOwner {
        if (registry.code.length == 0) revert ZeroAddress();
        if (settlementRegistry != address(0) || rideCount != 0) revert AlreadyLinked();
        settlementRegistry = registry;
    }

    /// @notice Each leg's reporter signs the complete ordered journey, including its length.
    /// The chain and registry address scope signatures to this deployment.
    function recordJourney(string calldata bookingId, Journey calldata journey) external {
        if (msg.sender != settlementRegistry) revert SettlementOnly();
        uint256 count = journey.legs.length;
        if (count == 0 || count != journey.signatures.length) revert InvalidJourney();
        bytes32 bookingKey = keccak256(bytes(bookingId));
        bytes32 manifest = keccak256(abi.encode(block.chainid, address(this), bookingId, journey.bookedAt, journey.legs));
        // Later settlement adjustments for the same booking must reuse the original journey.
        if (_journeyHashes[bookingKey] == manifest) return;
        if (_journeyHashes[bookingKey] != bytes32(0)) revert InvalidJourney();

        bytes32 digest = keccak256(abi.encodePacked("\x19Ethereum Signed Message:\n32", manifest));
        for (uint256 i; i < count; ++i) {
            Leg calldata leg = journey.legs[i];
            if (leg.seq != i + 1) revert InvalidLegSeq();
            Signature calldata sig = journey.signatures[i];
            address reporter = ecrecover(digest, sig.v, sig.r, sig.s);
            _recordRide(bookingId, leg.seq, leg.legType, leg.co2Grams, journey.bookedAt, reporter);
        }
        _journeyHashes[bookingKey] = manifest;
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
        if (settlementRegistry != address(0)) revert SettlementOnly();
        return _recordRide(bookingId, legSeq, legType, co2Grams, bookedAt, msg.sender);
    }

    function _recordRide(string calldata bookingId, uint8 legSeq, LegType legType, uint32 co2Grams,
                         uint64 bookedAt, address account) private returns (bytes32 rideKey) {
        Reporter memory reporter = reporters[account];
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
            reporter: account
        });
        bookingCo2Grams[keccak256(bytes(bookingId))] += co2Grams;
        operatorCo2Grams[reporter.operator] += co2Grams;
        rideCount++;

        emit RideRecorded(rideKey, bookingId, legSeq, reporter.operator, legType, co2Grams, bookedAt, account);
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
