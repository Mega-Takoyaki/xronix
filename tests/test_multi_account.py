"""複数のXアカウントを、1つの画面でまとめて管理する。"""
import pytest

from test_actions import only_rule
from xronix.api import Api
from xronix.settings import ValidationError
from xronix.xclient import AuthRequired


def connect(app, n=1):
    """モックで、n個のアカウントを接続する（1つ目は 9999、2つ目は 9998 …）。"""
    api = Api(app)
    for _ in range(n):
        assert api.handle("POST", "/api/x/connect")[0] == 200
    return api


def first_run(app):
    assert app.jobs.run("manual")["status"] == "ok"  # 初回は、現在地点から始めるだけ


def items(app):
    return sorted((m for m in app.repo.list("mentions") if m["id"].isdigit()), key=lambda m: m["id"])


def test_connect_adds_accounts_and_keeps_tokens_apart(app):
    api = connect(app, 2)
    accts = app.accounts.list()
    assert [(a["id"], a["username"], a["legacy"]) for a in accts] == [("9999", "example_mock", True), ("9998", "example_mock2", False)]
    assert app.secrets.get("x_access_token") == "mock-access-9999" and app.secrets.get("x_access_token.9998") == "mock-access-9998"
    assert app.tokens.get_access_token("9998") == "mock-access-9998" and app.tokens.get_access_token() == "mock-access-9999"
    st = api.handle("GET", "/api/status")[1]
    assert st["x_connected"] is True and [a["username"] for a in st["accounts"]] == ["example_mock", "example_mock2"] and st["username"] == "example_mock"
    assert api.handle("GET", "/api/accounts")[1]["max"] == 10
    # 同じアカウントに、もう一度接続しても、増えない（再接続）
    app.x.connect_as = "9998"
    data = app.x.exchange_code()
    me = app.x.me(data["access_token"])
    app.accounts.upsert(me["id"], me["username"], "2026-10-18T00:00:00.000Z")
    assert len(app.accounts.list()) == 2


def test_at_most_ten_accounts(app):
    api = connect(app, 10)
    st, body, _ = api.handle("POST", "/api/x/connect")
    assert st == 400 and "10個まで" in body["error"] and len(app.accounts.list()) == 10


def test_each_account_is_fetched_with_its_own_cursor_and_tagged(app):
    connect(app, 2)
    first_run(app)
    assert app.repo.get("state", "cursor") is not None and app.repo.get("state", "cursor.9998") is not None
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["1000"], account="9999")
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["2000"], account="9998")
    r = app.jobs.run("manual")
    assert r["status"] == "ok" and r["new"] == 2
    a, b = items(app)
    assert (a["account_id"], a["account_username"]) == ("9999", "example_mock") and (b["account_id"], b["account_username"]) == ("9998", "example_mock2")
    assert app.jobs.run("manual")["new"] == 0  # 取得位置は、アカウントごと。二重に取り込まない


def test_reply_and_like_use_the_account_that_received_the_reaction(app):
    api = connect(app, 2)
    first_run(app)
    only_rule(app, categories=["fan"], actions=[{"type": "like"}, {"type": "queue_reply", "source": "template", "template_category": "fan"}])
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["1000"], account="9998")
    app.jobs.run("manual")
    m = items(app)[0]
    assert m["account_id"] == "9998" and app.x.liked_by == [(m["id"], "9998")]           # いいねも、そのアカウントで
    assert api.handle("POST", f"/api/mentions/{m['id']}/reply", {}, {"text": "ありがとうございます"})[0] == 200
    assert app.x.sent == [{"text": "ありがとうございます", "in_reply_to": m["id"], "account": "9998"}]   # 返信も、そのアカウントのトークンで


