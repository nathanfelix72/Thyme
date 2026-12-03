"""Public comments on Thyme library recipes: posting, paging, deleting, guardrails, rate limits, reports."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.main import app
from app.modules.recipes import comments as c
from app.modules.recipes.comments import LocalCommentStore, MongoCommentStore, RateLimited
from app.modules.recipes.schemas import Recipe
from app.modules.recipes.shared_library import SHARED_USER_ID
from app.modules.recipes.store import get_recipe_store
from app.modules.shared.auth import AuthUser, get_current_user

RID = "thyme-r1"
T0 = datetime(2030, 3, 5, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def library(client):
    get_recipe_store().put(Recipe(user_id=SHARED_USER_ID, recipe_id=RID, source="upload", title="Zuppa Toscana"))
    get_recipe_store().put(Recipe(user_id=SHARED_USER_ID, recipe_id="thyme-r2", source="upload", title="Other"))
    get_recipe_store().put(Recipe(user_id="local-dev", recipe_id="mine", source="upload", title="My own"))


def as_user(client, uid, **kw):
    return {"X-User-Id": uid, **kw}


def post(client, uid, text, rid=RID):
    return client.post(f"/api/recipes/shared/{rid}/comments", json={"text": text}, headers=as_user(client, uid))


def listing(client, uid, rid=RID, **params):
    return client.get(f"/api/recipes/shared/{rid}/comments", params=params, headers=as_user(client, uid))


def name(client, uid, display):
    assert client.put("/api/settings", json={"display_name": display}, headers=as_user(client, uid)).status_code == 200


@pytest.fixture()
def admin(client):
    """Make requests from the user "root" count as admins."""
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id="root", groups=["admins"])
    yield
    app.dependency_overrides.pop(get_current_user, None)


def seed(n, user="alice", rid=RID, start=T0, step=timedelta(minutes=2)):
    """n comments straight into the store, spaced out so the rate limit isn't involved."""
    store = c.get_comment_store()
    return [c.post_comment(store, recipe_id=rid, user_id=user, author="Alice", text=f"comment {i}", now=start + step * i) for i in range(n)]


# ---- posting and reading ---------------------------------------------------------------------------------------------


def test_anyone_signed_in_can_post_and_read(client):
    name(client, "alice", "Alice")
    res = post(client, "alice", "Loved this soup!")
    assert res.status_code == 201
    body = res.json()
    assert (body["text"], body["author"], body["recipe_id"], body["mine"], body["can_delete"]) == ("Loved this soup!", "Alice", RID, True, True)
    assert body["created_at"].endswith("Z") and "user_id" not in body and "reported_by" not in body
    seen = listing(client, "bob").json()["comments"]  # someone else reads it
    assert [(x["text"], x["author"], x["mine"], x["can_delete"]) for x in seen] == [("Loved this soup!", "Alice", False, False)]


def test_the_author_name_is_a_snapshot_and_never_the_email(client):
    post(client, "carol", "No display name set")
    name(client, "alice", "Alice")
    post(client, "alice", "First")
    name(client, "alice", "Alicia")  # renamed later
    post(client, "alice", "Second")
    by_text = {x["text"]: x["author"] for x in listing(client, "bob").json()["comments"]}
    assert by_text == {"No display name set": "A Thyme cook", "First": "Alice", "Second": "Alicia"}


def test_newest_first_and_paged_with_a_cursor(client):
    seed(25)
    first = listing(client, "bob").json()
    assert [x["text"] for x in first["comments"]] == [f"comment {i}" for i in range(24, 14, -1)]  # newest first, 10 by default
    assert first["next"]
    second = listing(client, "bob", before=first["next"]).json()
    third = listing(client, "bob", before=second["next"]).json()
    assert [len(first["comments"]), len(second["comments"]), len(third["comments"])] == [10, 10, 5]
    assert third["next"] is None and second["next"]
    everything = [x["text"] for page in (first, second, third) for x in page["comments"]]
    assert everything == [f"comment {i}" for i in range(24, -1, -1)] and len(set(everything)) == 25  # no gaps, no repeats


