"""M3 仅用临时 SQLite 和离线 MySQL DDL，覆盖修订、历史来源和运行归属。"""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("sqlalchemy")

from fastapi.testclient import TestClient
from sqlalchemy import create_mock_engine, inspect, select, text, update
from sqlalchemy.exc import IntegrityError

from afsim_lg.db.engine import dispose_all, get_engine, init_schema, session_scope
from afsim_lg.db.models import Base, Document, DocumentRevision, Scenario
from afsim_lg.web.app import create_app


@pytest.fixture
def url(tmp_path, request):
    if getattr(request, "param", "file") == "memory":
        yield "sqlite:///:memory:"
    else:
        yield f"sqlite:///{(tmp_path / 'docs.db').as_posix()}"
    dispose_all()


@pytest.fixture
def client(url, tmp_path):
    with TestClient(create_app(db_url=url, runs_dir=tmp_path / "runs")) as api:
        assert not api.app.state.db_error
        yield api


def _request(title="初稿", base=None):
    body = {
        "operation_id": str(uuid4()),
        "fields": {
            "title": title,
            "description": "说明",
            "tags": ["测试", " 测试 "],
            "notes": "第一行\n第二行",
        },
    }
    if base:
        body["base_revision_id"] = base["revision_id"]
    return body


def _create(client, title="初稿"):
    response = client.post("/api/documents", json=_request(title))
    assert response.status_code == 201
    return response.json()


def test_revision_lifecycle_stale_writer_reapply_restore_and_late_retry(client):
    request = _request()
    first = client.post("/api/documents", json=request).json()
    path = "/api/documents/" + first["document_id"]
    assert first["snapshot"]["tags"] == ["测试"]
    assert first["snapshot"]["requirement_text"] is None
    assert first["revision_no"] == 1 and first["parent_revision_id"] is None
    assert first["schema_version"] == 1 and len(first["content_hash"]) == 64

    save = _request("甲", first)
    second = client.post(path + "/revisions", json=save).json()
    assert second["parent_revision_id"] == first["revision_id"]
    other = _request("乙", first)
    conflict = client.post(path + "/revisions", json=other)
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["current"] == second
    third = client.post(path + "/revisions", json=_request("乙", second)).json()
    restore = {
        "operation_id": str(uuid4()),
        "base_revision_id": third["revision_id"],
        "source_revision_id": first["revision_id"],
    }
    fourth = client.post(path + "/restore", json=restore).json()
    assert fourth["snapshot"] == first["snapshot"]
    assert fourth["content_hash"] == first["content_hash"] != second["content_hash"]
    assert fourth["restored_from_id"] == first["revision_id"]
    assert fourth["parent_revision_id"] == third["revision_id"]
    assert fourth["revision_id"] != first["revision_id"]
    assert client.post("/api/documents", json=request).json() == first
    assert client.post(path + "/revisions", json=save).json() == second
    assert client.post(path + "/restore", json=restore).json() == fourth
    assert client.get(path).json() == fourth
    assert client.get(path + "/revisions/" + first["revision_id"]).json() == first
    assert client.get("/api/documents").json() == [fourth]
    assert [x["revision_no"] for x in client.get(path + "/revisions").json()] == [4, 3, 2, 1]
    assert client.get(path + "/revisions?offset=1&limit=1").json() == [third]


def test_diff_is_directional_and_reports_restore_source_without_writing(client):
    first = _create(client)
    path = "/api/documents/" + first["document_id"]
    request = _request("第二版", first)
    request["fields"].update(tags=["A", "B"], notes="")
    second = client.post(path + "/revisions", json=request).json()
    restored = client.post(
        path + "/restore",
        json={
            "operation_id": str(uuid4()),
            "base_revision_id": second["revision_id"],
            "source_revision_id": first["revision_id"],
        },
    ).json()

    def compare(a, b):
        return client.get(path + "/diff", params={"from": a["revision_id"], "to": b["revision_id"]})

    diff = compare(second, restored).json()
    assert diff["from_revision"]["revision_no"] == 2
    assert diff["to_revision"]["restored_from_id"] == first["revision_id"]
    assert diff["changes"] == [
        {"field": "title", "before": "第二版", "after": "初稿"},
        {"field": "tags", "before": ["A", "B"], "after": ["测试"]},
        {"field": "notes", "before": "", "after": "第一行\n第二行"},
    ]
    assert compare(restored, second).json()["changes"][0]["before"] == "初稿"
    assert compare(first, restored).json()["changes"] == []
    assert compare(first, first).json()["changes"] == []
    assert compare(first, _create(client)).status_code == 404
    assert compare({"revision_id": str(uuid4())}, first).status_code == 404
    assert client.get(path + "/diff").status_code == 422
    assert client.get(path + "/revisions").json() == [restored, second, first]


