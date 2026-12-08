from cryptography.fernet import Fernet, InvalidToken


class CredentialCryptoError(ValueError):
    pass


def _fernet(key: str) -> Fernet:
    try:
        return Fernet(key.encode())
    except (TypeError, ValueError) as exc:
        raise CredentialCryptoError("credential 암호화 key가 올바르지 않습니다") from exc


def encrypt_credential(secret: str, key: str) -> str:
    if not secret:
        raise CredentialCryptoError("credential이 비어 있습니다")
    return _fernet(key).encrypt(secret.encode()).decode()


def decrypt_credential(ciphertext: str, key: str) -> str:
    try:
        return _fernet(key).decrypt(ciphertext.encode()).decode()
    except (InvalidToken, UnicodeDecodeError) as exc:
        raise CredentialCryptoError("credential을 복호화할 수 없습니다") from exc