def test_page_size_can_be_chosen_but_is_capped(client):
    seed(12)
    assert len(listing(client, "bob", limit=3).json()["comments"]) == 3
    assert listing(client, "bob", limit=0).status_code == 422
    assert listing(client, "bob", limit=500).status_code == 422
    exact = listing(client, "bob", limit=12).json()
    assert len(exact["comments"]) == 12 and exact["next"] is None  # exactly one page: nothing more


def test_comments_belong_to_their_recipe(client):
    post(client, "alice", "On the soup")
    assert listing(client, "bob", rid="thyme-r2").json()["comments"] == []


def test_only_library_recipes_have_comments(client):
    for rid in ("thyme-nope", "mine"):
        assert listing(client, "bob", rid=rid).status_code == 404
        assert post(client, "bob", "hi", rid=rid).status_code == 404


def test_signing_in_is_required_outside_local_dev(client, monkeypatch):
    from app.modules.shared import config

    monkeypatch.setattr(config, "ALLOW_ANON", False)
    assert client.get(f"/api/recipes/shared/{RID}/comments").status_code == 401
    assert client.post(f"/api/recipes/shared/{RID}/comments", json={"text": "hi"}).status_code == 401


# ---- guardrails -------------------------------------------------------------------------------------------------------


def test_text_is_trimmed_and_counted_after_trimming(client):
    assert post(client, "alice", "   padded   ").json()["text"] == "padded"
    assert post(client, "bob", " " + "x" * 1000 + " ").status_code == 201  # 1000 characters once trimmed
    assert post(client, "carol", "x" * 1001).status_code == 400
    assert "1000" in post(client, "carol", "x" * 1001).json()["detail"]


@pytest.mark.parametrize("text", ["", " ", "\n\n", "\t \n"])
def test_empty_comments_are_rejected(client, text):
    assert post(client, "alice", text).status_code == 400
    assert listing(client, "alice").json()["comments"] == []


@pytest.mark.parametrize("text", [
    "bad\x00byte", "bell\x07", "tab\there", "escape \x1b[31mred", "delete\x7f", "next\x85line", "line\u2028sep",
    "reverse \u202etxt.exe", "zero\u200bwidth", "bom\ufeff", "soft\u00adhyphen", "isolate \u2066x\u2069",
])
def test_control_and_invisible_characters_are_rejected(client, text):
    res = post(client, "alice", text)
    assert res.status_code == 400 and "plain text" in res.json()["detail"]


def test_ordinary_text_with_line_breaks_and_emoji_is_fine(client):
    text = "Great!\n\nMade it twice \U0001F44D \U0001F468\u200d\U0001F469\u200d\U0001F467 Thanks, Zoë – café, naïve."
    assert post(client, "alice", text).json()["text"] == text
    assert post(client, "bob", "one\r\ntwo\rthree").json()["text"] == "one\ntwo\nthree"  # line endings are normalised


def test_html_is_stored_and_returned_as_plain_text(client):
    nasty = '<script>alert("x")</script> <img src=x onerror=alert(1)> &amp; <b>bold</b>'
    assert post(client, "alice", nasty).json()["text"] == nasty
    assert listing(client, "bob").json()["comments"][0]["text"] == nasty  # unchanged: the browser shows it as text


def test_non_string_text_is_rejected(client):
    assert client.post(f"/api/recipes/shared/{RID}/comments", json={"text": 5}, headers=as_user(client, "a")).status_code == 422
    assert client.post(f"/api/recipes/shared/{RID}/comments", json={}, headers=as_user(client, "a")).status_code == 422


# ---- the rate limit -----------------------------------------------------------------------------------------------------


