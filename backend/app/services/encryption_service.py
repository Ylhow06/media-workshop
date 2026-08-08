import os
import base64
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding
from app.config import settings


def _get_key() -> bytes:
    """获取 32 字节 AES 密钥"""
    return settings.API_KEY_ENCRYPTION_SECRET.encode()[:32].ljust(32, b"\0")


def encrypt(plaintext: str) -> str:
    """AES-256-CBC 加密，返回 Base64 编码的密文（IV + ciphertext）"""
    key = _get_key()
    iv = os.urandom(16)
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    encryptor = cipher.encryptor()

    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext.encode()) + padder.finalize()
    ciphertext = encryptor.update(padded) + encryptor.finalize()

    return base64.b64encode(iv + ciphertext).decode()


def decrypt(ciphertext_b64: str) -> str:
    """AES-256-CBC 解密，输入 Base64 编码的密文，返回明文"""
    key = _get_key()
    raw = base64.b64decode(ciphertext_b64)
    iv, ciphertext = raw[:16], raw[16:]

    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()

    unpadder = padding.PKCS7(128).unpadder()
    plaintext = unpadder.update(padded) + unpadder.finalize()

    return plaintext.decode()
