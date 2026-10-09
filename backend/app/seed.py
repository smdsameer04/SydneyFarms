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
    ("Fresh Tomatoes", "fresh-tomatoes", "Sun-ripened, full of flavour and picked at their best.", "Vegetables", 80, "500 g", 42, "photo-1546094096-0df4bcaaa337"),
    ("Fresh Spinach", "fresh-spinach", "Tender, nutrient-rich leaves picked fresh from the field.", "Vegetables", 60, "250 g", 30, "photo-1576045057995-568f588f82fb"),
    ("Field Carrots", "field-carrots", "Sweet, crisp carrots pulled fresh from the soil.", "Vegetables", 45, "500 g", 26, "photo-1445282768818-728615cc910a"),
    ("Fresh Apples", "fresh-apples", "Crisp, juicy apples selected for a perfect bite.", "Fruits", 120, "1 kg", 18, "photo-1560806887-1e4cd0b6cbd6"),
    ("Fresh Green Beans", "fresh-green-beans", "Bright green beans with a satisfying farm-fresh crunch.", "Vegetables", 70, "250 g", 22, "photo-1567375698348-5d9d5ae99de0"),
    ("Farm Fresh Milk", "farm-fresh-milk", "Creamy goodness from our own dairy.", "Dairy", 65, "1 L", 16, "photo-1563636619-e9143da7973b"),
    ("Sweet Oranges", "sweet-oranges", "Bright, fragrant citrus bursting with natural sweetness.", "Fruits", 95, "1 kg", 35, "photo-1547514701-42782101795e"),
]


def seed_database(db: Session, *, catalog_only: bool = False) -> None:
    for name, slug, description, image in CATEGORIES:
        if not db.scalar(select(Category.id).where(Category.slug == slug)):
            db.add(Category(name=name, slug=slug, description=description, image=image, active=True))
    db.flush()
    for name, slug, description, category, price, weight, stock, image_id in PRODUCTS:
        if db.scalar(select(Product.id).where(Product.slug == slug)):
            continue
        product = Product(name=name, slug=slug, description=description, category=category,
                          price=price, stock=stock, image=f"https://images.unsplash.com/{image_id}?auto=format&fit=crop&w=900&q=85", active=True)
        db.add(product)
        db.flush()
        db.add(ProductVariant(product_id=product.id, weight=weight, price=price, stock=stock, active=True))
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

