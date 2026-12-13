"""私有对象存储 + 10 分钟预签名下载链接。

生产用客户自有云的对象存储（OSS/S3 兼容），本单用本地目录模拟：
- 文件按 sha256 命名，天然去重
- 下载走 HMAC 签名 token，10 分钟过期，签名里带过期时间，服务端无状态校验
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

STORAGE_DIR = os.environ.get("SAI_STORAGE_DIR", os.path.join(os.getcwd(), "storage"))
SECRET = os.environ.get("SAI_PRESIGN_SECRET", "dev-only-presign-secret")
TTL_SECONDS = 600


def ensure_dir() -> str:
    os.makedirs(STORAGE_DIR, exist_ok=True)
    return STORAGE_DIR


def save_bytes(data: bytes, filename: str) -> tuple[str, str, int]:
    """返回 (file_sha256, 绝对路径, 大小)。同内容天然复用同一文件。"""
    digest = hashlib.sha256(data).hexdigest()
    ensure_dir()
    path = os.path.join(STORAGE_DIR, digest + "_" + filename)
    if not os.path.exists(path):
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    return digest, path, len(data)


def _sign(payload: str, exp: int) -> str:
    return hmac.new(SECRET.encode(), f"{payload}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def presign(path: str, ttl: int = TTL_SECONDS) -> tuple[str, int]:
    """返回 (token, 过期时间戳)。token 内含路径与过期时间，服务端无状态验签。"""
    exp = int(time.time()) + ttl
    rel = os.path.basename(path)
    sig = _sign(rel, exp)
    return f"{rel}.{exp}.{sig}", exp


def verify(token: str) -> str | None:
    """校验 token，返回文件路径；过期或签名不符返回 None。"""
    parts = token.rsplit(".", 2)
    if len(parts) != 3:
        return None
    rel, exp_s, sig = parts
    try:
        exp = int(exp_s)
    except ValueError:
        return None
    if exp < int(time.time()):
        return None
    if not hmac.compare_digest(_sign(rel, exp), sig):
        return None
    path = os.path.join(STORAGE_DIR, rel)
    return path if os.path.exists(path) else None