def test_three_a_minute_per_user(client):
    for i in range(3):
        assert post(client, "alice", f"c{i}").status_code == 201
    blocked = post(client, "alice", "c3")
    assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60" and "too fast" in blocked.json()["detail"]
    assert post(client, "bob", "other user is fine").status_code == 201
    assert [x["text"] for x in listing(client, "bob").json()["comments"]].count("c3") == 0  # the blocked one wasn't saved


def test_the_limits_are_named_constants():
    assert (c.RATE_LIMIT_PER_MINUTE, c.RATE_LIMIT_PER_DAY, c.MAX_CHARS) == (3, 30, 1000)


def test_the_minute_window_rolls_and_the_daily_cap_holds(tmp_data):
    store = LocalCommentStore()

    def p(i, at):
        return c.post_comment(store, recipe_id=RID, user_id="alice", author=None, text=f"c{i}", now=at)

    for i in range(3):
        p(i, T0 + timedelta(seconds=i))
    with pytest.raises(RateLimited):
        p(3, T0 + timedelta(seconds=30))
    p(3, T0 + timedelta(seconds=62))  # the first one has aged out of the minute
    # 30 comments in a day, spread out so the per-minute limit never bites
    day = T0 + timedelta(hours=1)
    store2 = LocalCommentStore(root=store.root.parent / "another")
    for i in range(30):
        c.post_comment(store2, recipe_id=RID, user_id="bob", author=None, text=f"d{i}", now=day + timedelta(minutes=10 * i))
    with pytest.raises(RateLimited, match="daily limit"):
        c.post_comment(store2, recipe_id=RID, user_id="bob", author=None, text="one too many", now=day + timedelta(minutes=10 * 30))
    c.post_comment(store2, recipe_id=RID, user_id="bob", author=None, text="a day later", now=day + timedelta(days=1, minutes=1))  # rolling window


def test_the_limit_counts_every_recipe(tmp_data):
    store = LocalCommentStore()
    for i, rid in enumerate((RID, "thyme-r2", RID)):
        c.post_comment(store, recipe_id=rid, user_id="alice", author=None, text="x", now=T0 + timedelta(seconds=i))
    with pytest.raises(RateLimited):
        c.post_comment(store, recipe_id="thyme-r2", user_id="alice", author=None, text="x", now=T0 + timedelta(seconds=5))


# ---- deleting -------------------------------------------------------------------------------------------------------------


def delete(client, uid, comment_id, rid=RID):
    return client.delete(f"/api/recipes/shared/{rid}/comments/{comment_id}", headers=as_user(client, uid))


def test_you_can_delete_your_own_comment(client):
    mine = post(client, "alice", "mine").json()
    assert delete(client, "alice", mine["comment_id"]).json() == {"deleted": True}
    assert listing(client, "alice").json()["comments"] == []
    assert delete(client, "alice", mine["comment_id"]).status_code == 404  # already gone


def test_someone_else_cannot_delete_it(client):
    mine = post(client, "alice", "mine").json()
    assert delete(client, "bob", mine["comment_id"]).status_code == 403
    assert [x["text"] for x in listing(client, "alice").json()["comments"]] == ["mine"]


def test_admins_can_delete_any_comment(client, admin):
    app.dependency_overrides.pop(get_current_user)
    theirs = post(client, "alice", "rude comment").json()
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id="root", groups=["admins"])
    assert listing(client, "root").json()["comments"][0]["can_delete"] is True
    assert client.delete(f"/api/recipes/shared/{RID}/comments/{theirs['comment_id']}").json() == {"deleted": True}
    assert listing(client, "root").json()["comments"] == []


def test_a_comment_id_only_works_for_its_own_recipe(client):
    mine = post(client, "alice", "mine").json()
    assert delete(client, "alice", mine["comment_id"], rid="thyme-r2").status_code == 404
    assert delete(client, "alice", "nonsense").status_code == 404
    assert delete(client, "alice", "20300305T000000000000Z-deadbeef").status_code == 404


