import os
import sys
from pathlib import Path

# Ensure project root is in sys.path and isolate tests onto a dedicated test database
project_root = str(Path(__file__).resolve().parent.parent)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

TEST_DB_NAME = "cloud_data_guard_test"
os.environ["DATABASE_NAME"] = TEST_DB_NAME

import pytest
from fastapi.testclient import TestClient
from pymongo.errors import WriteError
from backend.app.main import app
from backend.app.database import (
    client as mongo_client,
    db,
    records_collection,
    duplicate_logs_collection,
    compute_content_hash,
    compute_bytes_hash,
    compute_size_bytes,
)


@pytest.fixture(scope="session")
def client():
    """Starts FastAPI lifespan (init_database) and tears down the test DB afterward."""
    assert db.name == TEST_DB_NAME, f"Refusing to run tests against non-test DB: {db.name}"
    with TestClient(app) as tc:
        yield tc
    mongo_client.drop_database(TEST_DB_NAME)


@pytest.fixture(autouse=True)
def clean_collections(client):
    """Reset collections before each test so every test is isolated and order-independent."""
    assert db.name == TEST_DB_NAME
    records_collection.delete_many({})
    duplicate_logs_collection.delete_many({})


def _sample_record(**overrides) -> dict:
    payload = {
        "name": "Prof. Alan Turing",
        "email": "alan.turing@enigma-lab.edu",
        "phone": "+441234567890",
        "category": "Computer Science",
        "data": "A machine can be said to think if it can fool a human into thinking so.",
    }
    payload.update(overrides)
    return payload


def _create_record(client: TestClient, **overrides) -> dict:
    resp = client.post("/records", json=_sample_record(**overrides))
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "success"
    return body


def test_1_database_connection_and_root_routes(client: TestClient):
    """Verify MongoDB connectivity, root redirect to frontend, and favicon route."""
    response = client.get("/database-status")
    assert response.status_code == 200
    data = response.json()
    assert data["database"] == "MongoDB"
    assert data["status"] == "connected"

    root_resp = client.get("/", follow_redirects=False)
    assert root_resp.status_code == 307
    assert root_resp.headers["location"] == "/frontend/index.html"

    fav_resp = client.get("/favicon.ico")
    assert fav_resp.status_code == 200
    assert "svg" in fav_resp.headers["content-type"]


