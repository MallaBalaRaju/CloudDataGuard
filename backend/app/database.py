import os
import logging
import hashlib
from datetime import datetime, timezone
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()

logger = logging.getLogger(__name__)

MONGODB_URI = os.getenv("MONGODB_URI", "mongodb://127.0.0.1:27017")
DATABASE_NAME = os.getenv("DATABASE_NAME", "cloud_data_guard")
ALLOW_LOCAL_FALLBACK = os.getenv("ALLOW_LOCAL_FALLBACK", "false").lower() == "true"

if not MONGODB_URI:
    raise RuntimeError("MONGODB_URI is not configured in .env")


def _create_mongo_client() -> MongoClient:
    """Builds the MongoClient and only falls back to localhost when explicitly opted in."""
    primary = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=3000)
    if ALLOW_LOCAL_FALLBACK:
        try:
            primary.admin.command("ping")
        except Exception as exc:
            logger.warning(
                "Primary MONGODB_URI connection failed (%s). Falling back to localhost (ALLOW_LOCAL_FALLBACK=true).",
                exc,
            )
            return MongoClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=3000)
    return primary


client = _create_mongo_client()
db = client[DATABASE_NAME]

# Main collection for verified unique records
records_collection = db["records"]

# Collection for logging detected duplicate attempts
duplicate_logs_collection = db["duplicate_logs"]


def compute_content_hash(text: str) -> str:
    """
    Computes SHA-256 cryptographic checksum of normalized text content
    for data redundancy identification.
    """
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def compute_bytes_hash(raw_bytes: bytes) -> str:
    """Computes SHA-256 cryptographic checksum of raw binary bytes."""
    return hashlib.sha256(raw_bytes).hexdigest()


def compute_size_bytes(text: str) -> int:
    """Calculates normalized data size in UTF-8 bytes."""
    return len(text.strip().encode("utf-8"))


def setup_indexes():
    """
    Creates necessary MongoDB indexes for query performance and data integrity:
    1. Unique index on 'email' (prevents duplicate identity)
    2. Unique index on 'phone' (prevents duplicate phone contact)
    3. Unique index on 'content_hash' (prevents duplicate payload/file redundancy)
    4. Index on 'category' (accelerates category filtering and aggregation)
    5. Index on 'created_at' (accelerates reverse-chronological retrieval)
    """
    try:
        records_collection.create_index("email", unique=True)
        records_collection.create_index("phone", unique=True)
        records_collection.create_index("content_hash", unique=True)
        records_collection.create_index("category")
        records_collection.create_index("created_at")

        duplicate_logs_collection.create_index("detected_at")
        duplicate_logs_collection.create_index("content_hash")
    except Exception as e:
        logger.warning("Index creation notice: %s", e)


def _apply_collection_schema(collection_name: str, schema: dict) -> None:
    """Ensures a collection exists and applies strict MongoDB $jsonSchema validation."""
    try:
        if collection_name not in db.list_collection_names():
            db.create_collection(collection_name)
        db.command({
            "collMod": collection_name,
            "validator": schema,
            "validationLevel": "strict",
        })
    except Exception as e:
        logger.warning("Schema validator setup warning for '%s': %s", collection_name, e)


def setup_schema_validation():
    """
    Applies strict MongoDB JSON Schema validation ($jsonSchema) to both
    'records' and 'duplicate_logs' collections.
    """
    records_schema = {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "name",
                "email",
                "phone",
                "category",
                "data",
                "content_hash",
                "size_bytes",
                "status",
                "created_at",
            ],
            "properties": {
                "name": {"bsonType": "string", "minLength": 2, "description": "must be a string"},
                "email": {"bsonType": "string", "pattern": "^.+@.+$", "description": "must be a valid email"},
                "phone": {"bsonType": "string", "minLength": 10, "description": "must be a phone string"},
                "category": {"bsonType": "string", "minLength": 2, "description": "must be a category string"},
                "data": {"bsonType": "string", "minLength": 1, "description": "must be non-empty record content"},
                "content_hash": {
                    "bsonType": "string",
                    "pattern": "^[a-f0-9]{64}$",
                    "description": "SHA-256 hex digest required",
                },
                "size_bytes": {
                    "bsonType": ["int", "long"],
                    "minimum": 0,
                    "description": "non-negative byte size required",
                },
                "status": {
                    "enum": ["verified", "pending", "rejected"],
                    "description": "must be one of the status enum values",
                },
                "metadata": {"bsonType": "object"},
                "created_at": {"bsonType": "date"},
                "updated_at": {"bsonType": ["date", "null"]},
            },
        }
    }
    duplicate_logs_schema = {
        "$jsonSchema": {
            "bsonType": "object",
            "required": ["email", "phone", "content_hash", "duplicate_fields", "bytes_saved", "detected_at"],
            "properties": {
                "email": {"bsonType": "string"},
                "phone": {"bsonType": "string"},
                "content_hash": {"bsonType": "string", "pattern": "^[a-f0-9]{64}$"},
                "category": {"bsonType": "string"},
                "duplicate_fields": {
                    "bsonType": "array",
                    "minItems": 1,
                    "items": {"bsonType": "string"},
                },
                "size_bytes": {"bsonType": ["int", "long"], "minimum": 0},
                "bytes_saved": {"bsonType": ["int", "long"], "minimum": 0},
                "detected_at": {"bsonType": "date"},
            },
        }
    }

    _apply_collection_schema("records", records_schema)
    _apply_collection_schema("duplicate_logs", duplicate_logs_schema)


def migrate_legacy_records():
    """
    Backfills content_hash, size_bytes, status, metadata, and created_at on any
    legacy documents before strict $jsonSchema validation is enforced.
    """
    try:
        cursor = records_collection.find({"$or": [
            {"content_hash": {"$exists": False}},
            {"size_bytes": {"$exists": False}},
            {"status": {"$exists": False}},
            {"created_at": {"$exists": False}},
        ]})
        for r in cursor:
            data_text = r.get("data", "")
            records_collection.update_one(
                {"_id": r["_id"]},
                {"$set": {
                    "content_hash": r.get("content_hash") or compute_content_hash(data_text),
                    "size_bytes": r.get("size_bytes") if r.get("size_bytes") is not None else compute_size_bytes(data_text),
                    "status": r.get("status") or "verified",
                    "metadata": r.get("metadata") or {"encoding": "utf-8", "content_type": "text/plain"},
                    "created_at": r.get("created_at") or datetime.now(timezone.utc),
                    "updated_at": r.get("updated_at"),
                }}
            )
    except Exception as e:
        logger.warning("Legacy migration warning: %s", e)


def init_database():
    """Runs idempotent MongoDB startup tasks (migration, indexes, strict schemas)."""
    migrate_legacy_records()
    setup_indexes()
    setup_schema_validation()