def test_reusing_operation_for_different_content_is_conflict(client):
    body = _request()
    first = client.post("/api/documents", json=body).json()
    body["fields"]["notes"] = "不同内容"
    assert client.post("/api/documents", json=body).status_code == 409
    assert client.get("/api/documents").json() == [first]


@pytest.mark.parametrize(
    "invalid",
    [
        {"requirement_text": "原始输入不可编辑"},
        {"author": "other"},
        {"title": "   "},
        {"title": "x" * 201},
        {"tags": [" "]},
        {"notes": None},
    ],
)
def test_metadata_whitelist(client, invalid):
    req = _request()
    req["fields"].update(invalid)
    assert client.post("/api/documents", json=req).status_code == 422
    assert client.get("/api/documents").json() == []


def test_reject_cross_document_source_base_and_read(client, url):
    a, b = _create(client), _create(client)
    path = "/api/documents/" + a["document_id"]
    assert client.get(path + "/revisions/" + b["revision_id"]).status_code == 404
    assert client.post(path + "/revisions", json=_request("跨文档", b)).status_code == 404
    restore = dict(
        operation_id=str(uuid4()),
        base_revision_id=a["revision_id"],
        source_revision_id=b["revision_id"],
    )
    assert client.post(path + "/restore", json=restore).status_code == 404
    with pytest.raises(IntegrityError), session_scope(url) as session:
        session.execute(
            update(Document)
            .where(Document.id == UUID(a["document_id"]))
            .values(head_revision_id=UUID(b["revision_id"]))
        )
    assert client.get(path).json() == a


@pytest.mark.parametrize("url", ["file", "memory"], indirect=True)
@pytest.mark.parametrize("same_request", [True, False])
def test_two_parallel_clients(client, same_request):
    first = _create(client)
    path = "/api/documents/" + first["document_id"] + "/revisions"
    a = _request("甲", first)
    b = a if same_request else _request("乙", first)
    barrier = Barrier(2)

    def submit(body):
        barrier.wait(timeout=10)
        return client.post(path, json=body)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, (a, b)))
    assert sorted(r.status_code for r in results) == ([201, 201] if same_request else [201, 409])
    versions = client.get(path).json()
    assert len(versions) == 2
    for result in results:
        value = result.json()
        assert (value if result.status_code == 201 else value["detail"]["current"]) == versions[0]


