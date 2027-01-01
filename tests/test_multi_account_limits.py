"""複数アカウント（段階2）: アカウント別の上限・定型文・送信キューの間隔・会話の上限。"""
from test_actions import drain, only_rule
from test_multi_account import connect, first_run, items
from xronix.api import Api


def setup(app, n=2):
    api = connect(app, n)
    first_run(app)
    app.settings.update("safety", {"auto_daily_limit": 50, "daily_limit": 50, "like_daily_limit": 50, "conversation_reply_limit": 50, "author_daily_limit": 50})
    app.settings.update("send", {"queue_interval_seconds": 10, "queue_jitter_seconds": 0})
    return api


def auto_rule(app):
    only_rule(app, categories=["fan"], actions=[{"type": "send_reply", "source": "template"}])


def feed(app, a_n, b_n):
    app.x.add_mentions(["可愛い"] * a_n, [str(100 + i) for i in range(a_n)], account="9999")
    app.x.add_mentions(["可愛い"] * b_n, [str(200 + i) for i in range(b_n)], account="9998")
    app.jobs.run("manual")


def by_account(app, state):
    out = {}
    for m in items(app):
        if m["state"] == state:
            out[m["account_id"]] = out.get(m["account_id"], 0) + 1
    return out


def test_account_limits_are_validated_and_saved(app):
    api = setup(app)
    assert api.handle("PUT", "/api/accounts/9998", {}, {"daily_limit": 3, "auto_daily_limit": 2, "like_daily_limit": 4, "interval_seconds": 300})[0] == 200
    assert app.accounts.limit("9998", "auto_daily_limit") == 2 and app.accounts.limit("9999", "auto_daily_limit") == 0
    for bad in ({"daily_limit": -1}, {"daily_limit": 101}, {"interval_seconds": 3601}, {"daily_limit": "5"}, {"daily_limit": True}):
        assert api.handle("PUT", "/api/accounts/9998", {}, bad)[0] == 400
    assert api.handle("PUT", "/api/accounts/1", {}, {"daily_limit": 1})[0] == 404
    assert [a["limits"].get("daily_limit") for a in api.handle("GET", "/api/accounts")[1]["items"]] == [None, 3]
    app.accounts.upsert("9998", "example_mock2", "2026-10-18T00:00:00.000Z")         # 再接続しても、上限は残る
    assert app.accounts.limit("9998", "daily_limit") == 3


def test_auto_send_limit_per_account_and_overall(app):
    api = setup(app)
    auto_rule(app)
    api.handle("PUT", "/api/accounts/9998", {}, {"auto_daily_limit": 2})
    feed(app, 3, 4)
    assert by_account(app, "send_queued") == {"9999": 3, "9998": 2}                 # Bは2件まで。残りは承認待ち
    assert by_account(app, "pending") == {"9998": 2}
    app.settings.update("safety", {"auto_daily_limit": 4})                            # 全体の上限も効く
    app.x.add_mentions(["可愛い"], ["300"], account="9999")
    app.jobs.run("manual")
    assert sum(by_account(app, "send_queued").values()) == 5                          # 全体は、すでに5件 → 増えない


def test_send_limit_per_account_blocks_only_that_account(app, clock):
    api = setup(app)
    auto_rule(app)
    api.handle("PUT", "/api/accounts/9998", {}, {"daily_limit": 1})
    feed(app, 2, 3)
    drain(app, clock)
    sent = [s["account"] for s in app.x.sent]
    assert sent.count("9999") == 2 and sent.count("9998") == 1
    assert app.sender.sent_today_by_account() == {"9999": 2, "9998": 1} and app.sender.sent_today() == 3
    left = [m for m in items(app) if m["account_id"] == "9998" and m["state"] != "sent"]
    assert len(left) == 2 and all(m["state"] == "review" and "このアカウントの" in m["error"] for m in left)


def test_like_limit_per_account(app):
    api = setup(app)
    only_rule(app, categories=["fan"], actions=[{"type": "like"}])
    api.handle("PUT", "/api/accounts/9998", {}, {"like_daily_limit": 1})
    feed(app, 2, 3)
    assert [u for _, u in app.x.liked_by].count("9999") == 2 and [u for _, u in app.x.liked_by].count("9998") == 1