def test_rules_can_target_accounts(app):
    connect(app, 2)
    first_run(app)
    only_rule(app, name="Bだけ", categories=["fan"], accounts=["9998"], actions=[{"type": "ignore"}])
    r = app.rules.list()[0]
    assert r["accounts"] == ["9998"]
    assert app.rules.match("reply_to_post", "fan", "9998")["name"] == "Bだけ"
    assert app.rules.match("reply_to_post", "fan", "9999") is None and app.rules.match("reply_to_post", "fan") is not None
    app.x.add_mentions(["可愛い投稿ありがとうございます！"] * 2, ["1000", "2000"], account=None)
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["3000"], account="9998")
    app.jobs.run("manual")
    by = {m["author_id"]: m for m in items(app)}
    assert by["1000"]["rule_name"] == "" and by["1000"]["state"] == "review"       # Aには、ルールが無い → 人が確認
    assert by["3000"]["rule_name"] == "Bだけ" and by["3000"]["state"] == "done"    # Bには、そのルール


def test_rule_account_validation_and_default_is_all(app):
    r = app.rules.create({"name": "全部", "events": ["reply_to_post"], "categories": [], "actions": [{"type": "ignore"}]})
    assert r["accounts"] == []
    for bad in (["abc"], "9998", [1], ["1"] * 11):
        with pytest.raises(ValidationError):
            app.rules.create({"name": "x", "events": ["reply_to_post"], "categories": [], "actions": [{"type": "ignore"}], "accounts": bad})
    assert app.rules.update(r["id"], {"accounts": ["9998", "9999", "9998"]})["accounts"] == ["9998", "9999"]
    assert app.rules.update(r["id"], {"name": "名前だけ変える"})["accounts"] == ["9998", "9999"]


def test_one_failing_account_does_not_stop_the_others(app):
    connect(app, 2)
    first_run(app)
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["1000"], account="9999")
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["2000"], account="9998")
    # 2つ目のアカウントのトークンが期限切れで、更新も拒否される
    app.repo.put("state", "token.9998", {"expires_at": "2000-01-01T00:00:00.000Z", "auth_error": ""})
    orig = app.x.refresh
    def refuse(client_id="", client_secret="", refresh_token="", *a, **k):
        if "9998" in refresh_token:
            raise AuthRequired("認可が切れています")
        return orig(client_id, client_secret, refresh_token)
    app.x.refresh = refuse
    r = app.jobs.run("manual")
    assert r["status"] == "ok" and r["new"] == 1 and "example_mock2" in r["message"] and items(app)[0]["account_id"] == "9999"
    assert any("@example_mock2" in l["message"] for l in app.repo.list("logs") if l["level"] == "error")
    # 全部が失敗したときだけ、実行の失敗にする
    app.repo.put("state", "token", {"expires_at": "2000-01-01T00:00:00.000Z", "auth_error": ""})
    orig2 = app.x.refresh
    app.x.refresh = lambda *a, **k: (_ for _ in ()).throw(AuthRequired("全部だめ"))
    assert app.jobs.run("manual")["status"] == "error"


def test_disconnect_one_account_keeps_the_rest_and_history(app):
    api = connect(app, 2)
    first_run(app)
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["2000"], account="9998")
    app.jobs.run("manual")
    assert api.handle("POST", "/api/x/disconnect", {}, {"id": "9998"})[0] == 200
    assert [a["id"] for a in app.accounts.list()] == ["9999"]
    assert app.secrets.get("x_access_token.9998") is None and app.repo.get("state", "cursor.9998") is None and app.repo.get("state", "token.9998") is None
    assert app.tokens.connected() and len(items(app)) == 1                      # 1つ目と、履歴は、残る
    app.jobs.run("manual")
    # 1つ目を外すと、2つ目が、残る
    connect(app, 1)
    assert api.handle("POST", "/api/x/disconnect", {}, {})[0] == 200           # 指定なし = 1つ目
    assert [a["id"] for a in app.accounts.list()] == ["9998"] and app.tokens.connected("9998") and app.settings.get("x")["user_id"] == "9998"
    assert app.secrets.get("x_access_token") is None


