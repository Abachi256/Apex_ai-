import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Dict, List, Optional


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    """Deterministic SHA-256 CTR stream cipher using stdlib."""
    out = bytearray(len(data))
    counter = 0
    pos = 0
    while pos < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        take = min(len(block), len(data) - pos)
        for i in range(take):
            out[pos + i] = data[pos + i] ^ block[i]
        pos += take
        counter += 1
    return bytes(out)


def mask_secret(val: Optional[str]) -> str:
    if not val:
        return ""
    s = str(val)
    if len(s) <= 6:
        return "******"
    return f"{'*' * (len(s) - 4)}{s[-4:]}"


class SecurityVault:
    """
    Encrypted backend credential vault & endpoint authorization manager:
    - Stores MT5 accounts, MetaApi tokens, and Gemini API key encrypted on disk (never in browser localStorage).
    - Protects trading/vault endpoints with a session token (X-Apex-Token).
    - Requires explicit Auto-Trading authorization before automated execution is allowed.
    - Records redacted security & trading audit logs.
    """

    def __init__(self, storage_dir: str, master_secret: Optional[str] = None):
        self.storage_dir = storage_dir
        os.makedirs(self.storage_dir, exist_ok=True)
        self.key_file = os.path.join(self.storage_dir, ".apex_master.key")
        self.vault_file = os.path.join(self.storage_dir, "apex_vault.enc")
        self.audit_file = os.path.join(self.storage_dir, "audit_logs.jsonl")

        self._master = master_secret or os.environ.get("APEX_MASTER_KEY") or self._load_or_create_key()
        self.session_token: str = secrets.token_urlsafe(32)
        self.auto_trade_authorized: bool = False
        self.auto_trade_consent: Dict[str, Any] = {}
        self.audit_logs: List[Dict[str, Any]] = []
        self._data: Dict[str, Any] = self._load_vault()

    def _load_or_create_key(self) -> str:
        if os.path.exists(self.key_file):
            with open(self.key_file, "r", encoding="utf-8") as f:
                return f.read().strip()
        key = secrets.token_hex(32)
        with open(self.key_file, "w", encoding="utf-8") as f:
            f.write(key)
        try:
            os.chmod(self.key_file, 0o600)
        except OSError:
            pass
        return key

    def _derive_keys(self, salt: bytes) -> tuple[bytes, bytes]:
        dk = hashlib.pbkdf2_hmac("sha256", self._master.encode("utf-8"), salt, 100_000, dklen=64)
        return dk[:32], dk[32:]

    def _encrypt(self, payload: Dict[str, Any]) -> bytes:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        salt = secrets.token_bytes(16)
        nonce = secrets.token_bytes(16)
        enc_key, mac_key = self._derive_keys(salt)
        ct = _xor_stream(raw, enc_key, nonce)
        mac = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
        return base64.b64encode(salt + nonce + mac + ct)

    def _decrypt(self, blob: bytes) -> Dict[str, Any]:
        raw = base64.b64decode(blob)
        if len(raw) < 64:
            raise ValueError("Corrupted vault file")
        salt, nonce, mac, ct = raw[:16], raw[16:32], raw[32:64], raw[64:]
        enc_key, mac_key = self._derive_keys(salt)
        expected_mac = hmac.new(mac_key, salt + nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected_mac):
            raise ValueError("Vault integrity check failed (HMAC mismatch)")
        pt = _xor_stream(ct, enc_key, nonce)
        return json.loads(pt.decode("utf-8"))

    def _load_vault(self) -> Dict[str, Any]:
        if not os.path.exists(self.vault_file):
            return {"mt5_accounts": [], "active_account_id": None, "gemini_api_key": "", "metaapi_token": ""}
        with open(self.vault_file, "rb") as f:
            return self._decrypt(f.read())

    def _save_vault(self) -> None:
        enc = self._encrypt(self._data)
        with open(self.vault_file, "wb") as f:
            f.write(enc)
        try:
            os.chmod(self.vault_file, 0o600)
        except OSError:
            pass

    def record_audit(self, action: str, details: Dict[str, Any]) -> Dict[str, Any]:
        safe_details = {}
        for k, v in details.items():
            if any(s in k.lower() for s in ("password", "token", "secret", "key")):
                safe_details[k] = mask_secret(str(v))
            else:
                safe_details[k] = v
        entry = {"ts": time.time(), "action": action, **safe_details}
        self.audit_logs.append(entry)
        if len(self.audit_logs) > 300:
            self.audit_logs = self.audit_logs[-300:]
        try:
            with open(self.audit_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError:
            pass
        return entry

    def verify_token(self, token: Optional[str]) -> bool:
        if not token:
            return False
        return hmac.compare_digest(str(token), self.session_token)

    def save_mt5_account(
        self,
        account_id: str,
        label: str,
        mode: str,
        login: Optional[int] = None,
        server: Optional[str] = None,
        password: Optional[str] = None,
        metaapi_account_id: Optional[str] = None,
        metaapi_region: str = "london",
        metaapi_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        accounts: List[Dict[str, Any]] = self._data.get("mt5_accounts", [])
        rec = {
            "id": account_id,
            "label": label,
            "mode": mode,
            "login": login,
            "server": server,
            "password": password or "",
            "metaapi_account_id": metaapi_account_id or "",
            "metaapi_region": metaapi_region,
            "metaapi_token": metaapi_token or "",
            "updated_at": time.time(),
        }
        idx = next((i for i, a in enumerate(accounts) if a["id"] == account_id), None)
        if idx is not None:
            accounts[idx] = rec
        else:
            if len(accounts) >= 10:
                raise ValueError("Maximum 10 saved MT5 accounts reached.")
            accounts.append(rec)
        self._data["mt5_accounts"] = accounts
        self._data["active_account_id"] = account_id
        self._save_vault()
        self.record_audit("VAULT_SAVE_ACCOUNT", {"account_id": account_id, "mode": mode, "server": server or metaapi_region})
        return self.get_public_summary()

    def get_account_credentials(self, account_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        target_id = account_id or self._data.get("active_account_id")
        for a in self._data.get("mt5_accounts", []):
            if a["id"] == target_id:
                return dict(a)
        return None

    def set_api_keys(self, gemini_api_key: Optional[str] = None, metaapi_token: Optional[str] = None) -> Dict[str, Any]:
        if gemini_api_key is not None:
            self._data["gemini_api_key"] = gemini_api_key.strip()
        if metaapi_token is not None:
            self._data["metaapi_token"] = metaapi_token.strip()
        self._save_vault()
        self.record_audit("VAULT_UPDATE_KEYS", {"has_gemini": bool(self._data.get("gemini_api_key")), "has_metaapi": bool(self._data.get("metaapi_token"))})
        return self.get_public_summary()

    def get_secret_key(self, name: str) -> str:
        return str(self._data.get(name, ""))

    def get_public_summary(self) -> Dict[str, Any]:
        """Return safe masked metadata for UI rendering — never exposes passwords or API keys."""
        masked_accounts = []
        for a in self._data.get("mt5_accounts", []):
            masked_accounts.append({
                "id": a["id"],
                "label": a["label"],
                "mode": a["mode"],
                "login": a.get("login"),
                "server": a.get("server"),
                "metaapi_account_id": a.get("metaapi_account_id"),
                "metaapi_region": a.get("metaapi_region"),
                "has_password": bool(a.get("password")),
                "has_metaapi_token": bool(a.get("metaapi_token")),
            })
        return {
            "active_account_id": self._data.get("active_account_id"),
            "accounts": masked_accounts,
            "has_gemini_key": bool(self._data.get("gemini_api_key")),
            "gemini_key_masked": mask_secret(self._data.get("gemini_api_key")),
            "has_metaapi_token": bool(self._data.get("metaapi_token")),
            "metaapi_token_masked": mask_secret(self._data.get("metaapi_token")),
            "auto_trade_authorized": self.auto_trade_authorized,
        }

    def authorize_auto_trade(self, enabled: bool, max_daily_loss_pct: float = 3.0, max_risk_pct: float = 1.0) -> Dict[str, Any]:
        self.auto_trade_authorized = bool(enabled)
        self.auto_trade_consent = {
            "enabled": self.auto_trade_authorized,
            "max_daily_loss_pct": max_daily_loss_pct,
            "max_risk_pct": max_risk_pct,
            "timestamp": time.time(),
        }
        self.record_audit("AUTO_TRADE_AUTHORIZATION", self.auto_trade_consent)
        return dict(self.auto_trade_consent)