def test_comment_ids_carry_their_time(tmp_data):
    cid = c.new_comment_id(T0)
    assert c.created_at_of(cid) == "2030-03-05T12:00:00.000000Z" and c.created_at_of("junk") is None


# ---- reporting --------------------------------------------------------------------------------------------------------------


def test_a_reported_comment_is_hidden_for_the_reporter_only(client):
    rude = post(client, "alice", "rude").json()
    post(client, "carol", "fine")
    assert client.post(f"/api/recipes/shared/{RID}/comments/{rude['comment_id']}/report", headers=as_user(client, "bob")).json() == {"reported": True}
    assert [x["text"] for x in listing(client, "bob").json()["comments"]] == ["fine"]  # gone for the reporter...
    assert sorted(x["text"] for x in listing(client, "carol").json()["comments"]) == ["fine", "rude"]  # ...still there for everyone else
    assert client.post(f"/api/recipes/shared/{RID}/comments/{rude['comment_id']}/report", headers=as_user(client, "bob")).status_code == 200  # twice is harmless


def test_you_cannot_report_your_own_or_a_missing_comment(client):
    mine = post(client, "alice", "mine").json()
    assert client.post(f"/api/recipes/shared/{RID}/comments/{mine['comment_id']}/report", headers=as_user(client, "alice")).status_code == 400
    assert client.post(f"/api/recipes/shared/{RID}/comments/nope/report", headers=as_user(client, "bob")).status_code == 404


def test_hidden_comments_do_not_break_paging(client):
    comments = seed(14)
    for comment in comments[2:12]:  # bob reports ten of them
        client.post(f"/api/recipes/shared/{RID}/comments/{comment.comment_id}/report", headers=as_user(client, "bob"))
    texts = []
    cursor = None
    for _ in range(5):
        page = listing(client, "bob", **({"before": cursor} if cursor else {}), limit=2).json()
        texts += [x["text"] for x in page["comments"]]
        cursor = page["next"]
        if not cursor:
            break
    assert texts == ["comment 13", "comment 12", "comment 1", "comment 0"]  # the 2..11 run was skipped, nothing lost


def test_admins_see_what_was_reported_and_can_dismiss_or_delete(client):
    rude = post(client, "alice", "rude").json()
    other = post(client, "carol", "also rude").json()
    for who in ("bob", "dave"):
        client.post(f"/api/recipes/shared/{RID}/comments/{rude['comment_id']}/report", headers=as_user(client, who))
    client.post(f"/api/recipes/shared/{RID}/comments/{other['comment_id']}/report", headers=as_user(client, "bob"))
    assert client.get("/api/admin/comment-reports", headers=as_user(client, "bob")).status_code == 403  # not an admin
    app.dependency_overrides[get_current_user] = lambda: AuthUser(user_id="root", groups=["admins"])
    try:
        flagged = client.get("/api/admin/comment-reports").json()["comments"]
        assert {(x["text"], x["reports"]) for x in flagged} == {("rude", 2), ("also rude", 1)}
        assert client.post(f"/api/admin/comment-reports/{RID}/{rude['comment_id']}/dismiss").json() == {"dismissed": True}
        assert [x["text"] for x in client.get("/api/admin/comment-reports").json()["comments"]] == ["also rude"]
        assert client.post(f"/api/admin/comment-reports/{RID}/nope/dismiss").status_code == 404
        client.delete(f"/api/recipes/shared/{RID}/comments/{other['comment_id']}")
        assert client.get("/api/admin/comment-reports").json()["comments"] == []
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert "rude" in [x["text"] for x in listing(client, "bob").json()["comments"]]  # dismissed: visible to the reporter again


# ---- stores -------------------------------------------------------------------------------------------------------------------


def test_store_selection(tmp_data, monkeypatch):
    from app.modules.shared import config

    assert isinstance(c.get_comment_store(), LocalCommentStore)
    monkeypatch.setattr(config, "MONGO_URI", "mongodb://example")
    monkeypatch.setattr(c, "_mongo_collection", lambda: object())
    assert isinstance(c.get_comment_store(), MongoCommentStore)
    monkeypatch.setattr(config, "THYME_ENV", "aws")
    monkeypatch.setattr(c.DynamoCommentStore, "__init__", lambda self, *a, **k: None)
    assert isinstance(c.get_comment_store(), c.DynamoCommentStore)


