"""Enumerations for the booking export (schema version 2).

Values match the JSON strings exactly, so ``Enum(value)`` parses them.
"""

from enum import StrEnum


class BookingSystem(StrEnum):
    """App the journey was sold in (the seller)."""

    VERTT = "vertt"
    SBB = "sbb"


class BookingStatus(StrEnum):
    PAID = "paid"
    CANCELLED = "cancelled"


class LoginMethod(StrEnum):
    APPLE = "apple"
    EMAIL = "email"
    GOOGLE = "google"
    SWISSPASS = "swisspass"


class Travelcard(StrEnum):
    NONE = "none"
    HALF = "half"  # Halbtax
    GA = "ga"  # Generalabonnement


class PaymentMethod(StrEnum):
    APPLE_PAY = "apple_pay"
    GOOGLE_PAY = "google_pay"
    INVOICE = "invoice"
    MASTERCARD = "mastercard"
    PAYPAL = "paypal"
    POSTFINANCE = "postfinance"
    TWINT = "twint"
    VISA = "visa"


class Operator(StrEnum):
    """Transport operator of a leg, and a business party in settlement."""

    VERTT = "Vertt"
    SBB = "SBB"


class Party(StrEnum):
    """Any payer or payee of a settlement event."""

    CUSTOMER = "customer"
    VERTT = "Vertt"
    SBB = "SBB"


class LegType(StrEnum):
    TRAIN = "train"
    VERTT_RIDE = "vertt_ride"


class SettlementEventType(StrEnum):
    B2C_PAYMENT = "b2c_payment"  # customer -> seller, whole journey
    B2B_TRANSFER = "b2b_transfer"  # seller -> other operator, its share
    COMMISSION = "commission"  # operator -> seller, sales commission
    REFUND = "refund"  # seller -> customer on cancellation
    REVERSAL = "reversal"  # undoes an earlier b2b_transfer / commission
