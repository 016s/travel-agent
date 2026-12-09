"""公开部署的保护(ADR-0010):访问口令、按浏览器隔离会话、按 IP 限流。

只在配了 ACCESS_CODE 时生效;没配时和以前一样(其余所有测试就是这样跑的)。
"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import guard
from app.main import _cors_origins, app, get_chat_model, get_store
from app.store import ConversationStore

from fakes import ScriptedChatModel
from test_chat_api import parse_sse

CODE = "voyage-2026"
ALICE = "a" * 32
BOB = "b" * 32


@pytest.fixture
def store(tmp_path):
    s = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: s
    yield s
    app.dependency_overrides.clear()


@pytest.fixture
def public(monkeypatch, store):
    """公开部署模式。返回的 helper 默认带正确口令和 Alice 的浏览器标识。"""
    monkeypatch.setenv("ACCESS_CODE", CODE)
    client = TestClient(app)

    def call(method: str, path: str, *, code: str | None = CODE, who: str | None = ALICE, **kw):
        headers = {}
        if code is not None:
            headers["X-Access-Code"] = code
        if who is not None:
            headers["X-Client-Id"] = who
        return client.request(method, path, headers=headers, **kw)

    return call


def chat_body():
    return {"messages": [{"role": "user", "content": "你好"}]}


# --- 口令 -------------------------------------------------------------------------------


def test_without_access_code_configured_nothing_is_required(store):
    client = TestClient(app)

    assert client.get("/api/conversations").status_code == 200
    assert client.get("/api/access").json() == {"required": False, "ok": True}


def test_every_api_needs_the_code_in_public_mode_except_health_and_the_code_check(public):
    assert public("GET", "/api/health", code=None, who=None).status_code == 200
    assert public("GET", "/api/access", code=None, who=None).status_code == 200
    for method, path in [
        ("GET", "/api/conversations"),
        ("POST", "/api/conversations"),
        ("GET", "/api/map/config"),
        ("POST", "/api/chat"),
        ("POST", "/api/export/pdf"),
        ("POST", "/api/map/route"),
    ]:
        assert public(method, path, code=None).status_code == 401, path
        assert public(method, path, code="wrong").status_code == 401, path
        guard.reset()  # 上面输错的口令会累计,这里只看每个接口都拦,不让它们互相把 IP 锁住


def test_the_right_code_gets_in_and_the_check_endpoint_says_so(public):
    assert public("GET", "/api/conversations").status_code == 200
    assert public("GET", "/api/access", code=None).json() == {"required": True, "ok": False}
    assert public("GET", "/api/access", code="wrong").json() == {"required": True, "ok": False}
    assert public("GET", "/api/access").json() == {"required": True, "ok": True}


def test_the_code_is_trimmed_and_a_blank_configured_code_means_public_mode_is_off(monkeypatch, store):
    monkeypatch.setenv("ACCESS_CODE", "  ")
    assert TestClient(app).get("/api/conversations").status_code == 200

    monkeypatch.setenv("ACCESS_CODE", f" {CODE} ")
    headers = {"X-Access-Code": f" {CODE}", "X-Client-Id": ALICE}
    assert TestClient(app).get("/api/conversations", headers=headers).status_code == 200


def test_too_many_wrong_codes_lock_the_ip_even_for_the_right_code(public):
    for _ in range(guard.MAX_WRONG_CODES):
        assert public("GET", "/api/conversations", code="wrong").status_code == 401

    locked = public("GET", "/api/conversations", code=CODE)

    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) >= 1
    assert public("GET", "/api/access", code=CODE).status_code == 429
    assert public("GET", "/api/health", code=None, who=None).status_code == 200  # 探活不受影响


def test_a_missing_code_is_not_counted_as_a_wrong_one(public):
    for _ in range(guard.MAX_WRONG_CODES + 5):
        assert public("GET", "/api/conversations", code=None).status_code == 401

    assert public("GET", "/api/conversations").status_code == 200  # 还没输入口令的请求不会把人锁住


# --- 会话隔离 ---------------------------------------------------------------------------


def test_a_browser_only_sees_its_own_conversations(public):
    mine = public("POST", "/api/conversations", who=ALICE).json()
    theirs = public("POST", "/api/conversations", who=BOB).json()

    assert [c["id"] for c in public("GET", "/api/conversations", who=ALICE).json()] == [mine["id"]]
    assert [c["id"] for c in public("GET", "/api/conversations", who=BOB).json()] == [theirs["id"]]


def test_someone_elses_conversation_looks_like_it_does_not_exist(public, store):
    mine = public("POST", "/api/conversations", who=ALICE).json()
    note = store.add_note(mine["id"], text="不吃辣", topic="口味", source="stated").note
    path = f"/api/conversations/{mine['id']}"

    assert public("GET", path, who=BOB).status_code == 404
    assert public("DELETE", path, who=BOB).status_code == 404
    assert public("PATCH", f"{path}/notes/{note.id}", who=BOB, json={"text": "改掉"}).status_code == 404
    assert public("DELETE", f"{path}/notes/{note.id}", who=BOB).status_code == 404
    # 和真的不存在的会话一模一样,不透露它存在
    assert public("GET", "/api/conversations/" + "0" * 32, who=BOB).status_code == 404
    # 主人不受影响,东西也没被动过
    assert public("GET", path, who=ALICE).json()["notes"][0]["text"] == "不吃辣"
    assert public("DELETE", path, who=ALICE).status_code == 204


def test_chatting_into_someone_elses_conversation_is_refused_and_writes_nothing(public, store):
    mine = public("POST", "/api/conversations", who=ALICE).json()
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["不该出现"])

    res = public(
        "POST",
        "/api/chat",
        who=BOB,
        json={"conversation_id": mine["id"], "messages": [{"role": "user", "content": "你好"}]},
    )

    assert res.status_code == 404
    assert store.get(mine["id"]).messages == []


def test_a_conversation_created_by_chat_belongs_to_the_browser_that_started_it(public, store):
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好的"])

    res = public(
        "POST",
        "/api/chat",
        who=ALICE,
        json={"create_conversation": True, "messages": [{"role": "user", "content": "你好"}]},
    )

    conv_id = parse_sse(res.text)[0][1]["id"]
    assert store.owner_of(conv_id) == ALICE
    assert [c["id"] for c in public("GET", "/api/conversations", who=ALICE).json()] == [conv_id]
    assert public("GET", "/api/conversations", who=BOB).json() == []


@pytest.mark.parametrize("who", [None, "", "short", "A" * 32, "g" * 32, "a" * 33])
def test_a_missing_or_malformed_browser_id_is_rejected(public, who):
    assert public("GET", "/api/conversations", who=who).status_code == 400


def test_without_public_mode_conversations_are_not_isolated(store):
    client = TestClient(app)
    a = client.post("/api/conversations", headers={"X-Client-Id": ALICE}).json()

    assert [c["id"] for c in client.get("/api/conversations", headers={"X-Client-Id": BOB}).json()] == [a["id"]]
    assert store.owner_of(a["id"]) == ""


def test_an_old_database_without_the_owner_column_is_upgraded(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, itinerary TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO conversations VALUES ('old1', '旧行程', NULL, 'x', 'x');
        """
    )
    conn.commit()
    conn.close()

    store = ConversationStore(db)

    assert store.owner_of("old1") == ""
    assert [c.id for c in store.list()] == ["old1"]  # 不隔离时旧会话照常能看到
    assert store.list(ALICE) == []  # 公开部署时它不属于任何访客