class FakeTable:
    """Just enough of a DynamoDB table (hash + range key, one GSI, filter scan) to exercise DynamoCommentStore."""

    def __init__(self):
        self.items: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple] = []

    @staticmethod
    def _conditions(expression) -> dict[str, tuple[str, object]]:
        out: dict[str, tuple[str, object]] = {}

        def walk(e):
            built = e.get_expression()
            if built["operator"] == "AND":
                for v in built["values"]:
                    walk(v)
            else:
                key, value = built["values"]
                out[key.name] = (built["operator"], value)

        walk(expression)
        return out

    def put_item(self, Item):
        self.items[(Item["recipe_id"], Item["sk"])] = dict(Item)

    def get_item(self, Key):
        item = self.items.get((Key["recipe_id"], Key["sk"]))
        return {"Item": dict(item)} if item else {}

    def delete_item(self, Key):
        self.items.pop((Key["recipe_id"], Key["sk"]), None)

    def query(self, KeyConditionExpression, IndexName=None, ScanIndexForward=True, Limit=None, Select=None):
        self.calls.append(("query", IndexName, Select))
        cond = self._conditions(KeyConditionExpression)
        rows = list(self.items.values())
        for name, (op, value) in cond.items():
            rows = [r for r in rows if name in r and {"=": r[name] == value, "<": r[name] < value, ">=": r[name] >= value}[op]]
        rows.sort(key=lambda r: r["sk"], reverse=not ScanIndexForward)
        rows = rows[:Limit] if Limit else rows
        return {"Count": len(rows)} if Select == "COUNT" else {"Items": [dict(r) for r in rows]}

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues=None):
        item = self.items[(Key["recipe_id"], Key["sk"])]
        if UpdateExpression.startswith("ADD"):
            item["reported_by"] = set(item.get("reported_by") or ()) | ExpressionAttributeValues[":r"]
        else:
            item.pop("reported_by", None)

    def scan(self, FilterExpression=None, ExclusiveStartKey=None):
        return {"Items": [dict(i) for i in self.items.values() if "reported_by" in i]}


def test_the_dynamo_store_uses_the_documented_keys_and_index():
    store = c.DynamoCommentStore.__new__(c.DynamoCommentStore)
    store._table = FakeTable()
    made = [c.post_comment(store, recipe_id=RID, user_id="alice", author="A", text=f"t{i}", now=T0 + timedelta(minutes=i)) for i in range(3)]
    assert all(rid == RID and sk == f"{m.created_at}#{m.comment_id}" for (rid, sk), m in zip(sorted(store._table.items), made))  # PK recipe_id, SK created_at#comment_id
    assert [x.text for x in store.page(RID, limit=2)] == ["t2", "t1"]  # newest first
    assert [x.text for x in store.page(RID, limit=5, before=made[1].sk)] == ["t0"]
    assert store.get(RID, made[0].comment_id).text == "t0" and store.get("other", made[0].comment_id) is None
    assert store.count_since("alice", c.iso(T0 + timedelta(minutes=1))) == 2
    assert ("query", "user_id-created_at-index", "COUNT") in store._table.calls  # the rate limit reads the user_id + created_at index
    assert store.report(RID, made[0].comment_id, "bob") and store.report(RID, made[0].comment_id, "bob")
    assert [x.reported_by for x in store.flagged()] == [["bob"]]
    assert store.clear_reports(RID, made[0].comment_id) and store.flagged() == []
    assert store.delete(RID, made[1].comment_id) is True and store.delete(RID, made[1].comment_id) is False
    assert [x.text for x in store.page(RID, limit=5)] == ["t2", "t0"]
