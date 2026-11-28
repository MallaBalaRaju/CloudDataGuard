import os
import re
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError
from bson import ObjectId

from backend.app.database import (
    records_collection,
    duplicate_logs_collection,
    compute_content_hash,
    compute_bytes_hash,
    compute_size_bytes,
)
from backend.app.schemas import RecordCreate, RecordUpdate, RecordUploadMeta

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB limit for uploaded files

router = APIRouter(
    prefix="/records",
    tags=["Records"]
)


# ─────────────────────────────────────────────────────────
# HELPER FUNCTIONS (Serialization & Duplicate Logging)
# ─────────────────────────────────────────────────────────

def _log_duplicate(
    email: str,
    phone: str,
    content_hash: str,
    category: str,
    dup_fields: list[str],
    size_bytes: int,
) -> None:
    """Persists an audit entry when redundant data ingestion is blocked."""
    duplicate_logs_collection.insert_one({
        "email":            email,
        "phone":            phone,
        "content_hash":     content_hash,
        "category":         category,
        "duplicate_fields": dup_fields,
        "size_bytes":       size_bytes,
        "bytes_saved":      size_bytes,
        "detected_at":      datetime.now(timezone.utc),
    })


def _serialize(record: dict) -> dict:
    """Serializes MongoDB BSON document into JSON-serializable dictionary."""
    return {
        "id":           str(record["_id"]),
        "name":         record.get("name", ""),
        "email":        record.get("email", ""),
        "phone":        record.get("phone", ""),
        "category":     record.get("category", ""),
        "data":         record.get("data", ""),
        "content_hash": record.get("content_hash"),
        "size_bytes":   record.get("size_bytes", compute_size_bytes(record.get("data", ""))),
        "status":       record.get("status", "verified"),
        "metadata":     record.get("metadata", {"encoding": "utf-8", "content_type": "text/plain"}),
        "created_at":   record["created_at"].isoformat() if record.get("created_at") else None,
        "updated_at":   record["updated_at"].isoformat() if record.get("updated_at") else None,
    }


# ─────────────────────────────────────────────────────────
# CREATE  –  POST /records, POST /records/add & POST /records/upload
# ─────────────────────────────────────────────────────────

def _store_unique_record(
    *,
    name: str,
    email: str,
    phone: str,
    category: str,
    data: str,
    content_hash: str,
    size_bytes: int,
    metadata: dict,
):
    """Checks for duplicates, logs blocked redundancies (409), or inserts a new record (201)."""
    existing = records_collection.find_one(
        {
            "$or": [
                {"email": email},
                {"phone": phone},
                {"content_hash": content_hash},
            ]
        }
    )

    if existing:
        dup_fields = []
        if existing.get("email") == email:
            dup_fields.append("email")
        if existing.get("phone") == phone:
            dup_fields.append("phone")
        if existing.get("content_hash") == content_hash:
            dup_fields.append("content_hash (identical data payload)")

        _log_duplicate(
            email=email,
            phone=phone,
            content_hash=content_hash,
            category=category,
            dup_fields=dup_fields,
            size_bytes=size_bytes,
        )

        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "status":           "rejected",
                "message":          "Redundant data detected. Storage of duplicate content was prevented.",
                "duplicate_fields": dup_fields,
                "bytes_saved":      size_bytes,
            },
        )

    new_record = {
        "name":         name,
        "email":        email,
        "phone":        phone,
        "category":     category,
        "data":         data,
        "content_hash": content_hash,
        "size_bytes":   size_bytes,
        "metadata":     metadata,
        "status":       "verified",
        "created_at":   datetime.now(timezone.utc),
        "updated_at":   None,
    }

    try:
        result = records_collection.insert_one(new_record)
    except DuplicateKeyError:
        _log_duplicate(
            email=email,
            phone=phone,
            content_hash=content_hash,
            category=category,
            dup_fields=["unique_index_constraint"],
            size_bytes=size_bytes,
        )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "status":           "rejected",
                "message":          "Redundant data detected via database unique index constraint. Record not added.",
                "duplicate_fields": ["unique_index_constraint"],
                "bytes_saved":      size_bytes,
            },
        )

    return {
        "status":       "success",
        "message":      "Unique and verified record added successfully.",
        "record_id":    str(result.inserted_id),
        "content_hash": content_hash,
        "size_bytes":   size_bytes,
    }


