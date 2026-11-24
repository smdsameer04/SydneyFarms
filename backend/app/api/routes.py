import secrets
import hashlib
import hmac
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.auth import (CSRF_COOKIE, clear_session, csrf_cookie_options, csrf_token, get_current_user,
                      hash_password, issue_session, require_admin, require_csrf, verify_password)
from app.core.config import get_settings
from app.db.session import get_db
from app.delivery import DeliveryItem, DeliveryRuleUnavailable, calculate_delivery, check_product_serviceability
from app.email_service import notify_contact_admin, notify_order_status
from app.models import (Cart, CartItem, Category, ContactMessage, EmailNotification, Order, OrderItem, OrderStatus, PhoneOtpChallenge,
                        PaymentStatus, Product, ProductVariant, Review, ReviewStatus, Role, User)
from app.reservations import release_order_reservation
from app.security import public_route_limit
from app.schemas import (CartItemAdd, CartItemUpdate, CartLineOut, CartOut, CategoryInput, CategoryOut,
                         ContactCreate, ContactOut, ContactStatusInput, LoginInput, OtpRequestInput, OtpVerifyInput, OrderOut,
                         OrderStatusInput, PageProducts, ProductInput, ProductOut, ReviewCreate,
                         ReviewOut, ReviewStatusInput, ShippingInput, DeliveryQuoteOut, DeliveryCheckInput,
                         DeliveryCheckOut, AuthOut, UserCreate, UserOut)

router = APIRouter(prefix="/api")
admin_router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
ZERO = Decimal("0.00")
FREE_DELIVERY_ABOVE = Decimal("2000.00")
DELIVERY_CHARGE = Decimal("120.00")
BLOCKED_CATEGORIES = {"grains", "farm essentials", "farm-essentials", "organic"}


def _safe_category(value: str) -> str:
    if value.strip().casefold() in BLOCKED_CATEGORIES:
        raise HTTPException(status_code=422, detail="This category is not supported")
    return value


def _validate_catalogue_product(payload: ProductInput) -> None:
    fixed = {"anjeer-figs": Decimal("200.00"), "fresh-anjeer": Decimal("200.00"), "dried-anjeer": Decimal("900.00")}
    expected = fixed.get(payload.slug)
    if expected is None:
        return
    variants = [variant for variant in payload.variants if variant.active]
    valid_weight = lambda value: value.strip().casefold().replace(" ", "") in {"1kg", "1000g", "1000gm", "1000grams"}
    if payload.price != expected or len(variants) != 1 or not valid_weight(variants[0].weight) or variants[0].price != expected:
        raise HTTPException(status_code=422, detail=f"{payload.name} must be sold as one 1 kg unit at ₹{expected}/kg.")


def _validate_catalogue_variant(product: Product, variant: ProductVariant) -> None:
    expected = {"anjeer-figs": Decimal("200.00"), "fresh-anjeer": Decimal("200.00"),
                "dried-anjeer": Decimal("900.00")}.get(product.slug)
    if expected is None:
        return
    weight = variant.weight.strip().casefold().replace(" ", "")
    if weight not in {"1kg", "1000g", "1000gm", "1000grams"} or variant.price != expected or product.price != expected:
        raise HTTPException(status_code=409, detail=f"{product.name} is sold in whole 1 kg units at ₹{expected}/kg. Refresh your cart.")


def _make_product(db: Session, payload: ProductInput) -> Product:
    _validate_catalogue_product(payload)
    _safe_category(payload.category)
    data = payload.model_dump(exclude={"variants"})
    product = Product(**data)
    db.add(product)
    db.flush()
    variants = payload.variants or [{"weight": "Standard", "price": payload.price, "active": True}]
    for variant in variants:
        db.add(ProductVariant(product_id=product.id, **(variant.model_dump() if hasattr(variant, "model_dump") else variant)))
    db.commit()
    db.refresh(product)
    return product


def _cart_for(db: Session, user: User) -> Cart:
    cart = db.execute(select(Cart).where(Cart.user_id == user.id).options(joinedload(Cart.items))).unique().scalar_one_or_none()
    if not cart:
        cart = Cart(user_id=user.id)
        db.add(cart)
        db.commit()
        db.refresh(cart)
    return cart


