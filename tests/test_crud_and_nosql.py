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
from backend.app.main import app
from backend.app.database import (
    client as mongo_client,
    db,
    records_collection,
    duplicate_logs_collection,
    compute_content_hash,
    compute_size_bytes,
)

client = TestClient(app)


@pytest.fixture(scope="session", autouse=True)
def teardown_test_database():
    """Drop the dedicated test database once the test session completes."""
    assert db.name == TEST_DB_NAME, f"Refusing to run tests against non-test DB: {db.name}"
    yield
    mongo_client.drop_database(TEST_DB_NAME)


@pytest.fixture(autouse=True)
def clean_collections():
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


def _create_record(**overrides) -> dict:
    resp = client.post("/records", json=_sample_record(**overrides))
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    return body


def test_1_database_connection():
    """Verify MongoDB connectivity and database ping."""
    response = client.get("/database-status")
    assert response.status_code == 200
    data = response.json()
    assert data["database"] == "MongoDB"
    assert data["status"] == "connected"


def test_2_create_record_with_sha256_hash():
    """Verify CREATE operation, SHA-256 content hashing, and size calculation."""
    payload = _sample_record()
    response = client.post("/records", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert "record_id" in data
    assert len(data["content_hash"]) == 64
    assert data["size_bytes"] == len(payload["data"].encode("utf-8"))


def test_3_read_all_records_and_search_filters():
    """Verify READ ALL pagination, search, category filter, and regex-safe querying."""
    _create_record()
    _create_record(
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

    # Category filter (case-insensitive exact match)
    cat_resp = client.get("/records", params={"category": "computer science"})
    assert cat_resp.status_code == 200
    assert cat_resp.json()["total"] == 1
    assert cat_resp.json()["records"][0]["email"] == "alan.turing@enigma-lab.edu"

    # Special regex characters must be escaped safely (not cause HTTP 500)
    regex_resp = client.get("/records", params={"search": "(test)[*+?\\", "category": "Stu[dent)"})
    assert regex_resp.status_code == 200
    assert regex_resp.json()["total"] == 0


def test_4_read_single_record():
    """Verify READ ONE operation using BSON ObjectId."""
    created = _create_record()
    record_id = created["record_id"]

    response = client.get(f"/records/{record_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == record_id
    assert data["email"] == "alan.turing@enigma-lab.edu"
    assert data["category"] == "Computer Science"


def test_5_update_record():
    """Verify UPDATE operation, recalculating hash and setting updated_at."""
    created = _create_record()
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


def test_6_duplicate_detection_by_email():
    """Verify duplicate rejection on email and audit logging."""
    _create_record()
    duplicate_payload = _sample_record(
        name="Imposter Turing",
        phone="+449999999999",
        category="Security",
        data="Different text payload.",
    )
    response = client.post("/records", json=duplicate_payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "rejected"
    assert "email" in data["duplicate_fields"]

    log_doc = duplicate_logs_collection.find_one({"email": "alan.turing@enigma-lab.edu"})
    assert log_doc is not None
    assert log_doc["bytes_saved"] == len(duplicate_payload["data"].encode("utf-8"))


def test_7_duplicate_detection_by_phone():
    """Verify duplicate rejection on phone number."""
    _create_record()
    duplicate_payload = _sample_record(
        name="Different Person",
        email="other@enigma-lab.edu",
        data="Unique payload text for phone test.",
    )
    response = client.post("/records", json=duplicate_payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "rejected"
    assert "phone" in data["duplicate_fields"]


def test_8_duplicate_detection_by_content_hash():
    """Verify duplicate rejection when identical content hash is detected."""
    existing_text = "Machines take me by surprise with great frequency."
    _create_record(data=existing_text)

    redundant_payload = _sample_record(
        name="Different Student",
        email="student.diff@university.edu",
        phone="+19876543210",
        category="Artificial Intelligence",
        data=existing_text,
    )
    response = client.post("/records", json=redundant_payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "rejected"
    assert any("content_hash" in field for field in data["duplicate_fields"])
    assert data["bytes_saved"] == len(existing_text.encode("utf-8"))


def test_9_update_duplicate_rejection_and_empty_update():
    """Verify PUT duplicate rejection logs to duplicate_logs and empty PUT returns 400."""
    first = _create_record()
    second = _create_record(
        name="Grace Hopper",
        email="grace.hopper@navy.mil",
        phone="+12025550199",
        category="Compilers",
        data="A ship in port is safe, but that is not what ships are built for.",
    )

    # Empty update payload -> 400
    empty_resp = client.put(f"/records/{second['record_id']}", json={})
    assert empty_resp.status_code == 400

    # Conflicting email & content_hash -> rejected + logged
    conflict_resp = client.put(
        f"/records/{second['record_id']}",
        json={"email": "alan.turing@enigma-lab.edu"},
    )
    assert conflict_resp.status_code == 200
    conflict_data = conflict_resp.json()
    assert conflict_data["status"] == "rejected"
    assert "email" in conflict_data["duplicate_fields"]
    assert conflict_data["bytes_saved"] > 0

    log_doc = duplicate_logs_collection.find_one({"email": "alan.turing@enigma-lab.edu"})
    assert log_doc is not None
    assert first["record_id"] != second["record_id"]


def test_10_validation_errors_and_whitespace_normalization():
    """Verify Pydantic validation and consistent whitespace normalization."""
    bad_payload = {
        "name": "A",
        "email": "not-a-valid-email",
        "phone": "123",
        "category": "",
        "data": "",
    }
    response = client.post("/records", json=bad_payload)
    assert response.status_code == 422

    # Whitespace-only strings and non-numeric phones must also fail validation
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

    # Byte size matches stripped stored content
    assert compute_size_bytes("  hello  ") == 5
    assert compute_content_hash("  hello  ") == compute_content_hash("hello")


def test_11_invalid_and_nonexistent_ids():
    """Verify BSON ObjectId validation (400) and missing record handling (404) across GET/PUT/DELETE."""
    bad_id = "invalid-id-xyz"
    missing_id = "0123456789abcdef01234567"

    assert client.get(f"/records/{bad_id}").status_code == 400
    assert client.put(f"/records/{bad_id}", json={"name": "Valid Name"}).status_code == 400
    assert client.delete(f"/records/{bad_id}").status_code == 400

    assert client.get(f"/records/{missing_id}").status_code == 404
    assert client.put(f"/records/{missing_id}", json={"name": "Valid Name"}).status_code == 404
    assert client.delete(f"/records/{missing_id}").status_code == 404


def test_12_aggregation_framework():
    """Verify $facet aggregation pipeline for empty and populated database states."""
    empty_stats = client.get("/records/stats").json()
    assert empty_stats["total_records"] == 0
    assert empty_stats["storage_metrics"]["total_stored_bytes"] == 0
    assert empty_stats["categories"] == []

    _create_record()
    # Trigger one duplicate rejection for savings metrics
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


def test_13_indexes_inspection():
    """Verify NoSQL Indexing demonstration endpoint."""
    response = client.get("/records/indexes")
    assert response.status_code == 200
    data = response.json()
    index_names = [idx["name"] for idx in data["records_collection_indexes"]]
    assert "email_1" in index_names
    assert "phone_1" in index_names
    assert "content_hash_1" in index_names
    assert "category_1" in index_names


def test_14_query_explain_plan_and_field_allowlist():
    """Verify explain() IXSCAN vs COLLSCAN and field allowlist validation."""
    _create_record()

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


def test_15_duplicate_logs_pagination():
    """Verify duplicate audit logs endpoint returns paginated results."""
    _create_record()
    for i in range(3):
        client.post("/records", json=_sample_record(
            email=f"dup{i}@enigma-lab.edu",
            phone=f"+44000000000{i}",
        ))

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


def test_16_delete_record():
    """Verify DELETE operation removing document from MongoDB."""
    created = _create_record()
    record_id = created["record_id"]

    response = client.delete(f"/records/{record_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "success"

    check_deleted = client.get(f"/records/{record_id}")
    assert check_deleted.status_code == 404