@router.post("", status_code=status.HTTP_201_CREATED, summary="Add a new record (Create)")
@router.post("/add", status_code=status.HTTP_201_CREATED, summary="Add a new record (Create alias)")
def add_record(record: RecordCreate):
    """
    Creates a new unique record in MongoDB with SHA-256 redundancy detection.

    Duplicates are detected on:
    1. Email address
    2. Phone number
    3. Content Hash (Identical data redundancy)
    """
    return _store_unique_record(
        name=record.name,
        email=str(record.email).lower().strip(),
        phone=record.phone,
        category=record.category,
        data=record.data,
        content_hash=compute_content_hash(record.data),
        size_bytes=compute_size_bytes(record.data),
        metadata={"encoding": "utf-8", "content_type": "text/plain", "source": "text_input"},
    )


@router.post("/upload", status_code=status.HTTP_201_CREATED, summary="Upload and deduplicate a file")
async def upload_record_file(
    name: str = Form(...),
    email: str = Form(...),
    phone: str = Form(...),
    category: str = Form(...),
    file: UploadFile = File(...),
):
    """
    Hashes an uploaded file (UTF-8 text or binary) via SHA-256, checks for
    duplicate identity or identical content, and stores or logs the attempt.
    """
    try:
        meta = RecordUploadMeta(name=name, email=email, phone=phone, category=category)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(include_url=False, include_context=False),
        )

    raw_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Uploaded file is empty.",
        )
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Uploaded file exceeds 5 MB limit.",
        )

    safe_filename = os.path.basename(file.filename or "uploaded_file")
    content_type = file.content_type or "application/octet-stream"

    is_text = False
    stored_data = ""
    if b"\x00" not in raw_bytes:
        try:
            decoded = raw_bytes.decode("utf-8").strip()
            if decoded:
                is_text = True
                stored_data = decoded
        except UnicodeDecodeError:
            is_text = False

    if is_text:
        content_hash = compute_content_hash(stored_data)
        size_bytes = compute_size_bytes(stored_data)
        encoding = "utf-8"
    else:
        content_hash = compute_bytes_hash(raw_bytes)
        size_bytes = len(raw_bytes)
        stored_data = f"[Binary File: {safe_filename} | {content_type} | {size_bytes} bytes]"
        encoding = "binary"

    return _store_unique_record(
        name=meta.name,
        email=str(meta.email).lower().strip(),
        phone=meta.phone,
        category=meta.category,
        data=stored_data,
        content_hash=content_hash,
        size_bytes=size_bytes,
        metadata={
            "encoding": encoding,
            "content_type": content_type,
            "filename": safe_filename,
            "source": "file_upload",
        },
    )


# ─────────────────────────────────────────────────────────
# READ ALL  –  GET /records/
# ─────────────────────────────────────────────────────────

@router.get("", summary="Get all records with search, filter, and pagination")
@router.get("/", summary="Get all records with search, filter, and pagination (slash)")
def get_records(
    search:   Optional[str] = Query(None, description="Search name, email, phone, or category"),
    category: Optional[str] = Query(None, description="Filter by exact category"),
    page:     int            = Query(1, ge=1, description="Page number"),
    limit:    int            = Query(20, ge=1, le=100, description="Records per page"),
):
    """
    Returns stored records from MongoDB with optional search query,
    category filtering, and pagination support.
    """
    query: dict = {}

    if search:
        safe_search = re.escape(search.strip())
        if safe_search:
            search_regex = {"$regex": safe_search, "$options": "i"}
            query["$or"] = [
                {"name": search_regex},
                {"email": search_regex},
                {"phone": search_regex},
                {"category": search_regex},
                {"content_hash": search_regex}
            ]

    if category:
        safe_category = re.escape(category.strip())
        if safe_category:
            query["category"] = {"$regex": f"^{safe_category}$", "$options": "i"}

    total = records_collection.count_documents(query)
    skip = (page - 1) * limit

    cursor = records_collection.find(query).sort("created_at", -1).skip(skip).limit(limit)
    records = [_serialize(r) for r in cursor]

    return {
        "total":   total,
        "page":    page,
        "limit":   limit,
        "pages":   (total + limit - 1) // limit if total > 0 else 1,
        "records": records
    }


