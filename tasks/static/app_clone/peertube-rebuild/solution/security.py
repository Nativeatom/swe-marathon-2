"""Password and bearer-token primitives."""
import hashlib
import hmac
import secrets


def password_hash(password: str, salt: str) -> str:
    """Derive a PBKDF2-SHA256 hash for storage or credential verification."""
    return hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600000).hex()


def token_hash(token: str) -> str:
    """Return a non-reversible database lookup key for a bearer token."""
    return hashlib.sha256(token.encode()).hexdigest()


def password_matches(password: str, salt: str, expected: str) -> bool:
    """Compare a supplied credential with the stored hash in constant time."""
    return hmac.compare_digest(password_hash(password, salt), expected)
