"""iLink HTTP and CDN protocol; credentials never appear in exceptions.

Protocol reference: Tencent/openclaw-weixin 3.0.0 (MIT), docs/protocol_zh_CN.md.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .portal_client import ATTACHMENT_NAME_LIMIT
from .weixin_http import HTTP, TransportFailure

API = "https://ilinkai.weixin.qq.com"
CDN = "https://novac2c.cdn.weixin.qq.com/c2c"
PLUGIN_VERSION = "3.0.0"
MAX_MEDIA_BYTES = 50 * 1024 * 1024


class WeixinError(RuntimeError):
    def __init__(self, code, operation, *, detail="", metrics=None):
        self.code = code
        self.operation = operation
        self.detail = detail
        self.metrics = metrics or {}
        super().__init__(f"iLink {operation}: {code}" + (f" ({detail})" if detail else ""))


def trusted_url(value: str, *, signed=False) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or not host.endswith(".weixin.qq.com")
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise WeixinError("invalid_host", "address")
    # A trailing slash may be part of an opaque signature. Only normalize
    # API bases to which we append another path.
    return value if signed else value.rstrip("/")


def crypt(data: bytes, key: bytes, *, decrypt=False) -> bytes:
    if len(key) != 16:
        raise WeixinError("invalid_key", "media")
    cipher = Cipher(algorithms.AES(key), modes.ECB())
    if decrypt:
        worker = cipher.decryptor()
        padded = worker.update(data) + worker.finalize()
        unpad = padding.PKCS7(128).unpadder()
        return unpad.update(padded) + unpad.finalize()
    pad = padding.PKCS7(128).padder()
    worker = cipher.encryptor()
    return worker.update(pad.update(data) + pad.finalize()) + worker.finalize()


def _failed_transfer(sample):
    """Only a failed CDN body transfer can change the media representation."""
    return (sample.get("phase") in ("write", "response")
            and (sample.get("http_status") is None or 500 <= sample["http_status"] < 600))


class WeixinClient:
    def __init__(self, account=None, *, transport=None):
        self.account = account or {}
        self.base = trusted_url(self.account.get("baseurl") or API)
        self.transport = transport or self._http

    @staticmethod
    def _http(url, method, headers, body, timeout, *, retry=0, scope="", previous=(), retry_family=None,
              report=None, numbered_recovery=False):
        def fallback(url, method, headers, body, timeout):
            with urlopen(Request(url, data=body, headers=headers, method=method), timeout=timeout) as response:
                if headers.get("Content-Type") == "application/octet-stream":
                    if response.status != 200:
                        raise HTTPError(url, response.status, "", None, None)
                    return b"", dict(response.headers)
                return response.read(MAX_MEDIA_BYTES + 1), dict(response.headers)
        try:
            data, response_headers = HTTP.request(url, method, headers, body, timeout,
                                                 limit=MAX_MEDIA_BYTES, fallback=fallback, retry=retry,
                                                 scope=scope, previous=previous, retry_family=retry_family,
                                                 report=report, numbered_recovery=numbered_recovery)
            if len(data) > MAX_MEDIA_BYTES:
                raise WeixinError('too_large', 'http')
            return data, response_headers
        except TransportFailure as exc:
            rejected = headers.get("Content-Type") == "application/octet-stream" and 400 <= (exc.status or 0) < 500
            code = "http_rejected" if rejected else "network"
            raise WeixinError(code, "http", detail=exc.reason, metrics=exc.metrics) from None
        except WeixinError:
            raise
        except Exception:
            # urllib exceptions may contain the URL, QR value or auth headers.
            raise WeixinError("network", "http") from None

    def request(self, operation, payload=None, *, query=None, timeout=40, auth=True, base=None):
        headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}
        method = "GET" if operation == "get_qrcode_status" else "POST"
        body = None
        if method == "POST":
            headers.update({"Content-Type": "application/json", "AuthorizationType": "ilink_bot_token",
                            "X-WECHAT-UIN": base64.b64encode(str(secrets.randbits(32)).encode()).decode()})
            payload = dict(payload or {})
            if auth:
                release = Path(__file__).resolve().parents[4] / 'RELEASE.json'
                version = json.loads(release.read_text(encoding='utf-8'))['version']
                payload["base_info"] = {"channel_version": f"{PLUGIN_VERSION}/tfi-telepus-{version}",
                                        "bot_agent": f"TFI-Telepus/{version}"}
                headers["Authorization"] = "Bearer " + self.account["bot_token"]
            body = json.dumps(payload).encode()
        url = trusted_url(base or self.base) + "/ilink/bot/" + operation
        if query:
            url += "?" + urlencode(query)
        try:
            raw, _ = self.transport(url, method, headers, body, timeout)
        except WeixinError as exc:
            if operation in {"getuploadurl", "sendmessage"} and exc.code == "network":
                raise WeixinError(exc.code, operation, detail=exc.detail, metrics=exc.metrics) from None
            raise
        try:
            result = json.loads(raw)
            codes = [int(result.get(name) or 0) for name in ("ret", "errcode")]
        except (ValueError, TypeError, AttributeError):
            raise WeixinError("invalid_response", operation) from None
        if any(codes):
            raise WeixinError(-14 if -14 in codes else next(c for c in codes if c), operation)
        return result

    def send(self, items, context_token, *, client_id):
        return self.request("sendmessage", {"msg": {"from_user_id": "", "to_user_id": self.account["ilink_user_id"],
                            "client_id": client_id, "message_type": 2, "message_state": 2,
                            "item_list": items, "context_token": context_token}})

    def download(self, item):
        media = item.get("media") or {}
        url = media.get("full_url") or CDN + "/download?" + urlencode({"encrypted_query_param": media.get("encrypt_query_param", "")})
        raw, _ = self.transport(trusted_url(url, signed=True), "GET", {}, None, 60)
        if item.get("aeskey"):
            key = bytes.fromhex(item["aeskey"])
        else:
            key = base64.b64decode(media.get("aes_key") or "")
            if len(key) == 32:
                key = bytes.fromhex(key.decode("ascii"))
        return crypt(raw, key, decrypt=True) if key else raw

    def upload(self, data, filename, content_type, *, retry=0, scope="", history=(), report=None,
               retry_failed_file=False):
        if len(data) > MAX_MEDIA_BYTES:
            raise WeixinError("too_large", "upload")
        key, filekey = secrets.token_bytes(16), secrets.token_hex(16)
        encrypted = crypt(data, key)
        mime = content_type.partition(";")[0].strip().lower()
        kind = 1 if mime.startswith("image/") else 2 if mime.startswith("video/") else 3
        # Native video and native file require different tickets and message
        # items. A rejected video POST has no usable reference to send.
        if mime == "video/mp4" and (retry_failed_file or any(_failed_transfer(sample) for sample in history)):
            kind = 3
            stem = filename[:-4] if filename.lower().endswith(".mp4") else filename
            filename = (stem[:ATTACHMENT_NAME_LIMIT - 4].rstrip(". ") or "video") + ".mp4"
        result = self.request("getuploadurl", {"filekey": filekey, "media_type": kind,
            "to_user_id": self.account["ilink_user_id"], "rawsize": len(data),
            "rawfilemd5": hashlib.md5(data).hexdigest(), "filesize": len(encrypted),
            "no_need_thumb": True, "aeskey": key.hex()})
        full = result.get("upload_full_url")
        ticket = result.get("upload_param")
        if full and not isinstance(full, str):
            raise WeixinError("invalid_response", "getuploadurl")
        if full:
            full = trusted_url(full, signed=True)
        # Use only the current response's independent ticket and filekey.
        # Never rewrite a signed URL or copy its query to another hostname.
        alternate = None
        if isinstance(ticket, str) and ticket.strip():
            alternate = CDN + "/upload?" + urlencode({"encrypted_query_param": ticket, "filekey": filekey})
        if not (full or alternate):
            raise WeixinError("invalid_response", "getuploadurl")
        distinct = bool(full and alternate and urlsplit(full).hostname != urlsplit(CDN).hostname)
        last = history[-1] if history else {}
        rejected = (last.get("phase") in ("write", "response")
                    and 500 <= (last.get("http_status") or 0) < 600)
        switch = distinct and last.get("endpoint") == "full" and rejected
        use_ticket = not full or switch
        url = alternate if use_ticket else full
        endpoint = "ticket" if use_ticket else "full"
        try:
            options = {}
            if self.transport is self._http:
                options = {"retry": retry, "scope": scope, "report": report,
                           "numbered_recovery": retry_failed_file and not retry,
                           "previous": tuple(m["peer_tag"] for m in history if m.get("peer_tag"))}
                if _failed_transfer(last) and last.get("endpoint") == endpoint and last.get("route") == "host":
                    options["retry_family"] = last.get("socket_family")
            _, headers = self.transport(trusted_url(url, signed=True), "POST", {"Content-Type": "application/octet-stream"},
                                        encrypted, 60, **options)
        except WeixinError as exc:
            if exc.code in {"network", "http_rejected"}:
                metrics = {**exc.metrics, "endpoint": endpoint, "media_type": kind,
                           "alternate_available": distinct}
                raise WeixinError(exc.code, "cdn_upload", detail=exc.detail, metrics=metrics) from None
            raise
        parameter = {k.lower(): v for k, v in headers.items()}.get("x-encrypted-param")
        if not isinstance(parameter, str) or not parameter.strip():
            raise WeixinError("missing_upload_reference", "cdn_receipt")
        if report is not None:
            report.update(endpoint=endpoint, media_type=kind, alternate_available=distinct, attempt=retry + 1)
        media = {"encrypt_query_param": parameter, "aes_key": base64.b64encode(key.hex().encode()).decode(), "encrypt_type": 1}
        if kind == 1:
            return {"type": 2, "image_item": {"media": media, "mid_size": len(encrypted)}}
        if kind == 2:
            return {"type": 5, "video_item": {"media": media, "video_size": len(encrypted)}}
        return {"type": 4, "file_item": {"media": media, "file_name": filename, "len": str(len(data))}}