# ─────────────────────────────────────────────────────────
# AGGREGATION STATISTICS  –  GET /records/stats
# ─────────────────────────────────────────────────────────

@router.get("/stats", summary="Get MongoDB aggregation statistics")
def get_statistics():
    """
    Demonstrates MongoDB Aggregation Framework:
    Uses a single $facet pipeline on 'records' for summary counts, stored bytes,
    and per-category breakdown, plus an aggregation on 'duplicate_logs' for savings.
    """
    records_facet = list(records_collection.aggregate([
        {
            "$facet": {
                "summary": [
                    {
                        "$group": {
                            "_id": None,
                            "total_records": {"$sum": 1},
                            "verified_records": {
                                "$sum": {"$cond": [{"$eq": ["$status", "verified"]}, 1, 0]}
                            },
                            "total_stored_bytes": {"$sum": "$size_bytes"}
                        }
                    }
                ],
                "categories": [
                    {
                        "$group": {
                            "_id": "$category",
                            "count": {"$sum": 1},
                            "total_bytes": {"$sum": "$size_bytes"},
                            "avg_bytes": {"$avg": "$size_bytes"},
                            "latest_record": {"$max": "$created_at"}
                        }
                    },
                    {"$sort": {"count": -1}}
                ]
            }
        }
    ]))

    facet_doc = records_facet[0] if records_facet else {}
    summary_list = facet_doc.get("summary") or []
    summary = summary_list[0] if summary_list else {}

    total_records = int(summary.get("total_records") or 0)
    verified_records = int(summary.get("verified_records") or 0)
    total_stored_bytes = int(summary.get("total_stored_bytes") or 0)

    categories = []
    for doc in facet_doc.get("categories") or []:
        latest = doc.get("latest_record")
        categories.append({
            "category":      doc["_id"] or "Uncategorized",
            "count":         doc["count"],
            "total_bytes":   int(doc.get("total_bytes") or 0),
            "avg_bytes":     round(float(doc.get("avg_bytes") or 0), 2),
            "latest_record": latest.isoformat() if isinstance(latest, datetime) else None
        })

    dup_res = list(duplicate_logs_collection.aggregate([
        {
            "$group": {
                "_id": None,
                "duplicates_detected": {"$sum": 1},
                "total_saved_bytes": {"$sum": "$bytes_saved"}
            }
        }
    ]))
    dup_summary = dup_res[0] if dup_res else {}
    duplicates_detected = int(dup_summary.get("duplicates_detected") or 0)
    total_saved_bytes = int(dup_summary.get("total_saved_bytes") or 0)

    # Deduplication efficiency percentage
    total_attempts = total_records + duplicates_detected
    dedup_ratio = round((duplicates_detected / total_attempts) * 100, 2) if total_attempts > 0 else 0.0

    return {
        "total_records":       total_records,
        "verified_records":    verified_records,
        "duplicates_detected": duplicates_detected,
        "storage_metrics": {
            "total_records":               total_records,
            "verified_records":            verified_records,
            "duplicates_detected":         duplicates_detected,
            "total_stored_bytes":          total_stored_bytes,
            "total_redundant_bytes_saved": total_saved_bytes,
            "deduplication_ratio_percent": dedup_ratio
        },
        "categories": categories
    }


# ─────────────────────────────────────────────────────────
# INDEX INSPECTOR  –  GET /records/indexes
# ─────────────────────────────────────────────────────────

@router.get("/indexes", summary="Inspect all MongoDB indexes for viva demonstration")
def get_indexes():
    """
    Returns information on all existing indexes across collections.
    Used for academic viva to demonstrate NoSQL indexing concepts.
    """
    records_indexes = []
    for idx in records_collection.list_indexes():
        records_indexes.append({
            "name":      idx.get("name"),
            "key":       dict(idx.get("key")),
            "unique":    idx.get("unique", False),
            "version":   idx.get("v")
        })

    duplicate_indexes = []
    for idx in duplicate_logs_collection.list_indexes():
        duplicate_indexes.append({
            "name":      idx.get("name"),
            "key":       dict(idx.get("key")),
            "unique":    idx.get("unique", False),
            "version":   idx.get("v")
        })

    return {
        "records_collection_indexes": records_indexes,
        "duplicate_logs_indexes":    duplicate_indexes
    }


