from __future__ import annotations

import uuid

import pytest

from trading_system.infrastructure.security import (
    InvalidToken,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    new_refresh_token,
    verify_password,
)

SECRET = "a-secure-test-secret-with-at-least-32-characters"


def test_password_hash_and_tokens() -> None:
    encoded = hash_password("correct horse battery staple")
    assert encoded != "correct horse battery staple"
    assert verify_password("correct horse battery staple", encoded)
    assert not verify_password("wrong password", encoded)

    user_id = uuid.uuid4()
    access = create_access_token(user_id, SECRET, 15)
    claims = decode_access_token(access, SECRET)
    assert claims.user_id == user_id

    refresh = new_refresh_token()
    assert refresh != new_refresh_token()
    assert len(hash_refresh_token(refresh)) == 64


def test_invalid_access_token() -> None:
    with pytest.raises(InvalidToken):
        decode_access_token("not-a-jwt", SECRET)
