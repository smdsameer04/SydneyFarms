from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

CategoryName = Literal["Vegetables", "Fruits", "Dairy"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class UserCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=32)
    password: str = Field(min_length=8, max_length=128)


class LoginInput(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class OtpRequestInput(BaseModel):
    phone: str = Field(min_length=10, max_length=16)


class OtpVerifyInput(BaseModel):
    challenge_id: str = Field(min_length=36, max_length=36)
    code: str = Field(pattern=r"^\d{6}$")


class UserOut(ORMModel):
    id: str
    name: str
    email: EmailStr
    phone: str | None
    role: str
    created_at: datetime


class AuthOut(BaseModel):
    user: UserOut


class VariantInput(BaseModel):
    weight: str = Field(min_length=1, max_length=80)
    price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    active: bool = True


class VariantOut(ORMModel):
    id: str
    weight: str
    price: Decimal
    active: bool


class ProductInput(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    slug: str = Field(min_length=2, max_length=200, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str = Field(default="", max_length=10000)
    category: CategoryName
    price: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    image: str = Field(default="", max_length=1000)
    active: bool = True
    variants: list[VariantInput] = Field(default_factory=list)


class ProductOut(ORMModel):
    id: str
    name: str
    slug: str
    description: str
    category: str
    price: Decimal
    image: str
    active: bool
    created_at: datetime
    updated_at: datetime
    variants: list[VariantOut] = []


class CategoryOut(ORMModel):
    id: str
    name: str
    slug: str
    description: str
    image: str
    active: bool


class CategoryInput(BaseModel):
    name: CategoryName
    slug: str = Field(min_length=2, max_length=100, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    description: str = Field(default="", max_length=400)
    image: str = Field(default="", max_length=1000)
    active: bool = True


class CartItemAdd(BaseModel):
    product_id: str
    variant_id: str
    quantity: int = Field(gt=0, le=100)


class CartItemUpdate(BaseModel):
    quantity: int = Field(gt=0, le=100)


class CartLineOut(BaseModel):
    id: str
    product_id: str
    variant_id: str
    product_name: str
    slug: str
    image: str
    weight: str
    quantity: int
    price: Decimal
    subtotal: Decimal


class CartOut(BaseModel):
    id: str
    items: list[CartLineOut]
    subtotal: Decimal
    delivery_charge: Decimal | None
    total: Decimal | None


class DeliveryQuoteOut(BaseModel):
    subtotal: Decimal
    delivery_charge: Decimal
    total: Decimal
    note: str | None = None


class DeliveryCheckInput(BaseModel):
    slug: str = Field(min_length=2, max_length=200)
    postal_code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    city: str = Field(default="", max_length=120)
    state: str = Field(default="", max_length=120)
    country: str = Field(default="India", max_length=100)


class DeliveryCheckOut(BaseModel):
    eligible: bool
    message: str


class ShippingInput(BaseModel):
    shipping_name: str = Field(min_length=2, max_length=160)
    shipping_phone: str = Field(min_length=5, max_length=32)
    shipping_email: EmailStr
    address: str = Field(min_length=4, max_length=350)
    city: str = Field(min_length=2, max_length=120)
    state: str = Field(min_length=2, max_length=120)
    postal_code: str = Field(min_length=2, max_length=24)
    country: str = Field(min_length=2, max_length=100)


class OrderItemOut(ORMModel):
    id: str
    product_id: str
    variant_id: str
    product_name: str
    weight: str
    quantity: int
    price: Decimal
    subtotal: Decimal


class OrderOut(ORMModel):
    id: str
    user_id: str
    order_number: str
    subtotal: Decimal
    delivery_charge: Decimal
    total: Decimal
    payment_status: str
    payment_provider: str | None = None
    payment_order_id: str | None = None
    payment_id: str | None = None
    paid_at: datetime | None = None
    reservation_expires_at: datetime | None = None
    order_status: str
    shipping_name: str
    shipping_phone: str
    shipping_email: EmailStr
    address: str
    city: str
    state: str
    postal_code: str
    country: str
    created_at: datetime
    items: list[OrderItemOut]


class OrderStatusInput(BaseModel):
    order_status: Literal["pending", "confirmed", "preparing", "packed", "shipped", "delivered", "cancelled"]


class ReviewCreate(BaseModel):
    rating: int = Field(ge=1, le=5)
    review: str = Field(min_length=4, max_length=4000)


class ReviewStatusInput(BaseModel):
    status: Literal["pending", "approved", "rejected"]


class ReviewOut(ORMModel):
    id: str
    user_id: str
    product_id: str
    rating: int
    review: str
    status: str
    created_at: datetime
    updated_at: datetime


class ContactCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    email: EmailStr
    phone: str | None = Field(default=None, max_length=32)
    subject: str = Field(min_length=2, max_length=200)
    message: str = Field(min_length=8, max_length=8000)


class ContactStatusInput(BaseModel):
    status: Literal["new", "in_progress", "resolved"]


class ContactOut(ORMModel):
    id: str
    name: str
    email: EmailStr
    phone: str | None
    subject: str
    message: str
    status: str
    created_at: datetime


class PageProducts(BaseModel):
    items: list[ProductOut]
    total: int
    page: int
    page_size: int
