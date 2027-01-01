"""管理するXアカウントの一覧（最大10個）。

- 1つ目のアカウントは「従来の名前」（legacy）で、トークンや取得位置を保存する。以前のデータを、そのまま引き継ぐため。
- 2つ目以降は、アカウントIDを付けた名前（例: x_access_token.1234）で保存する。
- 反応（メンション）には、どのアカウント宛てかを示す account_id を付ける。
"""
from __future__ import annotations

MAX_ACCOUNTS = 10
STATE_BASES = ("cursor", "reply_cursor", "quote_counts", "reply_counts", "metrics", "token")  # アカウントごとの状態


class AccountError(Exception):
    pass


class Accounts:
    def __init__(self, repo, settings):
        self.repo, self.settings = repo, settings

    # --- 一覧 ---
    def _stored(self) -> list[dict] | None:
        row = self.repo.get("settings", "accounts")
        return None if row is None else list(row.get("items", []))

    def list(self) -> list[dict]:
        items = self._stored()
        if items is None:  # 複数アカウントに対応する前に接続していた、1つ目のアカウント
            x = self.settings.get("x")
            if x.get("user_id"):
                return [{"id": x["user_id"], "username": x.get("username", ""), "connected_at": x.get("connected_at", ""), "legacy": True}]
            return []
        return items

    def get(self, account_id: str) -> dict | None:
        return next((a for a in self.list() if a["id"] == account_id), None)

    def primary(self) -> dict | None:
        items = self.list()
        return items[0] if items else None

    def resolve(self, account_id: str = "") -> dict | None:
        """IDが空なら、1つ目のアカウント。"""
        return self.get(account_id) if account_id else self.primary()

    def usernames(self) -> dict[str, str]:
        return {a["id"]: a["username"] for a in self.list()}

    # --- 登録・削除 ---
    def _save(self, items: list[dict]) -> None:
        self.repo.put("settings", "accounts", {"items": items})
        p = items[0] if items else None  # 従来の設定（settings x）には、1つ目のアカウントを写す（互換のため）
        self.settings.set_internal("x", user_id=p["id"] if p else "", username=p["username"] if p else "", connected_at=p["connected_at"] if p else "")

    def upsert(self, account_id: str, username: str, connected_at: str) -> dict:
        items = self.list()
        for a in items:
            if a["id"] == account_id:
                a.update(username=username, connected_at=connected_at)
                self._save(items)
                return a
        if len(items) >= MAX_ACCOUNTS:
            raise AccountError(f"管理できるアカウントは、{MAX_ACCOUNTS}個までです")
        a = {"id": account_id, "username": username, "connected_at": connected_at, "legacy": not items}
        items.append(a)
        self._save(items)
        return a

    def remove(self, account_id: str) -> dict | None:
        items = self.list()
        gone = next((a for a in items if a["id"] == account_id), None)
        if gone is None:
            return None
        rest = [a for a in items if a["id"] != account_id]
        self._save(rest)
        return gone

    # --- アカウントごとの設定（0は、アカウントの上限なし。全体の上限は、常に効く） ---
    LIMIT_KEYS = (("daily_limit", "1日の送信上限"), ("auto_daily_limit", "1日の自動送信の上限"), ("like_daily_limit", "1日のいいね上限"),
                  ("interval_seconds", "送信の最小間隔（秒）"))

    def limit(self, account_id: str, key: str) -> int:
        a = self.resolve(account_id)
        return int((a or {}).get("limits", {}).get(key, 0) or 0)

    def update_limits(self, account_id: str, data: dict) -> dict | None:
        items = self.list()
        acct = next((a for a in items if a["id"] == account_id), None)
        if acct is None:
            return None
        cur = dict(acct.get("limits") or {})
        for k, label in self.LIMIT_KEYS:
            if k in data:
                v = data[k]
                hi = 3600 if k == "interval_seconds" else 100
                if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= hi:
                    raise AccountError(f"{label}は、0〜{hi}で指定してください（0は、アカウントの上限なし）")
                cur[k] = v
        acct["limits"] = cur
        self._save(items)
        return acct

    # --- 保存名（従来の名前か、IDつきの名前か） ---
    @staticmethod
    def _suffix(acct: dict | None) -> str:
        return "" if acct is None or acct.get("legacy") else f".{acct['id']}"

    def secret_name(self, base: str, acct: dict | None) -> str:
        return base + self._suffix(acct)

    def key(self, base: str, acct: dict | None) -> str:
        """状態（取得位置など）の保存名。"""
        return base + self._suffix(acct)
