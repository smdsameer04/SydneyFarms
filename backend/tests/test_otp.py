from types import SimpleNamespace

from app.models import PhoneOtpChallenge, User


def _otp_settings():
    return SimpleNamespace(
        twilio_account_sid="test-account", twilio_auth_token="test-auth-token",
        twilio_from_number="+15005550006", otp_hmac_secret="otp-test-secret-value-longer-than-32-chars",
    )


def _request(client, phone="9876543210"):
    from conftest import csrf_headers
    return client.post("/api/auth/otp/request", headers=csrf_headers(client), json={"phone": phone})


def _verify(client, challenge_id, code="000000"):
    from conftest import csrf_headers
    return client.post("/api/auth/otp/verify", headers=csrf_headers(client),
                       json={"challenge_id": challenge_id, "code": code})


def test_phone_otp_is_hashed_private_rate_limited_and_one_time(client, db_session, monkeypatch):
    import app.api.routes as routes
    monkeypatch.setattr(routes, "get_settings", _otp_settings)
    sent = []
    monkeypatch.setattr(routes, "_send_sms_otp", lambda phone, code: sent.append((phone, code)))
    user = User(name="OTP Customer", email="otp@example.com", phone="+919876543210",
                password_hash="existing-hash")
    db_session.add(user)
    db_session.commit()

    started = _request(client)
    assert started.status_code == 202
    body = started.json()
    assert "code" not in body and "otp" not in body
    assert len(sent) == 1 and sent[0][0] == "+919876543210"
    challenge = db_session.get(PhoneOtpChallenge, body["challenge_id"])
    assert challenge is not None and sent[0][1] not in challenge.code_hash

    cooldown = _request(client)
    assert cooldown.status_code == 202 and len(sent) == 1
    assert _verify(client, body["challenge_id"], "111111").status_code == 401
    verified = _verify(client, body["challenge_id"], sent[0][1])
    assert verified.status_code == 200
    assert verified.json()["user"]["email"] == "otp@example.com"
    assert "password_hash" not in verified.json()["user"]
    assert client.get("/api/auth/me").status_code == 200
    assert _verify(client, body["challenge_id"], sent[0][1]).status_code == 409


def test_phone_otp_wrong_attempt_limit_and_expiry(client, db_session, monkeypatch):
    import app.api.routes as routes
    import app.security as security
    monkeypatch.setattr(routes, "get_settings", _otp_settings)
    monkeypatch.setattr(security, "get_settings", lambda: SimpleNamespace(
        otp_rate_limit=100, otp_rate_window_seconds=3600,
        login_rate_limit=5, login_rate_window_seconds=900,
        registration_rate_limit=5, registration_rate_window_seconds=3600,
        contact_rate_limit=5, contact_rate_window_seconds=3600))
    monkeypatch.setattr(routes, "_send_sms_otp", lambda phone, code: None)
    client.app.state.rate_limiter.clear()
    user = User(name="OTP Customer", email="otp-limit@example.com", phone="+919876543210",
                password_hash="existing-hash")
    db_session.add(user)
    db_session.commit()

    body = _request(client).json()
    for _ in range(5):
        assert _verify(client, body["challenge_id"], "111111").status_code == 401
    assert _verify(client, body["challenge_id"], "111111").status_code == 429

    expired_user = User(name="OTP Expiry", email="otp-expiry@example.com", phone="+919876543211",
                        password_hash="existing-hash")
    db_session.add(expired_user)
    db_session.commit()
    second = _request(client, phone="9876543211").json()
    challenge = db_session.get(PhoneOtpChallenge, second["challenge_id"])
    from datetime import datetime, timedelta, timezone
    challenge.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    expired = _verify(client, second["challenge_id"], "000000")
    assert expired.status_code == 401 and "expired" in expired.json()["detail"]


def test_phone_otp_unknown_account_does_not_disclose_registration(client, db_session, monkeypatch):
    import app.api.routes as routes
    monkeypatch.setattr(routes, "get_settings", _otp_settings)
    sent = []
    monkeypatch.setattr(routes, "_send_sms_otp", lambda *args: sent.append(args))
    known = User(name="OTP Customer", email="otp-known@example.com", phone="+919876543210",
                 password_hash="existing-hash")
    db_session.add(known)
    db_session.commit()
    known_response = _request(client)
    unknown_response = _request(client, "9876543211")
    assert known_response.status_code == unknown_response.status_code == 202
    assert known_response.json()["detail"] == unknown_response.json()["detail"]
    assert len(sent) == 1
