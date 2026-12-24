"""用户自带密钥的加密存储（仅用标准库，不引入新依赖）。

用户的 TokenDance API Key 等于他的钱包——拿到就能刷他的余额，所以
不能明文落库（数据库文件本身可能被备份、拷贝、误传）。

没有用 ``cryptography`` 是有意为之：部署环境装不了新依赖时服务会直接起不来，
而这个功能不值得让整个站点承担那个风险。这里用标准库里足够好的组合：

- **加密算法**：HMAC-SHA256 计数器模式生成密钥流，与明文异或（CTR 结构）；
- **完整性**：HMAC-SHA256 单独计算认证标签（Encrypt-then-MAC），先验签再解密；
- **主密钥**：``SRA_SECRET_KEY`` 经 PBKDF2-HMAC-SHA256（20 万次）派生。

这不是教科书级的 AEAD 实现，但对「防止数据库文件被拷走后直接读到密钥」
这个目标足够，且实现短到可审。任何一处被改动都会导致验签失败，而不是
返回一段看似正常的乱码。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

_SALT = b"sra-usertoken-v1"   # 固定盐：随机性来自主密钥本身
_ROUNDS = 200_000
_TAG_LEN = 32
_NONCE_LEN = 16


def _master() -> bytes:
    """取主密钥材料；没有就生成一份并存盘（600 权限）。"""
    raw = os.environ.get("SRA_SECRET_KEY", "").strip()
    if raw:
        return raw.encode("utf-8")
    path = Path(os.environ.get("SRA_SECRET_FILE")
                or (Path(os.environ.get("SRA_DATA_ROOT") or ".") / ".sra-secret"))
    if path.is_file():
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    material = secrets.token_urlsafe(48).encode("utf-8")
    path.write_bytes(material)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # Windows 上 chmod 语义有限，忽略
    return material


_cache: dict[str, bytes] = {}


def _keys() -> tuple[bytes, bytes]:
    """派生 (加密密钥, 认证密钥)。按主密钥缓存，避免每次解密都跑 20 万轮。"""
    material = _master()
    fingerprint = hashlib.sha256(material).hexdigest()
    if fingerprint not in _cache:
        base = hashlib.pbkdf2_hmac("sha256", material, _SALT, _ROUNDS, dklen=64)
        _cache.clear()  # 主密钥变了，旧派生结果必须失效
        _cache[fingerprint] = base
    base = _cache[fingerprint]
    return base[:32], base[32:]


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """计数器模式密钥流：每块 nonce || counter 走一次 HMAC-SHA256。"""
    out = bytearray()
    counter = 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def seal(plaintext: str) -> str:
    """加密。返回 base64(nonce || 密文 || tag)，可直接存库。"""
    if not plaintext:
        raise ValueError("密钥不能为空")
    enc_key, mac_key = _keys()
    nonce = os.urandom(_NONCE_LEN)
    body = plaintext.encode("utf-8")
    cipher = bytes(a ^ b for a, b in zip(body, _keystream(enc_key, nonce, len(body))))
    tag = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(nonce + cipher + tag).decode("ascii")


def unseal(ciphertext: str) -> str:
    """解密。密文被改动或换了主密钥时抛 ValueError，由调用方降级处理。"""
    if not ciphertext:
        raise ValueError("密钥为空")
    try:
        raw = base64.urlsafe_b64decode(ciphertext.encode("ascii"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("已保存的密钥格式不正确，请重新授权") from exc
    if len(raw) <= _NONCE_LEN + _TAG_LEN:
        raise ValueError("已保存的密钥已损坏，请重新授权")
    nonce, body, tag = raw[:_NONCE_LEN], raw[_NONCE_LEN:-_TAG_LEN], raw[-_TAG_LEN:]
    enc_key, mac_key = _keys()
    expected = hmac.new(mac_key, nonce + body, hashlib.sha256).digest()
    # 先验签再解密：不让被篡改的数据进入解密路径
    if not hmac.compare_digest(tag, expected):
        raise ValueError("已保存的密钥无法解密，请重新授权")
    plain = bytes(a ^ b for a, b in zip(body, _keystream(enc_key, nonce, len(body))))
    try:
        return plain.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("已保存的密钥已损坏，请重新授权") from exc


def mask(key: str) -> str:
    """给界面看的脱敏形式，只留头尾几位。"""
    key = (key or "").strip()
    if len(key) <= 12:
        return "****"
    return f"{key[:6]}…{key[-4:]}"