def test_templates_per_account_with_shared_fallback(app):
    api = setup(app)
    for t in app.templates.list():
        app.templates.delete(t["id"])
    shared = app.templates.create("fan", "共通の文面です")
    assert api.handle("POST", "/api/templates", {}, {"category": "fan", "text": "Bだけの文面です", "account_id": "9998"})[0] == 201
    assert api.handle("POST", "/api/templates", {}, {"category": "fan", "text": "x", "account_id": "1"})[0] == 400
    assert app.templates.pick("fan", account_id="9998")["text"] == "Bだけの文面です"
    assert app.templates.pick("fan", account_id="9999")["id"] == shared["id"]        # Aは専用が無いので、共通
    assert app.templates.pick("fan")["id"] == shared["id"]
    only_rule(app, categories=["fan"], actions=[{"type": "queue_reply", "source": "template", "template_category": "fan"}])
    feed(app, 1, 1)
    drafts = {m["account_id"]: m["draft_text"] for m in items(app)}
    assert drafts == {"9999": "共通の文面です", "9998": "Bだけの文面です"}


def test_conversation_limits_are_counted_per_account(app, clock):
    api = setup(app)
    auto_rule(app)
    app.settings.update("safety", {"author_daily_limit": 1})
    app.x.add_mentions(["可愛い"], ["777"], account="9999")
    app.x.add_mentions(["可愛い"], ["777"], account="9998")                          # 同じ人が、2つのアカウントに
    app.jobs.run("manual")
    assert by_account(app, "send_queued") == {"9999": 1, "9998": 1}                  # 別々に数えるので、両方に返信できる
    app.x.add_mentions(["可愛い2"], ["777"], account="9999")
    app.jobs.run("manual")
    assert by_account(app, "send_queued") == {"9999": 1, "9998": 1}                  # 同じアカウントへの2回目は、止まる
    assert sum(1 for m in items(app) if "上限" in (m.get("error") or "") or any("上限" in a.get("detail", "") for a in m.get("actions", []))) >= 1


def test_per_account_interval_in_send_queue(app, clock):
    api = setup(app)
    auto_rule(app)
    app.settings.update("send", {"queue_interval_seconds": 10, "queue_jitter_seconds": 0})
    api.handle("PUT", "/api/accounts/9999", {}, {"interval_seconds": 600})
    feed(app, 2, 1)
    q = app.sendq.queued()
    assert [m["account_id"] for m in q] == ["9999", "9999", "9998"]
    clock.advance(seconds=20); assert app.sendq.tick("schedule")["account_id"] == "9999"
    clock.advance(seconds=20)
    sent = app.sendq.tick("schedule")
    assert sent["account_id"] == "9998"                                              # Aは600秒あくまで待つので、先にBを送る
    clock.advance(seconds=20)
    assert app.sendq.tick("schedule") is None                                        # Aは、まだ
    assert app.sendq.next_at()
    clock.advance(seconds=600)
    assert app.sendq.tick("schedule")["account_id"] == "9999"
    assert not app.sendq.queued()


def test_cancel_queued_refunds_both_counters(app):
    api = setup(app)
    auto_rule(app)
    api.handle("PUT", "/api/accounts/9998", {}, {"auto_daily_limit": 1})
    feed(app, 0, 1)
    m = app.sendq.queued()[0]
    assert api.handle("POST", "/api/sendq/cancel", {}, {"id": m["id"]})[0] == 200
    app.x.add_mentions(["可愛い"], ["555"], account="9998")
    app.jobs.run("manual")
    assert any(x["account_id"] == "9998" for x in app.sendq.queued())               # 枠が戻っているので、また入る


def test_telegram_message_names_the_account_only_with_several(app):
    api = connect(app, 1)
    first_run(app)
    only_rule(app, categories=["fan"], actions=[{"type": "queue_reply", "source": "template", "template_category": "fan"}])
    app.x.add_mentions(["可愛い"], ["1"], account="9999")
    app.jobs.run("manual")
    m = items(app)[0]
    assert "アカウント:" not in app.telegram.format_item(m)                          # 1つだけなら、出さない
    connect(app, 1)
    first_run(app)                                                                   # 2つ目の、初回
    assert "アカウント: @example_mock\n" in app.telegram.format_item(m)
    app.x.add_mentions(["可愛い"], ["2"], account="9998")
    app.jobs.run("manual")
    b = [x for x in items(app) if x["account_id"] == "9998"][0]
    assert "アカウント: @example_mock2" in app.telegram.format_item(b, "✅ 承認しました")


def test_stats_by_account(app):
    api = setup(app)
    only_rule(app, categories=["fan"], actions=[{"type": "queue_reply", "source": "template", "template_category": "fan"}])
    feed(app, 2, 1)
    st = api.handle("GET", "/api/stats")[1]
    rows = {a["username"]: a for a in st["by_account"]}
    assert rows["example_mock"]["received"] == 2 and rows["example_mock2"]["received"] == 1 and rows["example_mock"]["pending"] == 2
    assert st["total_mentions"] == 3


def test_stats_has_no_breakdown_for_one_account(app):
    api = connect(app, 1)
    assert api.handle("GET", "/api/stats")[1]["by_account"] == []
