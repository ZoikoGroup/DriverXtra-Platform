import base64
import hashlib
import hmac
import re
import secrets
import pyotp
from cryptography.fernet import Fernet
from django.conf import settings

RECOVERY_CODE_COUNT = 10
# Exclude ambiguous characters (0/O, 1/I) for human transcription safety
RECOVERY_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
RECOVERY_CODE_RAW_LENGTH = 10


def _get_fernet() -> Fernet:
    """Derives a deterministic 32-byte Fernet key from Django's SECRET_KEY."""
    raw_key = hashlib.sha256(settings.SECRET_KEY.encode('utf-8')).digest()
    return Fernet(base64.urlsafe_b64encode(raw_key))


def encrypt_totp_secret(plain_secret: str) -> str:
    """Encrypts a plaintext base32 TOTP secret string."""
    if not plain_secret:
        return ""
    fernet = _get_fernet()
    return fernet.encrypt(plain_secret.encode('utf-8')).decode('utf-8')


def decrypt_totp_secret(cipher_secret: str) -> str:
    """Decrypts an encrypted TOTP secret ciphertext back to base32 plaintext."""
    if not cipher_secret:
        return ""
    fernet = _get_fernet()
    return fernet.decrypt(cipher_secret.encode('utf-8')).decode('utf-8')


def generate_new_totp_secret() -> str:
    """Generates a random base32 secret suitable for TOTP authenticators."""
    return pyotp.random_base32()


def get_totp_provisioning_uri(secret: str, email: str, issuer: str = "DriverXtra") -> str:
    """Generates the standard otpauth:// URI for QR codes."""
    totp = pyotp.TOTP(secret)
    return totp.provisioning_uri(name=email, issuer_name=issuer)


def verify_totp_code(secret: str, code: str) -> bool:
    """Verifies a 6-digit TOTP code against a plaintext secret with a 1-step window."""
    if not secret or not code:
        return False
    clean_code = str(code).strip().replace(" ", "")
    totp = pyotp.TOTP(secret)
    return bool(totp.verify(clean_code, valid_window=1))


def normalize_recovery_code(raw_code: str) -> str:
    """Normalizes a user-supplied recovery code (uppercase, strips spaces/hyphens)."""
    if not raw_code or not isinstance(raw_code, str):
        return ""
    return re.sub(r'[^A-Z0-9]', '', raw_code.strip().upper())


def hash_recovery_code(user_id, normalized_code: str) -> str:
    """Computes an HMAC-SHA256 digest bound to SECRET_KEY and user_id."""
    key = settings.SECRET_KEY.encode('utf-8')
    message = f"{user_id}:{normalized_code}".encode('utf-8')
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def generate_plaintext_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """Generates cryptographically random XXXXX-XXXXX recovery codes."""
    codes: list[str] = []
    seen: set[str] = set()
    while len(codes) < count:
        raw = ''.join(secrets.choice(RECOVERY_CODE_ALPHABET) for _ in range(RECOVERY_CODE_RAW_LENGTH))
        if raw in seen:
            continue
        seen.add(raw)
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def issue_recovery_codes_for_user(user, count: int = RECOVERY_CODE_COUNT) -> list[str]:
    """Revokes any previous unused recovery codes and stores new HMAC-hashed codes."""
    from django.db import transaction
    from django.utils import timezone
    from .models import StaffRecoveryCode

    plaintext_codes = generate_plaintext_recovery_codes(count=count)
    now = timezone.now()
    with transaction.atomic():
        StaffRecoveryCode.objects.filter(
            user=user,
            used_at__isnull=True,
            revoked_at__isnull=True,
        ).update(revoked_at=now)
        StaffRecoveryCode.objects.bulk_create([
            StaffRecoveryCode(
                user=user,
                code_hash=hash_recovery_code(user.id, normalize_recovery_code(code)),
            )
            for code in plaintext_codes
        ])
    return plaintext_codes


def revoke_recovery_codes_for_user(user) -> int:
    """Invalidates all remaining unused recovery codes for the user."""
    from django.utils import timezone
    from .models import StaffRecoveryCode

    return StaffRecoveryCode.objects.filter(
        user=user,
        used_at__isnull=True,
        revoked_at__isnull=True,
    ).update(revoked_at=timezone.now())


def verify_and_consume_recovery_code(user, raw_code: str) -> bool:
    """Atomically verifies and consumes a single-use recovery code for user."""
    from django.db import transaction
    from django.utils import timezone
    from .models import StaffRecoveryCode

    normalized = normalize_recovery_code(raw_code)
    if len(normalized) != RECOVERY_CODE_RAW_LENGTH:
        return False

    candidate_hash = hash_recovery_code(user.id, normalized)
    now = timezone.now()
    with transaction.atomic():
        # Fetch unused unrevoked hashes for user and verify with constant-time compare,
        # then atomically claim the matching row so concurrent requests cannot reuse it.
        active_rows = list(
            StaffRecoveryCode.objects.select_for_update()
            .filter(user=user, used_at__isnull=True, revoked_at__isnull=True)
            .only('id', 'code_hash')
        )
        matched_id = None
        for row in active_rows:
            if hmac.compare_digest(row.code_hash, candidate_hash):
                matched_id = row.id
        if matched_id is None:
            return False
        updated = StaffRecoveryCode.objects.filter(
            id=matched_id,
            used_at__isnull=True,
            revoked_at__isnull=True,
        ).update(used_at=now)
        return updated == 1
