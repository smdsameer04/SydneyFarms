"""Backend-authoritative serviceability and fixed delivery pricing."""
from dataclasses import dataclass
from decimal import Decimal
import re

from app.core.config import get_settings

ZERO = Decimal("0.00")
DELIVERY_CHARGE = Decimal("120.00")
FREE_DELIVERY_ABOVE = Decimal("2000.00")
INDIA = {"india", "in"}


class DeliveryRuleUnavailable(ValueError):
    """Address serviceability has not been confirmed."""


@dataclass(frozen=True)
class DeliveryQuote:
    charge: Decimal
    note: str | None = None


@dataclass(frozen=True)
class DeliveryItem:
    slug: str
    category: str
    weight: str
    quantity: int
    subtotal: Decimal


def _pin_is_in(pin: str, configured: list[str], label: str) -> None:
    if not re.fullmatch(r"\d{6}", pin.strip()):
        raise DeliveryRuleUnavailable("Enter a valid six-digit delivery PIN code.")
    if not configured:
        raise DeliveryRuleUnavailable(f"{label} serviceability has not been configured yet.")
    if pin.strip() not in configured:
        raise DeliveryRuleUnavailable(f"Delivery is not currently confirmed for PIN code {pin.strip()}.")


def check_product_serviceability(slug: str, category: str, *, postal_code: str, city: str = "",
                                 state: str = "", country: str = "India") -> str:
    """Check only against explicitly configured serviceability data."""
    settings = get_settings()
    if country.strip().casefold() not in INDIA:
        raise DeliveryRuleUnavailable("Sydney Farms currently accepts delivery addresses in India only.")
    normalized_category = category.strip().casefold()
    if slug in {"anjeer-figs", "fresh-anjeer"}:
        _pin_is_in(postal_code, settings.fresh_anjeer_serviceable_pin_codes, "Fresh Anjeer")
        return "Fresh Anjeer delivery is available for this configured serviceable PIN code."
    if slug == "dried-anjeer":
        _pin_is_in(postal_code, settings.dried_anjeer_serviceable_pin_codes, "Dried Anjeer")
        return "Dried Anjeer delivery is available for this configured courier PIN code."
    if slug == "farm-fresh-milk" or normalized_category == "vegetables":
        if city.strip().casefold() != "kurnool" or state.strip().casefold() not in {"andhra pradesh", "ap"}:
            raise DeliveryRuleUnavailable("Milk and Vegetables can be delivered only within Kurnool city.")
        _pin_is_in(postal_code, settings.kurnool_city_pin_codes, "Kurnool city")
    return "Delivery is available for this address, subject to configured serviceability."


def _is_one_kg(weight: str) -> bool:
    return weight.strip().casefold().replace(" ", "") in {"1kg", "1000g", "1000gm", "1000grams"}


def calculate_delivery(items: list[DeliveryItem], *, subtotal: Decimal, country: str,
                       state: str, city: str, postal_code: str) -> DeliveryQuote:
    """Validate the existing serviceability rules and apply the fixed charge."""
    if not items:
        return DeliveryQuote(ZERO)
    slugs = {item.slug for item in items}
    fresh_slugs = {"anjeer-figs", "fresh-anjeer"}
    has_fresh = bool(slugs & fresh_slugs)
    has_dried = "dried-anjeer" in slugs
    has_local = any(item.slug == "farm-fresh-milk" or item.category.strip().casefold() == "vegetables" for item in items)
    if has_local and (has_fresh or has_dried or len(items) > sum(
            1 for item in items if item.slug == "farm-fresh-milk" or item.category.strip().casefold() == "vegetables")):
        raise DeliveryRuleUnavailable("Delivery charges for mixed local and other products have not been finalized.")
    if (has_fresh or has_dried) and any(item.slug not in fresh_slugs | {"dried-anjeer"} for item in items):
        raise DeliveryRuleUnavailable("Delivery charges for Anjeer combined with other products have not been finalized.")

    if has_fresh:
        if country.strip().casefold() not in INDIA:
            raise DeliveryRuleUnavailable("Fresh Anjeer delivery is currently available within India only.")
        if any(not _is_one_kg(item.weight) for item in items if item.slug in fresh_slugs):
            raise DeliveryRuleUnavailable("Fresh Anjeer is sold in whole 1 kg units only.")
        _pin_is_in(postal_code, get_settings().fresh_anjeer_serviceable_pin_codes, "Fresh Anjeer")
    if has_dried:
        if country.strip().casefold() not in INDIA:
            raise DeliveryRuleUnavailable("Dried Anjeer delivery is currently available within India only.")
        if any(not _is_one_kg(item.weight) for item in items if item.slug == "dried-anjeer"):
            raise DeliveryRuleUnavailable("Dried Anjeer is sold in whole 1 kg units only.")
        _pin_is_in(postal_code, get_settings().dried_anjeer_serviceable_pin_codes, "Dried Anjeer")
    if has_local:
        for item in items:
            if item.slug == "farm-fresh-milk" or item.category.strip().casefold() == "vegetables":
                check_product_serviceability(item.slug, item.category, postal_code=postal_code,
                                             city=city, state=state, country=country)

    charge = ZERO if subtotal > FREE_DELIVERY_ABOVE else DELIVERY_CHARGE
    note = "Free delivery unlocked." if charge == ZERO else "₹120 delivery applies to orders of ₹2,000 or less."
    return DeliveryQuote(charge, note)
