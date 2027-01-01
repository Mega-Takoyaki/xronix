"""アクセストークンの取得と更新。更新は排他制御して1か所に集める（ADR-0003）。アカウントごとに、トークンを持つ。"""
from __future__ import annotations

import time
from datetime import timedelta

from .accounts import Accounts
from .common import Lease, iso, new_id, parse_iso, utcnow
from .xclient import AuthRequired, XError


class TokenManager:
    def __init__(self, repo, secrets, settings, x, logger, now=utcnow, sleep=time.sleep, accounts: Accounts | None = None):
        self.repo, self.secrets, self.settings, self.x, self.log = repo, secrets, settings, x, logger
        self.now, self.sleep = now, sleep
        self.accounts = accounts or Accounts(repo, settings)

    # --- アカウントごとの保存名 ---
    def _acct(self, account_id: str = ""):
        return self.accounts.resolve(account_id)

    def _n(self, base: str, acct) -> str:
        return self.accounts.secret_name(base, acct)

    def _state_key(self, acct) -> str:
        return self.accounts.key("token", acct)

    def _lease(self, acct) -> Lease:
        return Lease(self.repo, self._state_key(acct), self.now)

    def connected(self, account_id: str = "") -> bool:
        a = self._acct(account_id)
        return bool(self.secrets.get(self._n("x_refresh_token", a)) and self.secrets.get(self._n("x_access_token", a)))

    def save_tokens(self, data: dict, account_id: str = "") -> None:
        """新しい一対を保存する。保存に失敗すると再認可が必要になるため、保存だけ再試行する。"""
        a = self._acct(account_id)
        last = None
        for _ in range(3):
            try:
                self.secrets.put(self._n("x_access_token", a), data["access_token"])
                if data.get("refresh_token"):
                    self.secrets.put(self._n("x_refresh_token", a), data["refresh_token"])
                break
            except Exception as e:  # noqa: BLE001
                last = e
                self.sleep(0.5)
        else:
            self.log.error("token", "新しいトークンの保存に失敗しました。再接続が必要になる可能性があります")
            raise XError("トークンの保存に失敗しました") from last
        exp = self.now() + timedelta(seconds=int(data.get("expires_in", 7200)))
        self.repo.put("state", self._state_key(a), {"expires_at": iso(exp), "auth_error": ""})

    def auth_error(self, account_id: str = "") -> str:
        return (self.repo.get("state", self._state_key(self._acct(account_id))) or {}).get("auth_error", "")

    def _fresh(self, a) -> bool:
        st = self.repo.get("state", self._state_key(a))
        return bool(st and not st.get("auth_error") and st.get("expires_at")
                    and parse_iso(st["expires_at"]) > self.now() + timedelta(seconds=120)
                    and self.secrets.get(self._n("x_access_token", a)))

    def get_access_token(self, account_id: str = "") -> str:
        a = self._acct(account_id)
        if account_id and a is None:
            raise AuthRequired("このアカウントは、接続されていません")
        access, refresh, key = self._n("x_access_token", a), self._n("x_refresh_token", a), self._state_key(a)
        if not self.connected(account_id):
            raise AuthRequired("Xに接続されていません")
        st = self.repo.get("state", key) or {}
        if st.get("auth_error"):
            raise AuthRequired(st["auth_error"])
        if self._fresh(a):
            return self.secrets.get(access)
        lease, holder = self._lease(a), new_id()
        for _ in range(20):
            if lease.acquire(holder, ttl_seconds=60):
                break
            self.sleep(0.5)
            if self._fresh(a):
                return self.secrets.get(access)
        else:
            raise XError("トークン更新の待機がタイムアウトしました")
        try:
            if self._fresh(a):  # 待っている間に他の呼び出しが更新済み
                return self.secrets.get(access)
            cfg = self.settings.get("x")
            try:
                data = self.x.refresh(cfg["client_id"], self.secrets.get("x_client_secret") or "", self.secrets.get(refresh))
            except AuthRequired as e:
                self.repo.put("state", key, {"expires_at": "", "auth_error": str(e)})
                self.log.error("token", str(e) if not (a and self.accounts.usernames().get(a["id"])) else f"@{a['username']}: {e}")
                raise
            self.save_tokens(data, account_id)
            self.log.info("token", "アクセストークンを更新しました" + (f"（@{a['username']}）" if a and len(self.accounts.list()) > 1 else ""))
            return data["access_token"]
        finally:
            lease.release(holder)

    def clear(self, account_id: str = "") -> None:
        a = self._acct(account_id)
        for n in ("x_access_token", "x_refresh_token"):
            self.secrets.delete(self._n(n, a))
        self.repo.delete("state", self._state_key(a))
