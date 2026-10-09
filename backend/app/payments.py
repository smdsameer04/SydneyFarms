"""Razorpay Orders API integration. Secrets remain server-side."""
import hashlib
import hmac
import httpx
from fastapi import HTTPException

from app.core.config import get_settings


class RazorpayGateway:
    def __init__(self):
        settings = get_settings()
        self.key_id = settings.razorpay_key_id
        self.secret = settings.razorpay_key_secret
        self.webhook_secret = settings.razorpay_webhook_secret

    def require_credentials(self):
        if not self.key_id or not self.secret:
            raise HTTPException(status_code=503, detail="Online payment is not configured. Please contact Sydney Farms.")

    def create_order(self, amount: int, receipt: str):
        self.require_credentials()
        try:
            response = httpx.post("https://api.razorpay.com/v1/orders", auth=(self.key_id, self.secret),
                json={"amount": amount, "currency": "INR", "receipt": receipt}, timeout=12)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(status_code=502, detail="Payment provider could not create the payment order. Please try again.") from exc

    def fetch_payment(self, payment_id: str):
        self.require_credentials()
        try:
            response = httpx.get(f"https://api.razorpay.com/v1/payments/{payment_id}",
                auth=(self.key_id, self.secret), timeout=12)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(status_code=502, detail="Unable to verify payment with the provider. Please retry shortly.") from exc

    def verify_checkout_signature(self, order_id: str, payment_id: str, signature: str) -> bool:
        self.require_credentials()
        expected = hmac.new(self.secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def verify_webhook_signature(self, body: bytes, signature: str) -> bool:
        if not self.webhook_secret:
            raise HTTPException(status_code=503, detail="Payment webhook is not configured.")
        expected = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)
