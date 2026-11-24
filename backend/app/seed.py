import argparse
import os
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.db.session import SessionLocal
from app.models import Category, Product, ProductVariant, Role, User

CATEGORIES = [
    ("Vegetables", "vegetables", "Fresh, seasonal vegetables from our fields.", "https://images.unsplash.com/photo-1540420773420-3366772f4999"),
    ("Fruits", "fruits", "A little sunshine in every bite.", "https://images.unsplash.com/photo-1490474418585-ba9bad8fd0ea"),
    ("Dairy", "dairy", "Fresh goodness from our farm.", "https://images.unsplash.com/photo-1563636619-e9143da7973b"),
]

PRODUCTS = [
    ("Fresh Tomatoes", "fresh-tomatoes", "Sun-ripened, full of flavour and picked at their best.", "Vegetables", 160, "1 kg", "photo-1546094096-0df4bcaaa337"),
    ("Field Carrots", "field-carrots", "Sweet, crisp carrots pulled fresh from the soil.", "Vegetables", 90, "1 kg", "photo-1445282768818-728615cc910a"),
    ("Fresh Apples", "fresh-apples", "Crisp, juicy apples selected for a perfect bite.", "Fruits", 120, "1 kg", "photo-1560806887-1e4cd0b6cbd6"),
    ("Farm Fresh Milk", "farm-fresh-milk", "Creamy goodness from our own dairy.", "Dairy", 65, "1 L", "photo-1563636619-e9143da7973b"),
    ("Sweet Oranges", "sweet-oranges", "Bright, fragrant citrus bursting with natural sweetness.", "Fruits", 95, "1 kg", "photo-1547514701-42782101795e"),
    ("Fresh Anjeer", "anjeer-figs", "Fresh Anjeer, sold in whole 1 kg units at ₹200 per kg.", "Fruits", 200, "1 kg", "photo-1490474418585-ba9bad8fd0ea"),
    ("Dried Anjeer", "dried-anjeer", "Dried Anjeer, sold in whole 1 kg units at ₹900 per kg.", "Fruits", 900, "1 kg", "photo-1490474418585-ba9bad8fd0ea"),
]


def seed_database(db: Session, *, catalog_only: bool = False) -> None:
    for name, slug, description, image in CATEGORIES:
        if not db.scalar(select(Category.id).where(Category.slug == slug)):
            db.add(Category(name=name, slug=slug, description=description, image=image, active=True))
    db.flush()
    for name, slug, description, category, price, weight, image_id in PRODUCTS:
        variant_price = price
        product_image = {
            "anjeer-figs": "/products/fresh-anjeer.jpg",
            "dried-anjeer": "/products/dried-anjeer.jpg",
        }.get(slug, f"https://images.unsplash.com/{image_id}?auto=format&fit=crop&w=900&q=85")
        existing_query = select(Product).where(Product.slug == slug)
        if slug == "anjeer-figs":
            existing_query = select(Product).where(Product.slug.in_(("anjeer-figs", "fresh-anjeer")))
        existing = db.scalar(existing_query)
        if existing:
            # These owner-confirmed Anjeer prices supersede the earlier Fresh Anjeer
            # listing. Leave unrelated catalogue entries and historical order snapshots alone.
            if slug not in {"anjeer-figs", "dried-anjeer"}:
                continue
            product = existing
            product.name = name
            product.description = description
            product.category = category
            product.price = price
            product.image = product_image
            product.active = True
            variants = db.scalars(select(ProductVariant).where(ProductVariant.product_id == product.id).order_by(ProductVariant.id)).all()
            if slug in {"anjeer-figs", "dried-anjeer"}:
                unit = next((variant for variant in variants if variant.weight.strip().casefold().replace(" ", "") in {"1kg", "1000g", "1000gm", "1000grams"}), None)
                if unit is None:
                    unit = ProductVariant(product_id=product.id, weight="1 kg", price=price, active=True)
                    db.add(unit)
                else:
                    unit.price = price
                    unit.active = True
                for variant in variants:
                    if variant.id != unit.id:
                        variant.active = False
                continue
            if variants:
                variants[0].weight = weight
                variants[0].price = variant_price
                variants[0].active = True
                for variant in variants[1:]:
                    variant.active = False
            else:
                db.add(ProductVariant(product_id=product.id, weight=weight, price=variant_price, active=True))
            continue
        product = Product(name=name, slug=slug, description=description, category=category,
                          price=price, image=product_image, active=True)
        db.add(product)
        db.flush()
        db.add(ProductVariant(product_id=product.id, weight=weight, price=variant_price, active=True))
    if not catalog_only:
        admin_email = os.getenv("SEED_ADMIN_EMAIL", "admin@sydneyfarms.example.com").lower()
        customer_email = os.getenv("SEED_CUSTOMER_EMAIL", "customer@sydneyfarms.example.com").lower()
        for email, name, role, password_env in [
            (admin_email, "Sydney Farms Admin", Role.admin, "SEED_ADMIN_PASSWORD"),
            (customer_email, "Sydney Farms Customer", Role.customer, "SEED_CUSTOMER_PASSWORD"),
        ]:
            if db.scalar(select(User.id).where(User.email == email)):
                continue
            password = os.getenv(password_env) or secrets.token_urlsafe(18)
            db.add(User(name=name, email=email, role=role, password_hash=hash_password(password)))
            print(f"Development {role.value}: {email} / {password}")
    db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed Sydney Farms development data.")
    parser.add_argument(
        "--catalog-only",
        action="store_true",
        help="Seed categories, products, and variants without development accounts.",
    )
    args = parser.parse_args()
    with SessionLocal() as db:
        seed_database(db, catalog_only=args.catalog_only)


if __name__ == "__main__":
    main()