def test_2_create_record_with_sha256_hash(client: TestClient):
    """Verify CREATE operation returns 201 Created with SHA-256 hash and byte size."""
    payload = _sample_record()
    response = client.post("/records", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "success"
    assert "record_id" in data
    assert len(data["content_hash"]) == 64
    assert data["size_bytes"] == len(payload["data"].encode("utf-8"))


def test_3_read_all_records_and_search_filters(client: TestClient):
    """Verify READ ALL pagination, search, category filter, and regex-safe querying."""
    _create_record(client)
    _create_record(
        client,
        name="Ada Lovelace",
        email="ada.lovelace@analytical.edu",
        phone="+441111111111",
        category="Mathematics",
        data="The Analytical Engine weaves algebraic patterns.",
    )

    response = client.get("/records?page=1&limit=20")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert len(data["records"]) == 2

    cat_resp = client.get("/records", params={"category": "computer science"})
    assert cat_resp.status_code == 200
    assert cat_resp.json()["total"] == 1
    assert cat_resp.json()["records"][0]["email"] == "alan.turing@enigma-lab.edu"

    regex_resp = client.get("/records", params={"search": "(test)[*+?\\", "category": "Stu[dent)"})
    assert regex_resp.status_code == 200
    assert regex_resp.json()["total"] == 0


def test_4_read_single_record(client: TestClient):
    """Verify READ ONE operation using BSON ObjectId."""
    created = _create_record(client)
    record_id = created["record_id"]

    response = client.get(f"/records/{record_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == record_id
    assert data["email"] == "alan.turing@enigma-lab.edu"
    assert data["category"] == "Computer Science"


def test_5_update_record(client: TestClient):
    """Verify UPDATE operation, recalculating hash and setting updated_at."""
    created = _create_record(client)
    record_id = created["record_id"]

    update_payload = {
        "name": "Sir Alan Turing, OBE",
        "data": "Machines take me by surprise with great frequency.",
    }
    response = client.put(f"/records/{record_id}", json=update_payload)
    assert response.status_code == 200
    assert response.json()["status"] == "success"

    fetched = client.get(f"/records/{record_id}").json()
    assert fetched["name"] == "Sir Alan Turing, OBE"
    assert fetched["content_hash"] == compute_content_hash(update_payload["data"])
    assert fetched["updated_at"] is not None


def test_6_duplicate_detection_by_email(client: TestClient):
    """Verify 409 Conflict rejection on email and audit logging."""
    _create_record(client)
    duplicate_payload = _sample_record(
        name="Imposter Turing",
        phone="+449999999999",
        category="Security",
        data="Different text payload.",
    )
    response = client.post("/records", json=duplicate_payload)
    assert response.status_code == 409
    data = response.json()
    assert data["status"] == "rejected"
    assert "email" in data["duplicate_fields"]

    log_doc = duplicate_logs_collection.find_one({"email": "alan.turing@enigma-lab.edu"})
    assert log_doc is not None
    assert log_doc["bytes_saved"] == len(duplicate_payload["data"].encode("utf-8"))


def test_7_duplicate_detection_by_phone(client: TestClient):
    """Verify 409 Conflict rejection on phone number."""
    _create_record(client)
    duplicate_payload = _sample_record(
        name="Different Person",
        email="other@enigma-lab.edu",
        data="Unique payload text for phone test.",
    )
    response = client.post("/records", json=duplicate_payload)
    assert response.status_code == 409
    data = response.json()
    assert data["status"] == "rejected"
    assert "phone" in data["duplicate_fields"]


def test_8_duplicate_detection_by_content_hash(client: TestClient):
    """Verify 409 Conflict rejection when identical content hash is detected."""
    existing_text = "Machines take me by surprise with great frequency."
    _create_record(client, data=existing_text)

    redundant_payload = _sample_record(
        name="Different Student",
        email="student.diff@university.edu",
        phone="+19876543210",
        category="Artificial Intelligence",
        data=existing_text,
    )
    response = client.post("/records", json=redundant_payload)
    assert response.status_code == 409
    data = response.json()
    assert data["status"] == "rejected"
    assert any("content_hash" in field for field in data["duplicate_fields"])
    assert data["bytes_saved"] == len(existing_text.encode("utf-8"))


def test_9_update_duplicate_rejection_and_empty_update(client: TestClient):
    """Verify PUT 409 Conflict logs to duplicate_logs and empty PUT returns 400."""
    first = _create_record(client)
    second = _create_record(
        client,
        name="Grace Hopper",
        email="grace.hopper@navy.mil",
        phone="+12025550199",
        category="Compilers",
        data="A ship in port is safe, but that is not what ships are built for.",
    )

    empty_resp = client.put(f"/records/{second['record_id']}", json={})
    assert empty_resp.status_code == 400

    conflict_resp = client.put(
        f"/records/{second['record_id']}",
        json={"email": "alan.turing@enigma-lab.edu"},
    )
    assert conflict_resp.status_code == 409
    conflict_data = conflict_resp.json()
    assert conflict_data["status"] == "rejected"
    assert "email" in conflict_data["duplicate_fields"]
    assert conflict_data["bytes_saved"] > 0

    log_doc = duplicate_logs_collection.find_one({"email": "alan.turing@enigma-lab.edu"})
    assert log_doc is not None
    assert first["record_id"] != second["record_id"]


def test_10_validation_errors_and_strict_json_schema(client: TestClient):
    """Verify Pydantic validation, whitespace normalization, and strict MongoDB $jsonSchema."""
    bad_payload = {
        "name": "A",
        "email": "not-a-valid-email",
        "phone": "123",
        "category": "",
        "data": "",
    }
    assert client.post("/records", json=bad_payload).status_code == 422

    ws_payload = {
        "name": "   ",
        "email": "valid@example.com",
        "phone": "abcdefghij",
        "category": "   ",
        "data": "   ",
    }
    ws_resp = client.post("/records", json=ws_payload)
    assert ws_resp.status_code == 422
    locs = {err["loc"][-1] for err in ws_resp.json()["detail"]}
    assert {"name", "phone", "category", "data"}.issubset(locs)

    assert compute_size_bytes("  hello  ") == 5
    assert compute_content_hash("  hello  ") == compute_content_hash("hello")

    # Engine-level strict $jsonSchema rejects malformed direct writes
    with pytest.raises(WriteError):
        records_collection.insert_one({"name": "Broken Doc"})
    with pytest.raises(WriteError):
        duplicate_logs_collection.insert_one({"email": "incomplete@example.com"})


def test_11_invalid_and_nonexistent_ids(client: TestClient):
    """Verify BSON ObjectId validation (400) and missing record handling (404) across GET/PUT/DELETE."""
    bad_id = "invalid-id-xyz"
    missing_id = "0123456789abcdef01234567"

    assert client.get(f"/records/{bad_id}").status_code == 400
    assert client.put(f"/records/{bad_id}", json={"name": "Valid Name"}).status_code == 400
    assert client.delete(f"/records/{bad_id}").status_code == 400

    assert client.get(f"/records/{missing_id}").status_code == 404
    assert client.put(f"/records/{missing_id}", json={"name": "Valid Name"}).status_code == 404
    assert client.delete(f"/records/{missing_id}").status_code == 404


def test_12_aggregation_framework(client: TestClient):
    """Verify $facet aggregation pipeline for empty and populated database states."""
    empty_stats = client.get("/records/stats").json()
    assert empty_stats["total_records"] == 0
    assert empty_stats["storage_metrics"]["total_stored_bytes"] == 0
    assert empty_stats["categories"] == []

    _create_record(client)
    client.post("/records", json=_sample_record(email="dup@enigma-lab.edu", phone="+440000000000"))

    response = client.get("/records/stats")
    assert response.status_code == 200
    data = response.json()
    metrics = data["storage_metrics"]
    assert data["total_records"] == 1
    assert data["verified_records"] == 1
    assert data["duplicates_detected"] == 1
    assert metrics["total_stored_bytes"] > 0
    assert metrics["total_redundant_bytes_saved"] > 0
    assert metrics["deduplication_ratio_percent"] == 50.0
    assert len(data["categories"]) == 1


def test_13_indexes_inspection(client: TestClient):
    """Verify NoSQL Indexing demonstration endpoint."""
    response = client.get("/records/indexes")
    assert response.status_code == 200
    data = response.json()
    index_names = [idx["name"] for idx in data["records_collection_indexes"]]
    assert "email_1" in index_names
    assert "phone_1" in index_names
    assert "content_hash_1" in index_names
    assert "category_1" in index_names


def test_14_query_explain_plan_and_field_allowlist(client: TestClient):
    """Verify explain() IXSCAN vs COLLSCAN and field allowlist validation."""
    _create_record(client)

    resp_indexed = client.get("/records/explain?field=email&value=alan.turing@enigma-lab.edu")
    assert resp_indexed.status_code == 200
    indexed_data = resp_indexed.json()
    assert indexed_data["is_index_used"] is True
    assert "IXSCAN" in indexed_data["execution_stage"]

    resp_unindexed = client.get("/records/explain?field=name&value=Prof. Alan Turing")
    assert resp_unindexed.status_code == 200
    unindexed_data = resp_unindexed.json()
    assert unindexed_data["is_index_used"] is False
    assert unindexed_data["execution_stage"] == "COLLSCAN"

    disallowed = client.get("/records/explain", params={"field": "$where", "value": "1==1"})
    assert disallowed.status_code == 422


def test_15_duplicate_logs_pagination(client: TestClient):
    """Verify duplicate audit logs endpoint returns paginated results."""
    _create_record(client)
    for i in range(3):
        resp = client.post("/records", json=_sample_record(
            email=f"dup{i}@enigma-lab.edu",
            phone=f"+44000000000{i}",
        ))
        assert resp.status_code == 409

    page1 = client.get("/records/logs/duplicates?page=1&limit=2")
    assert page1.status_code == 200
    p1 = page1.json()
    assert p1["total"] == 3
    assert p1["pages"] == 2
    assert len(p1["logs"]) == 2

    page2 = client.get("/records/logs/duplicates?page=2&limit=2")
    assert page2.status_code == 200
    p2 = page2.json()
    assert len(p2["logs"]) == 1


def test_16_file_upload_deduplication(client: TestClient):
    """Verify SHA-256 deduplication for uploaded text and binary files."""
    # 1. Upload UTF-8 text file -> 201 Created
    text_bytes = b"CloudDataGuard text file payload for deduplication."
    resp1 = client.post(
        "/records/upload",
        data={
            "name": "Tim Berners-Lee",
            "email": "tim.bl@w3.org",
            "phone": "+41227676111",
            "category": "Web Standards",
        },
        files={"file": ("notes.txt", text_bytes, "text/plain")},
    )
    assert resp1.status_code == 201
    created = resp1.json()
    assert created["content_hash"] == compute_content_hash(text_bytes.decode("utf-8"))

    # Inspect stored metadata
    rec = client.get(f"/records/{created['record_id']}").json()
    assert rec["metadata"]["filename"] == "notes.txt"
    assert rec["metadata"]["source"] == "file_upload"

    # 2. Submitting the same text via JSON endpoint is blocked as content_hash duplicate (409)
    dup_text = client.post(
        "/records",
        json=_sample_record(
            name="Other User",
            email="other@w3.org",
            phone="+41227676999",
            data=text_bytes.decode("utf-8"),
        ),
    )
    assert dup_text.status_code == 409
    assert any("content_hash" in f for f in dup_text.json()["duplicate_fields"])

    # 3. Upload binary file -> 201 Created, then re-uploading identical binary bytes -> 409 Conflict
    bin_bytes = b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03binary-payload"
    bin_resp1 = client.post(
        "/records/upload",
        data={
            "name": "Margaret Hamilton",
            "email": "margaret@nasa.gov",
            "phone": "+16175550101",
            "category": "Aerospace",
        },
        files={"file": ("diagram.png", bin_bytes, "image/png")},
    )
    assert bin_resp1.status_code == 201
    assert bin_resp1.json()["content_hash"] == compute_bytes_hash(bin_bytes)
    assert bin_resp1.json()["size_bytes"] == len(bin_bytes)

    bin_resp2 = client.post(
        "/records/upload",
        data={
            "name": "Duplicate Uploader",
            "email": "uploader2@nasa.gov",
            "phone": "+16175550202",
            "category": "Aerospace",
        },
        files={"file": ("copy.png", bin_bytes, "image/png")},
    )
    assert bin_resp2.status_code == 409
    assert bin_resp2.json()["bytes_saved"] == len(bin_bytes)

    # 4. Empty file -> 422
    empty_file = client.post(
        "/records/upload",
        data={
            "name": "Empty File User",
            "email": "empty@example.com",
            "phone": "+16175550303",
            "category": "Test",
        },
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert empty_file.status_code == 422


def test_17_delete_record(client: TestClient):
    """Verify DELETE operation removing document from MongoDB."""
    created = _create_record(client)
    record_id = created["record_id"]

    response = client.delete(f"/records/{record_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "success"

    check_deleted = client.get(f"/records/{record_id}")
    assert check_deleted.status_code == 404