def _cart_output(cart: Cart) -> CartOut:
    lines = []
    subtotal = ZERO
    for row in cart.items:
        price = row.variant.price
        line = price * row.quantity
        subtotal += line
        lines.append(CartLineOut(id=row.id, product_id=row.product_id, variant_id=row.variant_id,
            product_name=row.product.name, slug=row.product.slug, image=row.product.image,
            weight=row.variant.weight, quantity=row.quantity, price=price, subtotal=line))
    delivery = ZERO if subtotal == ZERO or subtotal > FREE_DELIVERY_ABOVE else DELIVERY_CHARGE
    return CartOut(id=cart.id, items=lines, subtotal=subtotal, delivery_charge=delivery,
                   total=subtotal + delivery if delivery is not None else None)


@router.get("/health")
def health():
    """Liveness only: confirms that the API process is responding."""
    return {"status": "ok"}


@router.get("/ready")
def readiness(db: Session = Depends(get_db)):
    """Readiness: confirm that the service can reach its configured database."""
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=503, detail="Database is not ready") from exc
    return {"status": "ready", "database": "available"}


@router.get("/auth/csrf")
def get_csrf_token(request: Request, response: Response):
    token = csrf_token()
    response.set_cookie(CSRF_COOKIE, token, httponly=False, **csrf_cookie_options(request))
    return {"csrf_token": token}


@router.post("/auth/register", response_model=AuthOut, status_code=201,
             dependencies=[Depends(public_route_limit("registration"))])
def register(payload: UserCreate, request: Request, response: Response, _: str = Depends(require_csrf), db: Session = Depends(get_db)):
    email = payload.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(name=payload.name, email=email, phone=payload.phone, password_hash=hash_password(payload.password), role=Role.customer)
    db.add(user)
    db.commit()
    db.refresh(user)
    issue_session(request, response, user)
    return AuthOut(user=user)


@router.post("/auth/login", response_model=AuthOut, dependencies=[Depends(public_route_limit("login"))])
def login(payload: LoginInput, request: Request, response: Response, _: str = Depends(require_csrf), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == payload.email.lower()))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Email or password is incorrect", headers={"WWW-Authenticate": "Bearer"})
    issue_session(request, response, user)
    return AuthOut(user=user)


def _normalize_indian_phone(value: str) -> str | None:
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10:
        digits = "91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    return None


