"""Key generation / hashing / encryption unit tests."""

from app.services.keys import KeyCipher, generate_api_key, hash_key


def test_generate_key_shape():
    gk = generate_api_key()
    assert gk.plaintext.startswith("cap_")
    assert len(gk.plaintext) > 40
    assert gk.key_prefix == gk.plaintext[:8]
    assert gk.key_hash == hash_key(gk.plaintext)
    assert len(gk.key_hash) == 64


def test_keys_are_unique():
    a, b = generate_api_key(), generate_api_key()
    assert a.plaintext != b.plaintext
    assert a.key_hash != b.key_hash


def test_cipher_roundtrip_only_when_configured():
    # Without a secret: encryption disabled
    gk = generate_api_key()
    assert gk.key_encrypted is None
    assert KeyCipher("").decrypt(b"x") is None

    # With a proper Fernet key: roundtrip works
    from cryptography.fernet import Fernet

    secret = Fernet.generate_key().decode()
    cipher = KeyCipher(secret)
    gk2 = generate_api_key(cipher)
    assert gk2.key_encrypted is not None
    assert cipher.decrypt(gk2.key_encrypted) == gk2.plaintext


def test_hash_is_stable_and_fast_lookup_ready():
    p = "cap_test-key-material"
    assert hash_key(p) == hash_key(p)
    assert hash_key(p) != hash_key(p + "x")
