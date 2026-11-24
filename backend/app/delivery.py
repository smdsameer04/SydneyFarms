"""Backend-authoritative delivery eligibility and price calculation.

PIN-code lists are owner-supplied configuration. Empty lists fail closed so the
application never claims courier serviceability that has not been verified.
"""
from dataclasses import dataclass
from decimal import Decimal
import re

from app.core.config import get_settings

ZERO = Decimal("0.00")
LEGACY_FREE_DELIVERY_AT = Decimal("499.00")
LEGACY_DELIVERY_CHARGE = Decimal("40.00")
INDIA = {"india", "in"}


class DeliveryRuleUnavailable(ValueError):
    """The business has not finalized a shipping rule or serviceability list."""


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
    if slug == "anjeer-figs":
        _pin_is_in(postal_code, settings.fresh_anjeer_serviceable_pin_codes, "Fresh Anjeer")
        return "Fresh Anjeer delivery is available for this configured serviceable PIN code."
    if slug == "dried-anjeer":
        _pin_is_in(postal_code, settings.dried_anjeer_serviceable_pin_codes, "Dried Anjeer")
        return "Dried Anjeer delivery is available for this configured serviceable PIN code."
    if slug == "farm-fresh-milk" or normalized_category == "vegetables":
        if city.strip().casefold() != "kurnool" or state.strip().casefold() not in {"andhra pradesh", "ap"}:
            raise DeliveryRuleUnavailable("Milk and Vegetables can be delivered only within Kurnool city.")
        _pin_is_in(postal_code, settings.kurnool_city_pin_codes, "Kurnool city")
        return "Delivery is available for this configured Kurnool city PIN code."
    raise DeliveryRuleUnavailable("PIN-code serviceability has not been configured for this product.")


def _weight_in_kg(weight: str) -> Decimal:
    normalized = weight.strip().casefold().replace(" ", "")
    if normalized in {"0.5kg", "500g", "500gm", "500grams"}:
        return Decimal("0.5")
    if normalized in {"1kg", "1000g", "1000gm", "1000grams"}:
        return Decimal("1")
    raise DeliveryRuleUnavailable("Fresh Anjeer must be ordered in 0.5 kg increments.")


def calculate_delivery(items: list[DeliveryItem], *, subtotal: Decimal, country: str,
                       state: str, city: str, postal_code: str) -> DeliveryQuote:
    """Calculate backend shipping from current product/variant data and address."""
    settings = get_settings()
    slugs = {item.slug for item in items}
    has_fresh = "anjeer-figs" in slugs
    has_dried = "dried-anjeer" in slugs
    has_other = any(item.slug not in {"anjeer-figs", "dried-anjeer"} for item in items)
    has_milk_or_vegetable = any(
        item.slug == "farm-fresh-milk" or item.category.strip().casefold() == "vegetables"
        for item in items
    )

    if has_milk_or_vegetable:
        for item in items:
            if item.slug == "farm-fresh-milk" or item.category.strip().casefold() == "vegetables":
                message = check_product_serviceability(item.slug, item.category, postal_code=postal_code,
                                                       city=city, state=state, country=country)
        if has_fresh or has_dried or any(item.slug not in {"farm-fresh-milk"} and item.category.strip().casefold() != "vegetables" for item in items):
            raise DeliveryRuleUnavailable("Delivery charges for mixed local and other products have not been finalized.")
        return DeliveryQuote(ZERO if subtotal >= LEGACY_FREE_DELIVERY_AT else LEGACY_DELIVERY_CHARGE,
                             "Kurnool city delivery only.")

    if has_fresh or has_dried:
        if has_other:
            raise DeliveryRuleUnavailable("Delivery charges for Anjeer combined with other products have not been finalized.")
        if country.strip().casefold() not in INDIA:
            raise DeliveryRuleUnavailable("Anjeer delivery is currently available within India only.")
        if has_fresh:
            fresh_items = [item for item in items if item.slug == "anjeer-figs"]
            total_kg = sum((_weight_in_kg(item.weight) * item.quantity for item in fresh_items), Decimal("0"))
            if total_kg < Decimal("2"):
                raise DeliveryRuleUnavailable("Fresh Anjeer has a 2 kg minimum order. Select 2 kg or more in 0.5 kg increments.")
            _pin_is_in(postal_code, settings.fresh_anjeer_serviceable_pin_codes, "Fresh Anjeer")
            if has_dried:
                _pin_is_in(postal_code, settings.dried_anjeer_serviceable_pin_codes, "Dried Anjeer")
                if subtotal == Decimal("1000.00"):
                    charge = settings.combined_delivery_exact_1000
                elif subtotal == Decimal("2000.00"):
                    charge = settings.combined_delivery_exact_2000
                elif subtotal > Decimal("2000.00"):
                    charge = ZERO
                elif subtotal > Decimal("1000.00"):
                    charge = Decimal("150.00")
                else:
                    charge = None
                if charge is None:
                    raise DeliveryRuleUnavailable("Combined Anjeer delivery for this exact order value has not been finalized.")
                return DeliveryQuote(charge, "One delivery charge applies to this combined Anjeer order.")
            return DeliveryQuote(Decimal("120.00"), "Subject to configured Fresh Anjeer serviceability.")

        _pin_is_in(postal_code, settings.dried_anjeer_serviceable_pin_codes, "Dried Anjeer")
        if subtotal == Decimal("1000.00"):
            charge = settings.dried_delivery_exact_1000
        elif subtotal == Decimal("2000.00"):
            charge = settings.dried_delivery_exact_2000
        elif subtotal > Decimal("2000.00"):
            charge = ZERO
        elif subtotal > Decimal("1000.00"):
            charge = Decimal("150.00")
        else:
            charge = None
        if charge is None:
            raise DeliveryRuleUnavailable("Dried Anjeer delivery for this exact order value has not been finalized.")
        return DeliveryQuote(charge, "Subject to configured courier serviceability.")

    return DeliveryQuote(ZERO if subtotal == ZERO or subtotal >= LEGACY_FREE_DELIVERY_AT else LEGACY_DELIVERY_CHARGE)