def test_existing_single_account_data_is_taken_over(app):
    """複数アカウントに対応する前のデータ（settings x と、従来の名前のトークン）が、1つ目のアカウントになる。"""
    app.settings.set_internal("x", user_id="9999", username="example_mock", connected_at="2026-10-10T00:00:00.000Z")
    app.secrets.put("x_access_token", "mock-access-9999"); app.secrets.put("x_refresh_token", "mock-refresh-9999")
    assert app.repo.get("settings", "accounts") is None
    assert app.accounts.list() == [{"id": "9999", "username": "example_mock", "connected_at": "2026-10-10T00:00:00.000Z", "legacy": True}]
    assert app.tokens.connected() and app.tokens.connected("9999")
    connect(app, 1)                                                              # 追加すると、1つ目は、そのまま
    assert [a["id"] for a in app.accounts.list()] == ["9999", "9998"] and app.accounts.list()[0]["legacy"] is True


def test_mentions_list_filters_by_account_and_fills_legacy_items(app):
    api = connect(app, 2)
    first_run(app)
    only_rule(app, categories=["fan"], actions=[{"type": "queue_reply", "source": "template", "template_category": "fan"}])
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["1000"], account="9999")
    app.x.add_mentions(["可愛い投稿ありがとうございます！"], ["2000"], account="9998")
    app.jobs.run("manual")
    legacy = app.repo.get("mentions", items(app)[0]["id"])
    legacy.pop("account_id"); legacy.pop("account_username")                      # 以前のデータ（アカウントの記録が無い）
    app.repo.put("mentions", legacy["id"], legacy)
    allrows = api.handle("GET", "/api/mentions", {"view": "queue"})[1]["items"]
    assert {(m["author_id"], m["account_username"]) for m in allrows} == {("1000", "example_mock"), ("2000", "example_mock2")}
    only_b = api.handle("GET", "/api/mentions", {"view": "queue", "account": "9998"})[1]["items"]
    assert [m["author_id"] for m in only_b] == ["2000"]


def test_metric_rules_run_per_account_with_own_posts(app):
    connect(app, 2)
    first_run(app)
    only_rule(app, name="いいね", events=["metric_likes"], threshold=100, categories=[], actions=[{"type": "queue_reply", "source": "template", "template_category": "fan"}])
    app.x.add_post("Aの人気投稿", likes=500, account="9999")
    app.x.add_post("Bの人気投稿", likes=300, account="9998")
    app.jobs.run("manual")
    rows = [m for m in app.repo.list("mentions") if m.get("metric")]
    assert sorted((m["account_id"], m["text"]) for m in rows) == [("9998", "Bの人気投稿"), ("9999", "Aの人気投稿")]


def test_diagnose_uses_the_chosen_account(app):
    api = connect(app, 2)
    first_run(app)
    tid = "2111043933341949960"
    app.x.tweets_db[tid] = {"id": tid, "author_id": "800", "text": "返信", "conversation_id": "1", "in_reply_to_user_id": "9998",
                            "referenced_tweets": [{"type": "replied_to", "id": "1"}], "created_at": "2026-10-16T10:00:00.000Z"}
    app.x.tweets_db["1"] = {"id": "1", "author_id": "9998", "text": "元", "conversation_id": "1"}
    _, d = api.handle("POST", "/api/diagnose/tweet", {}, {"input": tid, "account_id": "9998"})[:2]
    assert d["directed_at_me"] is True                                           # Bの投稿への返信
    _, d = api.handle("POST", "/api/diagnose/tweet", {}, {"input": tid, "account_id": "9999"})[:2]
    assert d["directed_at_me"] is False
    api.handle("POST", "/api/diagnose/tweet", {}, {"input": tid, "account_id": "9998", "ingest": True})
    assert items(app)[0]["account_id"] == "9998"


def test_reset_cursor_can_target_one_account(app):
    api = connect(app, 2)
    first_run(app)
    api.handle("POST", "/api/jobs/reset-cursor", {}, {"mode": "from_now", "account_id": "9998"})
    assert app.repo.get("state", "cursor.9998") is None and app.repo.get("state", "cursor") is not None
    api.handle("POST", "/api/jobs/reset-cursor", {}, {"mode": "from_now"})
    assert app.repo.get("state", "cursor") is None


def test_no_account_means_not_connected(app):
    r = app.jobs.run("manual")
    assert r["status"] == "error" and "接続されていません" in r["message"]
    with pytest.raises(AuthRequired):
        app.tokens.get_access_token("12345")