def _otp_digest(secret: str, value: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def _send_sms_otp(phone: str, code: str) -> None:
    """Deliver OTP using Twilio; credentials and response bodies are never logged."""
    import httpx

    settings = get_settings()
    if not all((settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_from_number,
                settings.otp_hmac_secret)):
        raise RuntimeError("SMS OTP provider is not configured")
    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Messages.json"
    try:
        response = httpx.post(url, auth=(settings.twilio_account_sid, settings.twilio_auth_token),
                              data={"To": phone, "From": settings.twilio_from_number,
                                    "Body": f"Your Sydney Farms sign-in code is {code}. It expires in 5 minutes."},
                              timeout=10)
        response.raise_for_status()
    except Exception as exc:
        raise RuntimeError("SMS OTP delivery failed") from exc


@router.post("/auth/otp/request", status_code=202,
             dependencies=[Depends(public_route_limit("otp"))])
def request_phone_otp(payload: OtpRequestInput, request: Request, _: str = Depends(require_csrf),
                      db: Session = Depends(get_db)):
    settings = get_settings()
    phone = _normalize_indian_phone(payload.phone)
    if not phone:
        raise HTTPException(status_code=422, detail="Enter a valid Indian mobile number.")
    if not all((settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_from_number,
                settings.otp_hmac_secret)):
        raise HTTPException(status_code=503, detail="Mobile sign-in is temporarily unavailable.")

    phone_hash = _otp_digest(settings.otp_hmac_secret, phone)
    recent = db.scalar(select(PhoneOtpChallenge).where(PhoneOtpChallenge.phone_hash == phone_hash).with_for_update())
    generic = {"detail": "If this number has an account, a sign-in code will be sent.", "cooldown_seconds": 60}
    if recent and recent.created_at:
        created_at = recent.created_at.replace(tzinfo=timezone.utc) if recent.created_at.tzinfo is None else recent.created_at
        if created_at > datetime.now(timezone.utc) - timedelta(seconds=60):
            return {"challenge_id": recent.id, **generic}
        if recent.consumed_at is None:
            recent.consumed_at = datetime.now(timezone.utc)

    candidates = db.scalars(select(User).where(User.phone.is_not(None))).all()
    matches = [user for user in candidates if user.role == Role.customer and _normalize_indian_phone(user.phone or "") == phone]
    if len(matches) != 1:
        return {"challenge_id": str(uuid.uuid4()), **generic}

    now = datetime.now(timezone.utc)
    code = f"{secrets.randbelow(1_000_000):06d}"
    if recent:
        recent.user_id = matches[0].id
        recent.code_hash = _otp_digest(settings.otp_hmac_secret, f"{phone}:{code}")
        recent.expires_at = now + timedelta(minutes=5)
        recent.attempts = 0
        recent.consumed_at = None
        recent.created_at = now
        challenge = recent
    else:
        challenge = PhoneOtpChallenge(user_id=matches[0].id, phone_hash=phone_hash,
                                     code_hash=_otp_digest(settings.otp_hmac_secret, f"{phone}:{code}"),
                                     expires_at=now + timedelta(minutes=5), created_at=now)
        db.add(challenge)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Concurrent first-time requests can race the unique phone-hash row;
        # only the transaction that created the row is allowed to send.
        return {"challenge_id": str(uuid.uuid4()), **generic}
    try:
        _send_sms_otp(phone, code)
    except RuntimeError:
        # Keep a failed-send challenge unusable and avoid logging provider details.
        challenge.consumed_at = datetime.now(timezone.utc)
        db.commit()
        raise HTTPException(status_code=503, detail="The sign-in code could not be sent. Please try again later.")
    return {"challenge_id": challenge.id, **generic}


@router.post("/auth/otp/verify", response_model=AuthOut,
             dependencies=[Depends(public_route_limit("otp"))])
def verify_phone_otp(payload: OtpVerifyInput, request: Request, response: Response,
                     _: str = Depends(require_csrf), db: Session = Depends(get_db)):
    settings = get_settings()
    challenge = db.scalar(select(PhoneOtpChallenge).where(PhoneOtpChallenge.id == payload.challenge_id).with_for_update())
    now = datetime.now(timezone.utc)
    if not challenge:
        raise HTTPException(status_code=401, detail="The code is invalid or expired. Request a new code.")
    if challenge.consumed_at is not None:
        raise HTTPException(status_code=409, detail="This code has already been used. Request a new code.")
    expires_at = challenge.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise HTTPException(status_code=401, detail="The code has expired. Request a new code.")
    if challenge.attempts >= 5:
        raise HTTPException(status_code=429, detail="Too many incorrect codes. Request a new code.")
    candidates = db.scalars(select(User).where(User.id == challenge.user_id)).all()
    # Recompute using the account's normalized number; only the keyed digest is stored.
    user = candidates[0] if candidates else None
    phone = _normalize_indian_phone(user.phone or "") if user else None
    expected = _otp_digest(settings.otp_hmac_secret or "", f"{phone}:{payload.code}") if phone else ""
    if not user or not phone or not hmac.compare_digest(expected, challenge.code_hash):
        challenge.attempts += 1
        db.commit()
        raise HTTPException(status_code=401, detail="The code is invalid or expired.")
    challenge.consumed_at = now
    db.commit()
    issue_session(request, response, user)
    return AuthOut(user=user)


@router.get("/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@router.get("/categories", response_model=list[CategoryOut])
def categories(db: Session = Depends(get_db)):
    return db.scalars(select(Category).where(Category.active.is_(True)).order_by(Category.name)).all()


@router.get("/products", response_model=PageProducts)
def products(q: str | None = None, category: str | None = None, min_price: Decimal | None = Query(default=None, ge=0),
             max_price: Decimal | None = Query(default=None, ge=0), available: bool = False,
             sort: str = "featured", page: int = Query(default=1, ge=1), page_size: int = Query(default=12, ge=1, le=100),
             db: Session = Depends(get_db)):
    stmt = select(Product).options(joinedload(Product.variants)).where(Product.active.is_(True))
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(Product.name.ilike(like), Product.description.ilike(like)))
    if category:
        stmt = stmt.where(Product.category == _safe_category(category))
    if min_price is not None:
        stmt = stmt.where(Product.price >= min_price)
    if max_price is not None:
        stmt = stmt.where(Product.price <= max_price)
    if available:
        stmt = stmt.where(select(ProductVariant.id).where(
            ProductVariant.product_id == Product.id, ProductVariant.active.is_(True)).exists())
    sort_columns = {"price_asc": Product.price.asc(), "price_desc": Product.price.desc(), "name": Product.name.asc(), "newest": Product.created_at.desc()}
    if sort in sort_columns:
        stmt = stmt.order_by(sort_columns[sort])
    else:
        stmt = stmt.order_by(Product.name.asc())
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)).unique().all()
    return PageProducts(items=rows, total=total, page=page, page_size=page_size)