# --- 限流 -------------------------------------------------------------------------------


def test_chat_is_limited_per_minute_per_ip(public, monkeypatch):
    monkeypatch.setenv("LIMIT_CHAT_PER_MINUTE", "3")
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好"] * 10)

    codes = [public("POST", "/api/chat", json=chat_body()).status_code for _ in range(5)]

    assert codes == [200, 200, 200, 429, 429]
    assert "Retry-After" in public("POST", "/api/chat", json=chat_body()).headers


def test_chat_is_limited_per_day_per_ip(public, monkeypatch):
    monkeypatch.setenv("LIMIT_CHAT_PER_DAY", "2")
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好"] * 10)

    codes = [public("POST", "/api/chat", json=chat_body()).status_code for _ in range(3)]

    assert codes == [200, 200, 429]
    assert "今天" in public("POST", "/api/chat", json=chat_body()).json()["detail"]


def test_chat_has_a_daily_total_for_the_whole_site(public, monkeypatch):
    monkeypatch.setenv("LIMIT_CHAT_PER_DAY_TOTAL", "2")
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好"] * 10)
    headers = {"X-Access-Code": CODE, "X-Client-Id": ALICE}

    def post_from(ip: str):
        return TestClient(app, client=(ip, 5000)).post("/api/chat", json=chat_body(), headers=headers)

    assert post_from("10.0.0.1").status_code == 200
    assert post_from("10.0.0.2").status_code == 200
    assert post_from("10.0.0.3").status_code == 429  # 这个 IP 自己没超,但全站今天的总数用完了