# ─────────────────────────────────────────────────────────
# QUERY EXPLAIN  –  GET /records/explain
# ─────────────────────────────────────────────────────────

@router.get("/explain", summary="Demonstrate MongoDB query execution plan via explain()")
def explain_query(
    field: Literal["email", "phone", "content_hash", "category", "name"] = Query(
        "email", description="Field to query: email, phone, content_hash, category, or name"
    ),
    value: str = Query("alice@example.com", description="Value to match")
):
    """
    Runs MongoDB `.explain()` on a query to demonstrate
    Index Scan (IXSCAN) vs Collection Scan (COLLSCAN) performance for academic evaluation.
    """
    query = {field: value}

    try:
        # Run explain on the query
        explanation = records_collection.find(query).explain()
        exec_stats = explanation.get("executionStats", {})
        
        # Navigate winning plan stages
        query_planner = explanation.get("queryPlanner", {})
        winning_plan = query_planner.get("winningPlan", {})
        
        # Check if IXSCAN / EXPRESS_IXSCAN or COLLSCAN
        def find_stage_and_index(plan):
            stage = plan.get("stage", "UNKNOWN")
            index_name = plan.get("indexName")
            if "IXSCAN" in stage:
                return stage, index_name
            if "inputStage" in plan:
                sub_stage, sub_index = find_stage_and_index(plan["inputStage"])
                if "IXSCAN" in sub_stage:
                    return sub_stage, sub_index
            if "inputStages" in plan:
                for sub_p in plan["inputStages"]:
                    sub_stage, sub_index = find_stage_and_index(sub_p)
                    if "IXSCAN" in sub_stage:
                        return sub_stage, sub_index
            return stage, index_name

        stage, index_name = find_stage_and_index(winning_plan)
        is_index = ("IXSCAN" in stage) or (bool(index_name))
        display_index = index_name or (f"{field}_1 ({stage})" if is_index else "None (Full Collection Scan)")

        return {
            "query":                 query,
            "execution_stage":       stage,
            "index_used":            display_index,
            "is_index_used":         is_index,
            "execution_time_millis": exec_stats.get("executionTimeMillis", 0),
            "total_keys_examined":   exec_stats.get("totalKeysExamined", 0),
            "total_docs_examined":   exec_stats.get("totalDocsExamined", 0),
            "n_returned":            exec_stats.get("nReturned", 0),
            "summary": (
                f"Query on '{field}' used Index '{display_index}' ({stage}) in {exec_stats.get('executionTimeMillis', 0)}ms."
                if is_index else
                f"Query on '{field}' performed a COLLSCAN (Full Collection Scan) across {exec_stats.get('totalDocsExamined', 0)} documents."
            )
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Explain execution failed: {str(e)}")


# ─────────────────────────────────────────────────────────
# READ ONE  –  GET /records/{record_id}
# ─────────────────────────────────────────────────────────

@router.get("/{record_id}", summary="Get a single record by ID (Read One)")
def get_record(record_id: str):
    """
    Retrieves a single record by its 24-character BSON ObjectId.
    """
    try:
        object_id = ObjectId(record_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid record ID format. Must be a 24-character hex string."
        )

    record = records_collection.find_one({"_id": object_id})
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Record with ID '{record_id}' not found."
        )

    return _serialize(record)


# ─────────────────────────────────────────────────────────
# UPDATE  –  PUT /records/{record_id}
# ─────────────────────────────────────────────────────────