@router.get("/products/slug/{slug}", response_model=ProductOut)
def product_by_slug(slug: str, db: Session = Depends(get_db)):
    product = db.execute(select(Product).options(joinedload(Product.variants)).where(Product.slug == slug, Product.active.is_(True))).unique().scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


@router.get("/products/{product_id}", response_model=ProductOut)
def product_by_id(product_id: str, db: Session = Depends(get_db)):
    product = db.execute(select(Product).options(joinedload(Product.variants)).where(Product.id == product_id, Product.active.is_(True))).unique().scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


@router.post("/auth/logout")
def logout(request: Request, response: Response, user: User = Depends(get_current_user)):
    clear_session(request, response)
    return {"detail": "Signed out"}


@router.get("/cart", response_model=CartOut)
def get_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = _cart_for(db, user)
    cart = db.execute(select(Cart).where(Cart.id == cart.id).options(joinedload(Cart.items).joinedload(CartItem.product), joinedload(Cart.items).joinedload(CartItem.variant)).execution_options(populate_existing=True)).unique().scalar_one()
    return _cart_output(cart)


@router.post("/delivery/quote", response_model=DeliveryQuoteOut)
def delivery_quote(payload: ShippingInput, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = _cart_for(db, user)
    cart = db.execute(select(Cart).where(Cart.id == cart.id).options(
        joinedload(Cart.items).joinedload(CartItem.product),
        joinedload(Cart.items).joinedload(CartItem.variant),
    ).execution_options(populate_existing=True)).unique().scalar_one()
    if not cart.items:
        raise HTTPException(status_code=400, detail="Your cart is empty")
    if any(not row.product.active or not row.variant.active for row in cart.items):
        raise HTTPException(status_code=409, detail="A product in your cart is no longer available")
    subtotal = sum((row.variant.price * row.quantity for row in cart.items), ZERO)
    try:
        quote = calculate_delivery(
            [DeliveryItem(row.product.slug, row.product.category, row.variant.weight, row.quantity,
                          row.variant.price * row.quantity) for row in cart.items],
            subtotal=subtotal, country=payload.country, state=payload.state,
            city=payload.city, postal_code=payload.postal_code,
        )
    except DeliveryRuleUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DeliveryQuoteOut(subtotal=subtotal, delivery_charge=quote.charge,
                            total=subtotal + quote.charge, note=quote.note)


@router.post("/delivery/check", response_model=DeliveryCheckOut)
def delivery_check(payload: DeliveryCheckInput, db: Session = Depends(get_db)):
    product = db.scalar(select(Product).where(Product.slug == payload.slug, Product.active.is_(True)))
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    try:
        message = check_product_serviceability(payload.slug, product.category, postal_code=payload.postal_code,
                                               city=payload.city, state=payload.state, country=payload.country)
    except DeliveryRuleUnavailable as exc:
        return DeliveryCheckOut(eligible=False, message=str(exc))
    return DeliveryCheckOut(eligible=True, message=message)


@router.post("/cart/items", response_model=CartOut)
def add_cart_item(payload: CartItemAdd, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    variant = db.scalar(select(ProductVariant).options(joinedload(ProductVariant.product)).where(ProductVariant.id == payload.variant_id, ProductVariant.active.is_(True)))
    if not variant or not variant.product.active or variant.product_id != payload.product_id:
        raise HTTPException(status_code=404, detail="Available product variant not found")
    _validate_catalogue_variant(variant.product, variant)
    cart = _cart_for(db, user)
    row = db.scalar(select(CartItem).where(CartItem.cart_id == cart.id, CartItem.variant_id == variant.id))
    quantity = (row.quantity if row else 0) + payload.quantity
    if row:
        row.quantity = quantity
        row.price = variant.price
    else:
        db.add(CartItem(cart_id=cart.id, product_id=variant.product_id, variant_id=variant.id, quantity=quantity, price=variant.price))
    db.commit()
    return get_cart(user=user, db=db)


@router.put("/cart/items/{item_id}", response_model=CartOut)
def update_cart_item(item_id: str, payload: CartItemUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = _cart_for(db, user)
    row = db.scalar(select(CartItem).where(CartItem.id == item_id, CartItem.cart_id == cart.id).options(joinedload(CartItem.variant), joinedload(CartItem.product)))
    if not row:
        raise HTTPException(status_code=404, detail="Cart item not found")
    _validate_catalogue_variant(row.product, row.variant)
    row.quantity = payload.quantity
    row.price = row.variant.price
    db.commit()
    return get_cart(user=user, db=db)


@router.delete("/cart/items/{item_id}", response_model=CartOut)
def remove_cart_item(item_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = _cart_for(db, user)
    row = db.scalar(select(CartItem).where(CartItem.id == item_id, CartItem.cart_id == cart.id))
    if not row:
        raise HTTPException(status_code=404, detail="Cart item not found")
    db.delete(row)
    db.commit()
    return get_cart(user=user, db=db)


@router.delete("/cart", response_model=CartOut)
def clear_cart(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    cart = _cart_for(db, user)
    for row in list(cart.items):
        db.delete(row)
    db.commit()
    return get_cart(user=user, db=db)


@router.post("/orders", response_model=OrderOut, status_code=201)
def create_order(payload: ShippingInput, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    # Prevent legacy clients from creating unpaid orders outside the verified payment flow.
    raise HTTPException(status_code=410, detail="Use the secure payment checkout to place an order")


@router.get("/orders", response_model=list[OrderOut])
def my_orders(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Order).where(Order.user_id == user.id).options(joinedload(Order.items)).order_by(Order.created_at.desc())).unique().all()


@router.get("/orders/{order_id}", response_model=OrderOut)
def my_order(order_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user.id).options(joinedload(Order.items)))
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@router.get("/products/{product_id}/reviews", response_model=list[ReviewOut])
def product_reviews(product_id: str, db: Session = Depends(get_db)):
    if not db.get(Product, product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    return db.scalars(select(Review).where(Review.product_id == product_id, Review.status == ReviewStatus.approved).order_by(Review.created_at.desc())).all()


@router.post("/products/{product_id}/reviews", response_model=ReviewOut, status_code=201)
def create_review(product_id: str, payload: ReviewCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not db.get(Product, product_id):
        raise HTTPException(status_code=404, detail="Product not found")
    completed_purchase = db.scalar(select(OrderItem.id).join(Order, OrderItem.order_id == Order.id).where(
        Order.user_id == user.id,
        OrderItem.product_id == product_id,
        Order.payment_status == PaymentStatus.paid,
        Order.order_status == OrderStatus.delivered,
    ).limit(1))
    if not completed_purchase:
        raise HTTPException(status_code=403, detail="Reviews are available after a paid order has been delivered")
    review = Review(user_id=user.id, product_id=product_id, rating=payload.rating, review=payload.review, status=ReviewStatus.pending)
    db.add(review)
    db.commit()
    db.refresh(review)
    return review


@router.post("/contact", response_model=ContactOut, status_code=201,
             dependencies=[Depends(public_route_limit("contact"))])
def create_contact(payload: ContactCreate, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    record = ContactMessage(**payload.model_dump())
    db.add(record)
    db.flush()
    admin_email = get_settings().admin_notification_email
    if admin_email:
        db.add(EmailNotification(
            dedupe_key=f"contact:{record.id}:admin-notification", recipient=admin_email,
            notification_type="admin_contact_message", status="pending",
        ))
    db.commit()
    db.refresh(record)
    background_tasks.add_task(notify_contact_admin, record.id)
    return record


@admin_router.get("/dashboard")
def dashboard(db: Session = Depends(get_db)):
    return {"total_products": db.scalar(select(func.count(Product.id))) or 0,
            "active_products": db.scalar(select(func.count(Product.id)).where(Product.active.is_(True))) or 0,
            "total_customers": db.scalar(select(func.count(User.id)).where(User.role == Role.customer)) or 0,
            "total_orders": db.scalar(select(func.count(Order.id))) or 0,
            "pending_orders": db.scalar(select(func.count(Order.id)).where(Order.order_status == OrderStatus.pending)) or 0,
            "completed_orders": db.scalar(select(func.count(Order.id)).where(Order.order_status == OrderStatus.delivered)) or 0,
            "pending_reviews": db.scalar(select(func.count(Review.id)).where(Review.status == ReviewStatus.pending)) or 0,
            "contact_messages": db.scalar(select(func.count(ContactMessage.id))) or 0,
            "total_revenue": db.scalar(select(func.coalesce(func.sum(Order.total), 0)).where(Order.payment_status == PaymentStatus.paid)),
            }


@admin_router.get("/products", response_model=list[ProductOut])
def admin_products(db: Session = Depends(get_db)):
    return db.scalars(select(Product).options(joinedload(Product.variants)).order_by(Product.name)).unique().all()


@admin_router.post("/products", response_model=ProductOut, status_code=201)
def create_product(payload: ProductInput, db: Session = Depends(get_db)):
    if db.scalar(select(Product.id).where(Product.slug == payload.slug)):
        raise HTTPException(status_code=409, detail="A product with this slug already exists")
    return _make_product(db, payload)


@admin_router.put("/products/{product_id}", response_model=ProductOut)
def update_product(product_id: str, payload: ProductInput, db: Session = Depends(get_db)):
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    _validate_catalogue_product(payload)
    _safe_category(payload.category)
    if db.scalar(select(Product.id).where(Product.slug == payload.slug, Product.id != product_id)):
        raise HTTPException(status_code=409, detail="A product with this slug already exists")
    for key, value in payload.model_dump(exclude={"variants"}).items():
        setattr(product, key, value)
    if payload.variants:
        existing = {v.weight: v for v in product.variants}
        incoming_weights = set()
        for variant_payload in payload.variants:
            data = variant_payload.model_dump()
            incoming_weights.add(data["weight"])
            if data["weight"] in existing:
                for key, value in data.items():
                    setattr(existing[data["weight"]], key, value)
            else:
                db.add(ProductVariant(product_id=product.id, **data))
        for weight, variant in existing.items():
            if weight not in incoming_weights:
                variant.active = False
    db.commit()
    return db.execute(select(Product).where(Product.id == product.id).options(joinedload(Product.variants))).unique().scalar_one()


@admin_router.delete("/products/{product_id}", status_code=204)
def delete_product(product_id: str, db: Session = Depends(get_db)):
    product = db.get(Product, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    product.active = False
    db.commit()


@admin_router.get("/categories", response_model=list[CategoryOut])
def admin_categories(db: Session = Depends(get_db)):
    return db.scalars(select(Category).order_by(Category.name)).all()


@admin_router.post("/categories", response_model=CategoryOut, status_code=201)
def create_category(payload: CategoryInput, db: Session = Depends(get_db)):
    _safe_category(payload.name)
    if db.scalar(select(Category.id).where(or_(Category.slug == payload.slug, Category.name == payload.name))):
        raise HTTPException(status_code=409, detail="Category name or slug already exists")
    category = Category(**payload.model_dump())
    db.add(category)
    db.commit()
    db.refresh(category)
    return category


@admin_router.put("/categories/{category_id}", response_model=CategoryOut)
def update_category(category_id: str, payload: CategoryInput, db: Session = Depends(get_db)):
    _safe_category(payload.name)
    category = db.get(Category, category_id)
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    for key, value in payload.model_dump().items():
        setattr(category, key, value)
    db.commit()
    return category


@admin_router.delete("/categories/{category_id}", status_code=204)
def deactivate_category(category_id: str, db: Session = Depends(get_db)):
    category = db.get(Category, category_id)
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    category.active = False
    db.commit()


@admin_router.get("/orders", response_model=list[OrderOut])
def admin_orders(db: Session = Depends(get_db)):
    return db.scalars(select(Order).options(joinedload(Order.items)).order_by(Order.created_at.desc())).unique().all()


@admin_router.put("/orders/{order_id}/status", response_model=OrderOut)
def update_order_status(order_id: str, payload: OrderStatusInput, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    order = db.scalar(select(Order).where(Order.id == order_id).options(joinedload(Order.items)).with_for_update(of=Order))
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    requested_status = OrderStatus(payload.order_status)
    if order.payment_status != PaymentStatus.paid:
        allowed_unpaid_statuses = {OrderStatus.cancelled}
        if order.payment_status == PaymentStatus.pending and order.order_status != OrderStatus.cancelled:
            allowed_unpaid_statuses.add(OrderStatus.pending)
        if requested_status not in allowed_unpaid_statuses:
            raise HTTPException(status_code=409, detail="Unpaid orders must remain pending or be cancelled")
        if order.order_status == OrderStatus.cancelled and requested_status != OrderStatus.cancelled:
            raise HTTPException(status_code=409, detail="Cancelled orders cannot be reopened")
    previous_status = order.order_status.value
    if requested_status == OrderStatus.cancelled and order.payment_status == PaymentStatus.pending:
        release_order_reservation(db, order, attempt_status="cancelled")
    order.order_status = requested_status
    if previous_status != payload.order_status:
        dedupe_key = f"order:{order.id}:status:{payload.order_status}"
        if not db.scalar(select(EmailNotification.id).where(EmailNotification.dedupe_key == dedupe_key)):
            db.add(EmailNotification(
                dedupe_key=dedupe_key, order_id=order.id, recipient=order.shipping_email,
                notification_type="order_status_update", status="pending",
            ))
    db.commit()
    if previous_status != payload.order_status:
        background_tasks.add_task(notify_order_status, order.id, payload.order_status)
    return order


@admin_router.get("/customers", response_model=list[UserOut])
def customers(db: Session = Depends(get_db)):
    return db.scalars(select(User).where(User.role == Role.customer).order_by(User.created_at.desc())).all()


@admin_router.get("/reviews", response_model=list[ReviewOut])
def admin_reviews(db: Session = Depends(get_db)):
    return db.scalars(select(Review).order_by(Review.created_at.desc())).all()


@admin_router.put("/reviews/{review_id}", response_model=ReviewOut)
def moderate_review(review_id: str, payload: ReviewStatusInput, db: Session = Depends(get_db)):
    review = db.get(Review, review_id)
    if not review:
        raise HTTPException(status_code=404, detail="Review not found")
    review.status = ReviewStatus(payload.status)
    db.commit()
    return review


@admin_router.delete("/reviews/{review_id}", status_code=204)
def delete_review(review_id: str, db: Session = Depends(get_db)):
    review = db.get(Review, review_id)
    if not review:
        raise HTTPException(status_code=404, detail="Review not found")
    db.delete(review)
    db.commit()


@admin_router.get("/contact-messages", response_model=list[ContactOut])
def contact_messages(db: Session = Depends(get_db)):
    return db.scalars(select(ContactMessage).order_by(ContactMessage.created_at.desc())).all()


@admin_router.put("/contact-messages/{message_id}", response_model=ContactOut)
def update_contact_status(message_id: str, payload: ContactStatusInput, db: Session = Depends(get_db)):
    record = db.get(ContactMessage, message_id)
    if not record:
        raise HTTPException(status_code=404, detail="Contact message not found")
    record.status = payload.status
    db.commit()
    return record


@router.post("/products", response_model=ProductOut, status_code=201, dependencies=[Depends(require_admin)])
def public_path_create_product(payload: ProductInput, db: Session = Depends(get_db)):
    return create_product(payload, db)


@router.put("/products/{product_id}", response_model=ProductOut, dependencies=[Depends(require_admin)])
def public_path_update_product(product_id: str, payload: ProductInput, db: Session = Depends(get_db)):
    return update_product(product_id, payload, db)


@router.delete("/products/{product_id}", status_code=204, dependencies=[Depends(require_admin)])
def public_path_delete_product(product_id: str, db: Session = Depends(get_db)):
    return delete_product(product_id, db)


router.include_router(admin_router)