def test_concurrent_creation_replays_one_operation(client):
    body = _request()
    gate = Barrier(2)

    def create(_):
        gate.wait(timeout=10)
        return client.post("/api/documents", json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(create, range(2))
    assert a.status_code == b.status_code == 201
    assert a.json() == b.json()
    assert client.get("/api/documents").json() == [a.json()]


def test_revision_immutable_and_failed_head_update_rolls_back(client, url):
    first = _create(client)
    path = "/api/documents/" + first["document_id"]
    with pytest.raises(ValueError, match="不可"), session_scope(url) as session:
        session.scalar(select(DocumentRevision)).snapshot = {}
    with pytest.raises(ValueError, match="不可"), session_scope(url) as session:
        session.delete(session.scalar(select(DocumentRevision)))
    with session_scope(url) as session:
        session.execute(
            text(
                """
            CREATE TRIGGER fail_head BEFORE UPDATE ON documents
            BEGIN SELECT RAISE(ABORT, 'test failure'); END
        """
            )
        )
    req = _request("重试", first)
    response = client.post(path + "/revisions", json=req)
    assert response.status_code == 503 and "test failure" not in response.text
    assert client.get(path + "/revisions").json() == [first]
    with session_scope(url) as session:
        session.execute(text("DROP TRIGGER fail_head"))
    assert client.post(path + "/revisions", json=req).json()["revision_no"] == 2


def test_schema_upgrade_is_additive_and_editing_preserves_legacy_data(url, tmp_path):
    engine = get_engine(url)
    legacy = [table for table in Base.metadata.tables.values() if table.name.startswith("scenario")]
    Base.metadata.create_all(engine, tables=legacy)
    with session_scope(url) as session:
        session.add(Scenario(run_id="old", title="旧标题", tags="旧标签", is_favorite=True))
    assert init_schema(url) and init_schema(url)
    assert {"projects", "documents", "document_revisions", "revision_runs"} <= set(
        inspect(engine).get_table_names()
    )
    runs = tmp_path / "runs"
    with TestClient(create_app(db_url=url, runs_dir=runs)) as api:
        assert api.get("/api/documents").json() == []
        first = _create(api)
        assert api.patch("/api/scenarios/1", json={"title": "新显示名"}).status_code == 200
        assert api.get("/api/documents/" + first["document_id"]).json() == first
    with session_scope(url) as session:
        old = session.scalar(select(Scenario))
        assert (old.title, old.tags, old.is_favorite) == ("新显示名", "旧标签", True)
    assert not list(runs.rglob("*"))


def test_database_disabled_rejects_writes_and_keeps_metadata(tmp_path):
    with TestClient(create_app(db_url="", runs_dir=tmp_path)) as api:
        assert api.post("/api/documents", json=_request()).status_code == 503
        assert api.get("/api/documents").status_code == 503
        assert api.get("/api/catalog/meta").status_code == 200


def test_restart_retains_head_and_replay_after_startup_recovery(url, tmp_path, monkeypatch):
    import afsim_lg.web.app as app_module

    create = _request()
    with TestClient(create_app(db_url=url, runs_dir=tmp_path)) as api:
        first = api.post("/api/documents", json=create).json()
        path = "/api/documents/" + first["document_id"]
        save = _request("新版", first)
        second = api.post(path + "/revisions", json=save).json()
    dispose_all()

    def fail_startup(_url):
        raise RuntimeError("模拟服务启动时数据库离线")

    monkeypatch.setattr(app_module, "init_schema", fail_startup)
    app = create_app(db_url=url, runs_dir=tmp_path)
    assert app.state.db_error
    with TestClient(app) as api:
        assert api.get(path).json() == second
        assert not app.state.db_error
        assert api.post("/api/documents", json=create).json() == first
        assert api.post(path + "/revisions", json=save).json() == second
        assert api.get(path + "/revisions").json() == [second, first]


def test_mysql_schema_compiles_without_connecting():
    statements = []
    engine = create_mock_engine(
        "mysql+pymysql://",
        lambda sql, *_args, **_kw: statements.append(str(sql.compile(dialect=engine.dialect))),
    )
    Base.metadata.create_all(engine)
    ddl = "\n".join(statements)
    assert "CREATE TABLE document_revisions" in ddl
    assert "CREATE TABLE revision_runs" in ddl
    assert "REFERENCES scenarios (id) ON DELETE SET NULL" in ddl
    assert "ALTER TABLE documents ADD CONSTRAINT fk_documents_head" in ddl
    assert "fk_revisions_parent" in ddl and "fk_revisions_restore" in ddl


def _indexed(url, run_id="record-a", requirement=" 资料 A\n", **changes):
    report = {
        "schema_version": 2,
        "run_id": run_id,
        "requirement": requirement,
        "deliverable": True,
    }
    report.update(changes)
    with session_scope(url) as session:
        row = Scenario(
            run_id=run_id,
            title="原件",
            tags="资料, 复核 ,资料",
            requirement_text=requirement,
            manifest_json=report,
            status="passed",
        )
        session.add(row)
        session.flush()
        return {"scenario_id": row.id, "run_id": run_id}


def _preview(client, ref):
    return client.get(f"/api/documents/sources/{ref['scenario_id']}").json()


def _copy(client, source):
    return client.post("/api/documents", json={**_request(), "source": source})


def _link(client, row, ref):
    return client.post(
        f"/api/documents/{row['document_id']}/revisions/{row['revision_id']}/runs", json=ref
    )


def test_copy_snapshot_retry_and_restore_even_after_deletion(client, url):
    ref = _indexed(url)
    preview = _preview(client, ref)
    origin = {**ref, "input_hash": hashlib.sha256(" 资料 A\n".encode()).hexdigest()}
    assert preview["origin"] == origin and preview["tags"] == ["资料", "复核"]
    assert client.get("/api/documents").json() == []
    request = {**_request(), "source": origin}
    first = client.post("/api/documents", json=request).json()
    path = "/api/documents/" + first["document_id"]
    assert first["snapshot"]["requirement_text"] == " 资料 A\n"
    assert first["snapshot"]["origin"] == origin
    assert client.get(path + "/runs").json() == []
    assert _copy(client, origin).json()["document_id"] != first["document_id"]
    with session_scope(url) as session:
        old = session.get(Scenario, ref["scenario_id"])
        assert old.title == "原件" and old.tags == "资料, 复核 ,资料"
        assert old.manifest_json["requirement"] == old.requirement_text == " 资料 A\n"
        session.delete(old)
    assert client.post("/api/documents", json=request).json() == first
    assert (
        client.post(
            "/api/documents", json={**request, "fields": _request("其他")["fields"]}
        ).status_code
        == 409
    )
    assert _copy(client, origin).status_code == 404
    duplicate = _copy(client, {k: first[k] for k in ("document_id", "revision_id")}).json()
    assert duplicate["snapshot"] == first["snapshot"]
    assert duplicate["document_id"] != first["document_id"]
    edit = _request("修改", first)
    assert client.post(path + "/revisions", json={**edit, "source": origin}).status_code == 422
    second = client.post(path + "/revisions", json=edit).json()
    assert second["snapshot"] == {**first["snapshot"], "title": "修改"}
    restored = client.post(
        path + "/restore",
        json={
            "operation_id": str(uuid4()),
            "base_revision_id": second["revision_id"],
            "source_revision_id": first["revision_id"],
        },
    ).json()
    assert (
        restored["snapshot"] == first["snapshot"]
        and restored["content_hash"] == first["content_hash"]
    )


@pytest.mark.parametrize(
    "report",
    [
        None,
        {},
        {"requirement": " "},
        {"requirement": 17},
        {"requirement": "不一致"},
        {"requirement": " 资料 A\n", "run_id": "other"},
        {"requirement": " 资料 A\n", "schema_version": 99},
    ],
)
def test_invalid_history_is_read_only(client, url, report):
    ref = _indexed(url)
    origin = _preview(client, ref)["origin"]
    with session_scope(url) as session:
        session.get(Scenario, ref["scenario_id"]).manifest_json = report
    blocked = _preview(client, ref)
    assert blocked["blocked_reason"] and blocked["origin"] is blocked["requirement_text"] is None
    assert _copy(client, origin).status_code == 409
    assert client.get("/api/documents").json() == []


def test_old_report_and_changed_source(client, url):
    ref = _indexed(url)
    assert _preview(client, _indexed(url, ""))["blocked_reason"]
    original = _preview(client, ref)["origin"]
    with session_scope(url) as session:
        row = session.get(Scenario, ref["scenario_id"])
        row.requirement_text = "新资料"
        row.manifest_json = {"requirement": "新资料"}
    assert _copy(client, original).status_code == 409
    updated = _preview(client, ref)["origin"]
    assert _copy(client, {**updated, "requirement_text": "伪造"}).status_code == 422
    assert _copy(client, updated).json()["snapshot"]["requirement_text"] == "新资料"


def test_run_links_are_unique_scoped_and_keep_original_revision(client, url):
    ref = _indexed(url)
    other = _indexed(url, "record-b", deliverable=False)
    first = _copy(client, _preview(client, ref)["origin"]).json()
    path = "/api/documents/" + first["document_id"]
    blank = _create(client)
    assert _link(client, blank, ref).status_code == 409
    assert _link(client, {**first, "document_id": blank["document_id"]}, ref).status_code == 404
    assert _link(client, first, {**ref, "run_id": "wrong"}).status_code == 404
    assert _link(client, first, _indexed(url, "record-c", "不同")).status_code == 409
    assert _link(client, first, _indexed(url, "record-d", deliverable="false")).status_code == 409
    a = _link(client, first, ref).json()
    assert a["revision_no"] == 1 and a["deliverable"] is True
    assert _link(client, first, ref).json() == a
    b = _link(client, first, other).json()
    assert b["deliverable"] is False
    second = client.post(path + "/revisions", json=_request("更新", first)).json()
    assert _link(client, second, ref).status_code == 409
    assert (
        client.post(
            path + "/restore",
            json={
                "operation_id": str(uuid4()),
                "base_revision_id": second["revision_id"],
                "source_revision_id": first["revision_id"],
            },
        ).status_code
        == 201
    )
    assert _link(client, client.get(path).json(), ref).status_code == 409
    links = client.get(path + "/runs").json()
    assert len(links) == 2 and a in links and b in links
    assert client.get(path + "/runs?limit=1&offset=1").json() == links[1:]
    assert client.get(f"/api/documents/{uuid4()}/runs").status_code == 404
    with session_scope(url) as session:
        session.delete(session.get(Scenario, ref["scenario_id"]))
    assert {**a, "scenario_id": None} in client.get(path + "/runs").json()
    assert _link(client, first, _indexed(url)).status_code == 409


def test_concurrent_run_ownership(client, url):
    ref = _indexed(url)
    origin = _preview(client, ref)["origin"]
    documents = [_copy(client, origin).json() for _ in range(2)]
    barrier = Barrier(2)

    def attempt(row):
        barrier.wait(timeout=5)
        return _link(client, row, ref).status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(attempt, documents)) == [200, 409]
