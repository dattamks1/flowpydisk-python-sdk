import time

from flowpydisk import verify_webhook


def _sign(secret, body, t):
    import hashlib
    import hmac

    return f"t={t},v1=" + hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()


def test_a_fresh_signature_verifies():
    t = int(time.time())
    assert verify_webhook("whsec_a", _sign("whsec_a", b"{}", t), b"{}")


def test_a_wrong_secret_a_changed_body_and_an_old_request_fail():
    t = 1_000
    header = _sign("whsec_a", b"{}", t)
    assert not verify_webhook("whsec_b", header, b"{}", now=t)
    assert not verify_webhook("whsec_a", header, b"{ }", now=t)
    assert not verify_webhook("whsec_a", header, b"{}", now=t + 301)
    assert not verify_webhook("whsec_a", "", b"{}", now=t)


def test_a_signature_that_is_not_ascii_is_refused_and_not_an_error():
    """`compare_digest` raises on such text, so the receiver answered 500."""
    t = 1_700_000_000
    for odd in ("é" * 64, "\ud800"):
        assert not verify_webhook("whsec_a", f"t={t},v1={odd}", b"{}", now=t)
        good = _sign("whsec_a", b"{}", t)
        assert verify_webhook("whsec_a", f"{good},v1={odd}", b"{}", now=t)