def test_each_ip_has_its_own_allowance(public, monkeypatch):
    monkeypatch.setenv("LIMIT_CHAT_PER_MINUTE", "1")
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好"] * 10)
    headers = {"X-Access-Code": CODE, "X-Client-Id": ALICE}
    first = TestClient(app, client=("10.0.0.1", 5000))
    second = TestClient(app, client=("10.0.0.2", 5000))

    assert first.post("/api/chat", json=chat_body(), headers=headers).status_code == 200
    assert first.post("/api/chat", json=chat_body(), headers=headers).status_code == 429
    assert second.post("/api/chat", json=chat_body(), headers=headers).status_code == 200


def test_pdf_export_and_route_map_are_limited_too(public, monkeypatch):
    monkeypatch.setitem(guard.DEFAULT_LIMITS, "export", (2, 100))
    monkeypatch.setitem(guard.DEFAULT_LIMITS, "map", (2, 100))
    itinerary = {"destination": "成都", "days": [{"day": 1, "items": []}]}

    exports = [public("POST", "/api/export/pdf", json=itinerary).status_code for _ in range(3)]
    routes = [
        public("POST", "/api/map/route", json={"city": "成都", "places": ["武侯祠"]}).status_code for _ in range(3)
    ]

    assert exports == [200, 200, 429]
    assert routes[2] == 429 and 429 not in routes[:2]


def test_requests_refused_for_a_missing_code_do_not_use_up_the_allowance(public, monkeypatch):
    monkeypatch.setenv("LIMIT_CHAT_PER_MINUTE", "1")
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好"] * 3)

    for _ in range(5):
        assert public("POST", "/api/chat", code=None, json=chat_body()).status_code == 401

    assert public("POST", "/api/chat", json=chat_body()).status_code == 200


def test_limits_do_not_apply_outside_public_mode(store):
    app.dependency_overrides[get_chat_model] = lambda: ScriptedChatModel(["好"] * 30)
    client = TestClient(app)

    assert all(client.post("/api/chat", json=chat_body()).status_code == 200 for _ in range(15))


def test_the_window_forgets_old_hits():
    window = guard.SlidingWindow()

    assert window.allow("k", 2, 60, now=0) and window.allow("k", 2, 60, now=1)
    assert not window.allow("k", 2, 60, now=2)
    assert window.allow("k", 2, 60, now=61)  # 第一次已经出了窗口


# --- 跨域 -------------------------------------------------------------------------------


def test_extra_cors_origins_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://demo.example.com/, http://1.2.3.4 ,")

    assert _cors_origins() == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://demo.example.com",
        "http://1.2.3.4",
    ]


# --- 部署检查 ---------------------------------------------------------------------------


def test_deploy_check_is_skipped_for_local_development(monkeypatch):
    guard.check_deploy_config()  # 没设 REQUIRE_ACCESS_CODE:不管有没有口令都不拦

    monkeypatch.setenv("ACCESS_CODE", "x")
    guard.check_deploy_config()


def test_deploy_refuses_to_start_without_a_code_or_with_a_weak_one(monkeypatch):
    monkeypatch.setenv("REQUIRE_ACCESS_CODE", "1")

    with pytest.raises(RuntimeError, match="必须配置 ACCESS_CODE"):
        guard.check_deploy_config()
    monkeypatch.setenv("ACCESS_CODE", "   ")
    with pytest.raises(RuntimeError, match="必须配置 ACCESS_CODE"):
        guard.check_deploy_config()
    monkeypatch.setenv("ACCESS_CODE", "short")
    with pytest.raises(RuntimeError, match="太短"):
        guard.check_deploy_config()
    monkeypatch.setenv("ACCESS_CODE", "long-enough-code")
    guard.check_deploy_config()