@router.put("/{record_id}", summary="Update an existing record (Update)")
def update_record(record_id: str, updates: RecordUpdate):
    """
    Updates an existing record in MongoDB.
    Validates field updates and checks for conflicts against other records.
    """
    try:
        object_id = ObjectId(record_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid record ID format."
        )

    existing = records_collection.find_one({"_id": object_id})
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Record with ID '{record_id}' not found."
        )

    update_data: dict = {}
    if updates.name is not None:
        update_data["name"] = updates.name.strip()
    if updates.email is not None:
        update_data["email"] = str(updates.email).lower().strip()
    if updates.phone is not None:
        update_data["phone"] = updates.phone.strip()
    if updates.category is not None:
        update_data["category"] = updates.category.strip()
    if updates.data is not None:
        update_data["data"] = updates.data.strip()
        update_data["content_hash"] = compute_content_hash(updates.data)
        update_data["size_bytes"] = compute_size_bytes(updates.data)

    if not update_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided to update."
        )

    update_data["updated_at"] = datetime.now(timezone.utc)

    # Conflict check against other records
    conflict_or = []
    if "email" in update_data:
        conflict_or.append({"email": update_data["email"]})
    if "phone" in update_data:
        conflict_or.append({"phone": update_data["phone"]})
    if "content_hash" in update_data:
        conflict_or.append({"content_hash": update_data["content_hash"]})

    if conflict_or:
        conflict = records_collection.find_one({
            "_id": {"$ne": object_id},
            "$or": conflict_or
        })
        if conflict:
            dup_fields = []
            if conflict.get("email") == update_data.get("email"):
                dup_fields.append("email")
            if conflict.get("phone") == update_data.get("phone"):
                dup_fields.append("phone")
            if conflict.get("content_hash") == update_data.get("content_hash"):
                dup_fields.append("content_hash")

            attempted_size = int(update_data.get("size_bytes", existing.get("size_bytes", 0)))
            _log_duplicate(
                email=update_data.get("email", existing.get("email", "")),
                phone=update_data.get("phone", existing.get("phone", "")),
                content_hash=update_data.get("content_hash", existing.get("content_hash", "")),
                category=update_data.get("category", existing.get("category", "")),
                dup_fields=dup_fields,
                size_bytes=attempted_size,
            )

            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "status":           "rejected",
                    "message":          "Update rejected — duplicate data detected in existing record.",
                    "duplicate_fields": dup_fields,
                    "bytes_saved":      attempted_size,
                },
            )

    try:
        records_collection.update_one(
            {"_id": object_id},
            {"$set": update_data}
        )
    except DuplicateKeyError:
        attempted_size = int(update_data.get("size_bytes", existing.get("size_bytes", 0)))
        _log_duplicate(
            email=update_data.get("email", existing.get("email", "")),
            phone=update_data.get("phone", existing.get("phone", "")),
            content_hash=update_data.get("content_hash", existing.get("content_hash", "")),
            category=update_data.get("category", existing.get("category", "")),
            dup_fields=["unique_index_constraint"],
            size_bytes=attempted_size,
        )
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "status":           "rejected",
                "message":          "Update rejected — duplicate key constraint violation.",
                "duplicate_fields": ["unique_index_constraint"],
                "bytes_saved":      attempted_size,
            },
        )

    return {
        "status":  "success",
        "message": "Record updated successfully."
    }


# ─────────────────────────────────────────────────────────
# DELETE  –  DELETE /records/{record_id}
# ─────────────────────────────────────────────────────────

@router.delete("/{record_id}", summary="Delete a record (Delete)")
def delete_record(record_id: str):
    """
    Deletes an existing record document from MongoDB.
    """
    try:
        object_id = ObjectId(record_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid record ID format."
        )

    result = records_collection.delete_one({"_id": object_id})
    if result.deleted_count == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Record with ID '{record_id}' not found."
        )

    return {
        "status":  "success",
        "message": "Record deleted successfully."
    }


# ─────────────────────────────────────────────────────────
# DUPLICATE LOGS  –  GET /records/logs/duplicates
# ─────────────────────────────────────────────────────────

@router.get("/logs/duplicates", summary="Get redundancy removal detection audit logs")
def get_duplicate_logs(
    page:  int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100)
):
    """
    Retrieves history of blocked duplicate attempts from MongoDB duplicate_logs collection.
    """
    total = duplicate_logs_collection.count_documents({})
    skip = (page - 1) * limit
    cursor = duplicate_logs_collection.find().sort("detected_at", -1).skip(skip).limit(limit)

    logs = []
    for log in cursor:
        logs.append({
            "id":               str(log["_id"]),
            "email":            log.get("email", ""),
            "phone":            log.get("phone", ""),
            "content_hash":     log.get("content_hash", ""),
            "category":         log.get("category", ""),
            "duplicate_fields": log.get("duplicate_fields", []),
            "size_bytes":       log.get("size_bytes", 0),
            "bytes_saved":      log.get("bytes_saved", 0),
            "detected_at":      log["detected_at"].isoformat() if log.get("detected_at") else None,
        })

    return {
        "total": total,
        "page":  page,
        "limit": limit,
        "pages": (total + limit - 1) // limit if total > 0 else 1,
        "logs":  logs
    }
