// =========================================================================
// CloudDataGuard — Frontend JavaScript
// System: Intelligent NoSQL Data Redundancy Removal System
// Architecture: Full CRUD, File Deduplication, Aggregation Charts, Export
// =========================================================================

const API = (window.location.origin && window.location.origin.startsWith("http"))
    ? window.location.origin
    : "http://127.0.0.1:8000";

const RECORDS_LIMIT = 15;
const DUP_LOGS_LIMIT = 10;
const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const PHONE_REGEX = /^\+?[\d\s\-()]+$/;
const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

// State
let currentPage = 1;
let currentDupPage = 1;
let currentSearch = "";
let currentCategory = "";
let currentInputMode = "text";
let pendingDeleteId = null;
let sampleRecord = null;
let explainValueEdited = false;


// ═════════════════════════════════════════════════════════════════════════
// INITIALIZATION
// ═════════════════════════════════════════════════════════════════════════

document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    suggestExplainValue();
    loadDashboard();
});

function bindEvents() {
    // Forms & live error clearing
    const recordForm = document.getElementById("recordForm");
    if (recordForm) {
        recordForm.addEventListener("submit", addRecord);
        recordForm.addEventListener("input", e => {
            e.target.classList.remove("input-error");
            clearInlineMessage("createMessage");
        });
    }

    const editForm = document.getElementById("editForm");
    if (editForm) {
        editForm.addEventListener("submit", submitEditRecord);
        editForm.addEventListener("input", e => {
            e.target.classList.remove("input-error");
            clearInlineMessage("editMessage");
        });
    }

    // Input mode switcher (text vs file upload)
    document.querySelectorAll(".mode-btn[data-input-mode]").forEach(btn => {
        btn.addEventListener("click", () => setInputMode(btn.dataset.inputMode));
    });

    document.getElementById("recordFile")?.addEventListener("change", updateSelectedFileInfo);

    // Create, Refresh & Export actions
    document.getElementById("fillSampleBtn")?.addEventListener("click", fillSampleData);
    document.getElementById("refreshDashboardBtn")?.addEventListener("click", loadDashboard);
    document.getElementById("exportCsvBtn")?.addEventListener("click", () => exportRecords("csv"));
    document.getElementById("exportJsonBtn")?.addEventListener("click", () => exportRecords("json"));
    document.getElementById("exportAuditCsvBtn")?.addEventListener("click", exportAuditLogsCsv);

    // Search & Category filter
    document.getElementById("searchBtn")?.addEventListener("click", applySearch);
    document.getElementById("clearSearchBtn")?.addEventListener("click", clearSearch);
    document.getElementById("searchInput")?.addEventListener("keydown", e => {
        if (e.key === "Enter") applySearch();
    });
    document.getElementById("filterCategory")?.addEventListener("change", applySearch);

    // Tabs
    document.querySelectorAll(".tab-btn[data-tab]").forEach(btn => {
        btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    // Query explain() controls
    document.getElementById("explainField")?.addEventListener("change", () => {
        explainValueEdited = false;
        suggestExplainValue();
    });
    document.getElementById("explainValue")?.addEventListener("input", () => {
        explainValueEdited = true;
    });
    document.getElementById("runExplainBtn")?.addEventListener("click", runExplain);

    // Modals (close buttons, backdrop, Escape, confirm delete)
    document.querySelectorAll("[data-close-modal]").forEach(btn => {
        btn.addEventListener("click", () => closeModalById(btn.dataset.closeModal));
    });

    ["editModal", "viewModal", "deleteModal"].forEach(id => {
        document.getElementById(id)?.addEventListener("click", e => {
            if (e.target.id === id) closeAllModals();
        });
    });

    document.addEventListener("keydown", e => {
        if (e.key === "Escape") closeAllModals();
    });

    document.getElementById("confirmDeleteBtn")?.addEventListener("click", confirmDelete);

    // Delegated clicks for records table action buttons
    document.getElementById("recordsTableBody")?.addEventListener("click", e => {
        const btn = e.target.closest("button[data-action][data-id]");
        if (!btn) return;
        const { action, id } = btn.dataset;
        if (action === "view") openViewModal(id);
        else if (action === "edit") openEditModal(id);
        else if (action === "delete") openDeleteModal(id);
    });

    // Delegated clicks for both paginators
    bindPaginationHandler("pagination", page => {
        currentPage = page;
        loadRecords();
    });
    bindPaginationHandler("duplicateLogsPagination", page => {
        currentDupPage = page;
        loadDuplicateLogs();
    });
}

function bindPaginationHandler(containerId, onPageChange) {
    document.getElementById(containerId)?.addEventListener("click", e => {
        const btn = e.target.closest("button[data-page]");
        if (!btn) return;
        const page = Number(btn.dataset.page);
        if (Number.isInteger(page) && page >= 1) onPageChange(page);
    });
}

function setInputMode(mode) {
    currentInputMode = mode === "file" ? "file" : "text";
    document.querySelectorAll(".mode-btn[data-input-mode]").forEach(btn => {
        btn.classList.toggle("active", btn.dataset.inputMode === currentInputMode);
    });
    document.getElementById("textPayloadGroup")?.classList.toggle("hidden", currentInputMode !== "text");
    document.getElementById("fileUploadGroup")?.classList.toggle("hidden", currentInputMode !== "file");
    document.getElementById("data")?.classList.remove("input-error");
    document.querySelector(".file-drop-box")?.classList.remove("input-error");
    clearInlineMessage("createMessage");
}

function updateSelectedFileInfo() {
    const fileInput = document.getElementById("recordFile");
    const infoEl = document.getElementById("selectedFileInfo");
    const dropBox = document.querySelector(".file-drop-box");
    dropBox?.classList.remove("input-error");
    clearInlineMessage("createMessage");

    const file = fileInput?.files?.[0];
    if (!infoEl) return;
    infoEl.textContent = file ? `${file.name} (${formatBytes(file.size)})` : "No file selected";
}


// ═════════════════════════════════════════════════════════════════════════
// 1. DATABASE CONNECTIVITY
// ═════════════════════════════════════════════════════════════════════════

async function checkDatabaseStatus() {
    const el = document.getElementById("databaseStatus");
    try {
        const res = await fetch(`${API}/database-status`);
        const result = await res.json();
        if (res.ok && result.status === "connected") {
            el.textContent = "● MongoDB Connected";
            el.className = "status connected";
        } else {
            el.textContent = "● Database Disconnected";
            el.className = "status disconnected";
        }
    } catch {
        el.textContent = "● API Offline";
        el.className = "status disconnected";
    }
}


// ═════════════════════════════════════════════════════════════════════════
// 2. DASHBOARD ORCHESTRATION (Parallel Fetches)
// ═════════════════════════════════════════════════════════════════════════

async function loadDashboard() {
    await Promise.all([
        checkDatabaseStatus(),
        loadStatistics(),
        loadRecords(),
        loadIndexes(),
        loadDuplicateLogs(),
    ]);
}


// ═════════════════════════════════════════════════════════════════════════
// 3. AGGREGATION STATISTICS & VISUAL CHARTS
// ═════════════════════════════════════════════════════════════════════════

async function loadStatistics() {
    try {
        const res = await fetch(`${API}/records/stats`);
        if (!res.ok) return;
        const stats = await res.json();

        document.getElementById("totalRecords").textContent = stats.total_records.toLocaleString();
        document.getElementById("verifiedRecords").textContent = stats.verified_records.toLocaleString();
        document.getElementById("duplicateRecords").textContent = stats.duplicates_detected.toLocaleString();

        const sm = stats.storage_metrics || {};
        document.getElementById("storedDataSize").textContent = formatBytes(sm.total_stored_bytes || 0);
        document.getElementById("savedDataSize").textContent = formatBytes(sm.total_redundant_bytes_saved || 0);
        document.getElementById("dedupRatio").textContent = `${sm.deduplication_ratio_percent || 0}%`;

        const categories = stats.categories || [];
        renderCategoryTable(categories);
        populateCategoryFilter(categories);
        renderStorageCharts(sm, categories);
    } catch (err) {
        console.error("Stats load error:", err);
    }
}

function renderStorageCharts(sm, categories) {
    const storageEl = document.getElementById("storageChartContainer");
    if (storageEl) {
        const stored = Number(sm.total_stored_bytes || 0);
        const saved = Number(sm.total_redundant_bytes_saved || 0);
        const totalFootprint = stored + saved;

        if (totalFootprint === 0) {
            storageEl.innerHTML = `<p class="empty">No stored or blocked bytes yet.</p>`;
        } else {
            const storedPct = ((stored / totalFootprint) * 100).toFixed(1);
            const savedPct = ((saved / totalFootprint) * 100).toFixed(1);
            storageEl.innerHTML = `
                <div class="stacked-bar" aria-label="Storage distribution">
                    <div class="stacked-segment stored" style="width:${storedPct}%" title="Active Stored: ${formatBytes(stored)} (${storedPct}%)"></div>
                    <div class="stacked-segment saved" style="width:${savedPct}%" title="Storage Saved: ${formatBytes(saved)} (${savedPct}%)"></div>
                </div>
                <div class="chart-legend">
                    <span class="legend-item"><i class="legend-dot stored"></i>Active Stored: <strong>${formatBytes(stored)}</strong> (${storedPct}%)</span>
                    <span class="legend-item"><i class="legend-dot saved"></i>Storage Saved: <strong>${formatBytes(saved)}</strong> (${savedPct}%)</span>
                </div>
            `;
        }
    }

    const catEl = document.getElementById("categoryChartContainer");
    if (catEl) {
        if (!categories.length) {
            catEl.innerHTML = `<p class="empty">No category metrics available yet.</p>`;
        } else {
            const maxBytes = Math.max(...categories.map(c => Number(c.total_bytes || 0)), 1);
            catEl.innerHTML = `<div class="bar-list">${categories.slice(0, 6).map(cat => {
                const bytes = Number(cat.total_bytes || 0);
                const pct = Math.max(4, Math.round((bytes / maxBytes) * 100));
                return `
                    <div class="bar-row">
                        <div class="bar-meta">
                            <strong>${esc(cat.category)}</strong>
                            <span>${cat.count} docs &bull; ${formatBytes(bytes)}</span>
                        </div>
                        <div class="bar-track">
                            <div class="bar-fill" style="width:${pct}%"></div>
                        </div>
                    </div>
                `;
            }).join("")}</div>`;
        }
    }
}

function populateCategoryFilter(categories) {
    const select = document.getElementById("filterCategory");
    if (!select) return;

    const names = categories
        .map(c => c.category)
        .filter(name => name && name !== "Uncategorized");

    if (currentCategory && !names.some(n => n.toLowerCase() === currentCategory.toLowerCase())) {
        names.push(currentCategory);
    }

    const matched = names.find(n => n.toLowerCase() === currentCategory.toLowerCase());
    select.innerHTML = `<option value="">All Categories</option>` +
        names.map(name => `<option value="${esc(name)}">${esc(name)}</option>`).join("");
    select.value = matched || currentCategory;
}

function renderCategoryTable(categories) {
    const tbody = document.getElementById("categoryTableBody");
    if (!tbody) return;

    if (categories.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" class="empty">No category data available yet.</td></tr>`;
        return;
    }

    tbody.innerHTML = categories.map(cat => `
        <tr>
            <td><strong>${esc(cat.category)}</strong></td>
            <td><span class="count-badge">${cat.count} docs</span></td>
            <td>${formatBytes(cat.total_bytes)}</td>
            <td>${cat.avg_bytes} bytes</td>
            <td>${cat.latest_record ? fmtDate(cat.latest_record) : "—"}</td>
        </tr>
    `).join("");
}


// ═════════════════════════════════════════════════════════════════════════
// 4. READ ALL (Records Table with Search, Filter & Pagination)
// ═════════════════════════════════════════════════════════════════════════

async function loadRecords() {
    const tbody = document.getElementById("recordsTableBody");
    tbody.innerHTML = `<tr><td colspan="11" class="empty"><span class="spinner"></span> Loading MongoDB records…</td></tr>`;

    const params = new URLSearchParams({
        page: currentPage,
        limit: RECORDS_LIMIT,
    });
    if (currentSearch) params.set("search", currentSearch);
    if (currentCategory) params.set("category", currentCategory);

    try {
        const res = await fetch(`${API}/records/?${params}`);
        if (!res.ok) throw new Error("Failed to load records");
        const result = await res.json();

        tbody.innerHTML = "";

        if (result.records.length === 0) {
            tbody.innerHTML = `<tr><td colspan="11" class="empty">No records found matching query.</td></tr>`;
            renderPagination("pagination", 0, 1, 1, "records");
            return;
        }

        if (!currentSearch && !currentCategory) {
            sampleRecord = result.records[0];
        } else if (!sampleRecord) {
            sampleRecord = result.records[0];
        }
        if (!explainValueEdited) suggestExplainValue();

        const offset = (currentPage - 1) * RECORDS_LIMIT;
        result.records.forEach((record, i) => {
            const shortHash = record.content_hash ? record.content_hash.substring(0, 8) + "…" : "—";
            const row = document.createElement("tr");
            row.innerHTML = `
                <td>${offset + i + 1}</td>
                <td><strong>${esc(record.name)}</strong></td>
                <td>${esc(record.email)}</td>
                <td>${esc(record.phone)}</td>
                <td><span class="category-badge">${esc(record.category)}</span></td>
                <td class="data-cell" title="${esc(record.data)}">${esc(record.data)}</td>
                <td><code class="hash-badge" title="Full SHA-256: ${esc(record.content_hash)}">${shortHash}</code></td>
                <td>${record.size_bytes || 0} B</td>
                <td><span class="status-badge">${esc(record.status)}</span></td>
                <td>${fmtDate(record.created_at)}</td>
                <td>
                    <div class="action-cell">
                        <button type="button" class="view-btn"   data-action="view"   data-id="${esc(record.id)}" title="Read Single Document">View</button>
                        <button type="button" class="edit-btn"   data-action="edit"   data-id="${esc(record.id)}" title="Update Document">Edit</button>
                        <button type="button" class="delete-btn" data-action="delete" data-id="${esc(record.id)}" title="Delete Document">Delete</button>
                    </div>
                </td>
            `;
            tbody.appendChild(row);
        });

        renderPagination("pagination", result.total, result.page, result.pages, "records");
    } catch (err) {
        tbody.innerHTML = `<tr><td colspan="11" class="empty">Unable to load records from MongoDB.</td></tr>`;
        console.error(err);
    }
}

function renderPagination(containerId, total, page, pages, label) {
    const el = document.getElementById(containerId);
    if (!el) return;
    if (pages <= 1) { el.innerHTML = ""; return; }

    let html = `<span class="page-info">Page ${page} of ${pages} &nbsp;&bull;&nbsp; ${total} ${esc(label)}</span>`;
    if (page > 1) html += `<button type="button" class="secondary-btn page-btn" data-page="${page - 1}">‹ Prev</button>`;
    if (page < pages) html += `<button type="button" class="secondary-btn page-btn" data-page="${page + 1}">Next ›</button>`;
    el.innerHTML = html;
}

function applySearch() {
    currentSearch = document.getElementById("searchInput").value.trim();
    currentCategory = document.getElementById("filterCategory").value.trim();
    currentPage = 1;
    loadRecords();
}

function clearSearch() {
    document.getElementById("searchInput").value = "";
    document.getElementById("filterCategory").value = "";
    currentSearch = "";
    currentCategory = "";
    currentPage = 1;
    loadRecords();
}


// ═════════════════════════════════════════════════════════════════════════
// 5. FORM VALIDATION & CREATE (Text Payload or File Upload)
// ═════════════════════════════════════════════════════════════════════════

function validateRecordInputs(fieldIds, messageId, requireDataText = true) {
    const fields = {
        name: document.getElementById(fieldIds.name),
        email: document.getElementById(fieldIds.email),
        phone: document.getElementById(fieldIds.phone),
        category: document.getElementById(fieldIds.category),
        data: fieldIds.data ? document.getElementById(fieldIds.data) : null,
    };

    Object.values(fields).forEach(el => el?.classList.remove("input-error"));
    document.querySelector(".file-drop-box")?.classList.remove("input-error");
    clearInlineMessage(messageId);

    const payload = {
        name: fields.name.value.trim(),
        email: fields.email.value.trim().toLowerCase(),
        phone: fields.phone.value.trim(),
        category: fields.category.value.trim(),
        data: fields.data ? fields.data.value.trim() : "",
    };

    const errors = [];
    const invalidEls = [];

    if (payload.name.length < 2 || payload.name.length > 100) {
        errors.push("Full Name must be 2–100 characters");
        invalidEls.push(fields.name);
    }
    if (!EMAIL_REGEX.test(payload.email)) {
        errors.push("Enter a valid Email Address");
        invalidEls.push(fields.email);
    }
    const digitCount = (payload.phone.match(/\d/g) || []).length;
    if (payload.phone.length < 10 || payload.phone.length > 15 || !PHONE_REGEX.test(payload.phone) || digitCount < 7) {
        errors.push("Phone must be 10–15 characters using valid digits/symbols (+, -, spaces)");
        invalidEls.push(fields.phone);
    }
    if (payload.category.length < 2 || payload.category.length > 50) {
        errors.push("Category must be 2–50 characters");
        invalidEls.push(fields.category);
    }

    if (requireDataText) {
        if (payload.data.length < 1) {
            errors.push("Data Content cannot be empty");
            invalidEls.push(fields.data);
        }
    } else {
        const file = document.getElementById("recordFile")?.files?.[0];
        if (!file) {
            errors.push("Please select a file to upload");
            document.querySelector(".file-drop-box")?.classList.add("input-error");
        } else if (file.size === 0) {
            errors.push("Uploaded file cannot be empty");
            document.querySelector(".file-drop-box")?.classList.add("input-error");
        } else if (file.size > MAX_UPLOAD_BYTES) {
            errors.push("File exceeds the 5 MB limit");
            document.querySelector(".file-drop-box")?.classList.add("input-error");
        }
    }

    if (errors.length > 0) {
        invalidEls.forEach(el => el?.classList.add("input-error"));
        invalidEls[0]?.focus();
        showInlineMessage(messageId, errors.join(" • "), "error");
        return null;
    }

    return payload;
}

async function addRecord(event) {
    event.preventDefault();

    const isFileMode = currentInputMode === "file";
    const payload = validateRecordInputs(
        {
            name: "name",
            email: "email",
            phone: "phone",
            category: "category",
            data: isFileMode ? null : "data",
        },
        "createMessage",
        !isFileMode
    );
    if (!payload) return;

    const btn = document.getElementById("addSubmitBtn");
    btn.disabled = true;
    btn.textContent = isFileMode ? "Hashing Uploaded File…" : "Verifying & Hashing…";

    try {
        let res;
        if (isFileMode) {
            const formData = new FormData();
            formData.append("name", payload.name);
            formData.append("email", payload.email);
            formData.append("phone", payload.phone);
            formData.append("category", payload.category);
            formData.append("file", document.getElementById("recordFile").files[0]);
            res = await fetch(`${API}/records/upload`, { method: "POST", body: formData });
        } else {
            res = await fetch(`${API}/records/add`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
        }

        const result = await res.json();

        if (res.ok && result.status === "success") {
            toast(`Unique record stored! SHA-256: ${result.content_hash.substring(0, 10)}… (${result.size_bytes} bytes)`, "success");
            event.target.reset();
            updateSelectedFileInfo();
            clearInlineMessage("createMessage");
        } else if (res.status === 409 || result.status === "rejected") {
            let msg = result.message;
            if (result.duplicate_fields?.length) {
                msg += " Redundant field(s): " + result.duplicate_fields.join(", ");
            }
            if (result.bytes_saved) {
                msg += ` [Prevented ${result.bytes_saved} bytes of duplicate cloud storage]`;
            }
            toast(msg, "error");
            showInlineMessage("createMessage", msg, "error");
        } else {
            const errMsg = extractError(result);
            toast(errMsg, "error");
            showInlineMessage("createMessage", errMsg, "error");
        }

        await loadDashboard();
    } catch {
        toast("Unable to connect to CloudDataGuard API.", "error");
    } finally {
        btn.disabled = false;
        btn.textContent = "✔ Submit & Verify Record (Create)";
    }
}


// ═════════════════════════════════════════════════════════════════════════
// 6. READ ONE (View Document Modal with BSON Details)
// ═════════════════════════════════════════════════════════════════════════

async function openViewModal(id) {
    const modal = document.getElementById("viewModal");
    const body = document.getElementById("viewModalBody");
    body.innerHTML = `<p class="loading-text"><span class="spinner"></span> Loading document from MongoDB…</p>`;
    modal.classList.add("active");
    document.body.style.overflow = "hidden";

    try {
        const res = await fetch(`${API}/records/${id}`);
        if (!res.ok) throw new Error("Document not found");
        const r = await res.json();
        const fileField = r.metadata?.filename
            ? `<div class="view-field"><span class="view-label">Uploaded Filename</span><span>${esc(r.metadata.filename)}</span></div>`
            : "";

        body.innerHTML = `
            <div class="view-grid">
                <div class="view-field">
                    <span class="view-label">MongoDB _id (BSON ObjectId)</span>
                    <code>${esc(r.id)}</code>
                </div>
                <div class="view-field">
                    <span class="view-label">Full Name</span>
                    <strong>${esc(r.name)}</strong>
                </div>
                <div class="view-field">
                    <span class="view-label">Email Address (Unique Index)</span>
                    <span>${esc(r.email)}</span>
                </div>
                <div class="view-field">
                    <span class="view-label">Phone Number (Unique Index)</span>
                    <span>${esc(r.phone)}</span>
                </div>
                <div class="view-field">
                    <span class="view-label">Category (Indexed)</span>
                    <span class="category-badge">${esc(r.category)}</span>
                </div>
                <div class="view-field">
                    <span class="view-label">Status</span>
                    <span class="status-badge">${esc(r.status)}</span>
                </div>
                <div class="view-field full-width">
                    <span class="view-label">SHA-256 Content Hash (Cryptographic Redundancy Key)</span>
                    <code class="hash-full">${esc(r.content_hash || "—")}</code>
                </div>
                <div class="view-field">
                    <span class="view-label">Data Size</span>
                    <span>${r.size_bytes || 0} bytes</span>
                </div>
                <div class="view-field">
                    <span class="view-label">Embedded Metadata (BSON Subdocument)</span>
                    <code>${esc(JSON.stringify(r.metadata || {}))}</code>
                </div>
                ${fileField}
                <div class="view-field">
                    <span class="view-label">Created At (BSON ISODate)</span>
                    <span>${fmtDate(r.created_at)}</span>
                </div>
                <div class="view-field">
                    <span class="view-label">Updated At</span>
                    <span>${r.updated_at ? fmtDate(r.updated_at) : "— (Never modified)"}</span>
                </div>
                <div class="view-field full-width">
                    <span class="view-label">Stored Data Content / Payload</span>
                    <pre class="data-preview-box">${esc(r.data)}</pre>
                </div>
            </div>
        `;
    } catch {
        body.innerHTML = `<p class="delete-warning-note" style="padding:20px;">Failed to load record details from MongoDB.</p>`;
    }
}

function closeViewModal() {
    document.getElementById("viewModal").classList.remove("active");
    document.body.style.overflow = "";
}


// ═════════════════════════════════════════════════════════════════════════
// 7. UPDATE (Edit Modal & Submission)
// ═════════════════════════════════════════════════════════════════════════

async function openEditModal(id) {
    const modal = document.getElementById("editModal");
    clearInlineMessage("editMessage");
    ["editName", "editEmail", "editPhone", "editCategory", "editData"].forEach(fid => {
        document.getElementById(fid)?.classList.remove("input-error");
    });

    try {
        const res = await fetch(`${API}/records/${id}`);
        if (!res.ok) throw new Error("Document not found");
        const r = await res.json();

        document.getElementById("editRecordId").value = r.id;
        document.getElementById("editName").value = r.name;
        document.getElementById("editEmail").value = r.email;
        document.getElementById("editPhone").value = r.phone;
        document.getElementById("editCategory").value = r.category;
        document.getElementById("editData").value = r.data;

        modal.classList.add("active");
        document.body.style.overflow = "hidden";
        document.getElementById("editName").focus();
    } catch {
        toast("Unable to load document for editing.", "error");
    }
}

function closeEditModal() {
    document.getElementById("editModal").classList.remove("active");
    document.body.style.overflow = "";
}

async function submitEditRecord(event) {
    event.preventDefault();

    const payload = validateRecordInputs(
        { name: "editName", email: "editEmail", phone: "editPhone", category: "editCategory", data: "editData" },
        "editMessage",
        true
    );
    if (!payload) return;

    const id = document.getElementById("editRecordId").value;
    const btn = document.getElementById("editSubmitBtn");
    btn.disabled = true;
    btn.textContent = "Updating in MongoDB…";

    try {
        const res = await fetch(`${API}/records/${id}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        });
        const result = await res.json();

        if (res.ok && result.status === "success") {
            closeEditModal();
            toast(result.message, "success");
            await loadDashboard();
        } else if (res.status === 409 || result.status === "rejected") {
            let msg = result.message;
            if (result.duplicate_fields?.length) {
                msg += " Duplicate: " + result.duplicate_fields.join(", ");
            }
            showInlineMessage("editMessage", msg, "error");
            await Promise.all([loadStatistics(), loadDuplicateLogs()]);
        } else {
            showInlineMessage("editMessage", extractError(result), "error");
        }
    } catch {
        showInlineMessage("editMessage", "Unable to connect to CloudDataGuard API.", "error");
    } finally {
        btn.disabled = false;
        btn.textContent = "💾 Save Changes (Update)";
    }
}

function showInlineMessage(elementId, msg, type) {
    const el = document.getElementById(elementId);
    if (!el) return;
    el.textContent = msg;
    el.className = `inline-message ${type}`;
}

function clearInlineMessage(elementId) {
    const el = document.getElementById(elementId);
    if (!el) return;
    el.textContent = "";
    el.className = "inline-message";
}


// ═════════════════════════════════════════════════════════════════════════
// 8. DELETE (Confirm Modal & Permanent Deletion)
// ═════════════════════════════════════════════════════════════════════════

function openDeleteModal(id) {
    pendingDeleteId = id;
    document.getElementById("deleteModal").classList.add("active");
    document.body.style.overflow = "hidden";
}

function closeDeleteModal() {
    pendingDeleteId = null;
    document.getElementById("deleteModal").classList.remove("active");
    document.body.style.overflow = "";
}

async function confirmDelete() {
    if (!pendingDeleteId) return;

    const btn = document.getElementById("confirmDeleteBtn");
    btn.disabled = true;
    btn.textContent = "Deleting…";

    try {
        const res = await fetch(`${API}/records/${pendingDeleteId}`, { method: "DELETE" });
        const result = await res.json();

        closeDeleteModal();

        if (res.ok) {
            toast(result.message, "success");
            await loadDashboard();
        } else {
            toast(result.detail || "Unable to delete record.", "error");
        }
    } catch {
        closeDeleteModal();
        toast("Unable to connect to CloudDataGuard API.", "error");
    } finally {
        btn.disabled = false;
        btn.textContent = "Permanently Delete";
    }
}

function closeModalById(id) {
    if (id === "viewModal") closeViewModal();
    else if (id === "editModal") closeEditModal();
    else if (id === "deleteModal") closeDeleteModal();
}

function closeAllModals() {
    closeViewModal();
    closeEditModal();
    closeDeleteModal();
}


// ═════════════════════════════════════════════════════════════════════════
// 9. EXPORT (CSV / JSON)
// ═════════════════════════════════════════════════════════════════════════

async function fetchAllPages(buildUrl, listKey) {
    const items = [];
    let page = 1;
    let totalPages = 1;

    do {
        const res = await fetch(buildUrl(page));
        if (!res.ok) throw new Error("Export fetch failed");
        const data = await res.json();
        items.push(...(data[listKey] || []));
        totalPages = data.pages || 1;
        page += 1;
    } while (page <= totalPages);

    return items;
}

function toCsv(headers, rows) {
    const escapeCell = val => {
        const str = val == null ? "" : String(val);
        return `"${str.replace(/"/g, '""')}"`;
    };
    return [
        headers.map(escapeCell).join(","),
        ...rows.map(row => row.map(escapeCell).join(",")),
    ].join("\r\n");
}

function downloadFile(filename, content, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
}

async function exportRecords(format) {
    try {
        const records = await fetchAllPages(page => {
            const params = new URLSearchParams({ page, limit: 100 });
            if (currentSearch) params.set("search", currentSearch);
            if (currentCategory) params.set("category", currentCategory);
            return `${API}/records/?${params}`;
        }, "records");

        if (records.length === 0) {
            toast("No matching records to export.", "info");
            return;
        }

        if (format === "json") {
            downloadFile("clouddataguard-records.json", JSON.stringify(records, null, 2), "application/json");
        } else {
            const headers = ["ID", "Name", "Email", "Phone", "Category", "SHA-256 Hash", "Size (Bytes)", "Status", "Created At", "Data"];
            const rows = records.map(r => [
                r.id, r.name, r.email, r.phone, r.category,
                r.content_hash || "", r.size_bytes || 0, r.status, r.created_at || "", r.data,
            ]);
            downloadFile("clouddataguard-records.csv", toCsv(headers, rows), "text/csv;charset=utf-8");
        }
        toast(`Exported ${records.length} record(s) as ${format.toUpperCase()}.`, "success");
    } catch {
        toast("Unable to export records.", "error");
    }
}

async function exportAuditLogsCsv() {
    try {
        const logs = await fetchAllPages(
            page => `${API}/records/logs/duplicates?page=${page}&limit=100`,
            "logs"
        );
        if (logs.length === 0) {
            toast("No duplicate audit logs to export.", "info");
            return;
        }
        const headers = ["ID", "Email", "Phone", "Category", "SHA-256 Hash", "Duplicate Fields", "Bytes Saved", "Detected At"];
        const rows = logs.map(l => [
            l.id, l.email, l.phone, l.category || "",
            l.content_hash || "", (l.duplicate_fields || []).join("; "),
            l.bytes_saved || 0, l.detected_at || "",
        ]);
        downloadFile("clouddataguard-audit-logs.csv", toCsv(headers, rows), "text/csv;charset=utf-8");
        toast(`Exported ${logs.length} audit log(s) as CSV.`, "success");
    } catch {
        toast("Unable to export duplicate audit logs.", "error");
    }
}


// ═════════════════════════════════════════════════════════════════════════
// 10. VIVA & ACADEMIC EVALUATION TOOLS
// ═════════════════════════════════════════════════════════════════════════

function switchTab(tabId) {
    document.querySelectorAll(".tab-pane").forEach(el => el.classList.remove("active"));
    document.querySelectorAll(".tab-btn").forEach(el => el.classList.remove("active"));

    document.getElementById(tabId)?.classList.add("active");
    document.querySelector(`.tab-btn[data-tab="${tabId}"]`)?.classList.add("active");

    if (tabId === "tabIndexes") loadIndexes();
    if (tabId === "tabDuplicates") loadDuplicateLogs();
}

async function loadIndexes() {
    const container = document.getElementById("indexesContent");
    if (!container) return;

    try {
        const res = await fetch(`${API}/records/indexes`);
        if (!res.ok) throw new Error("Failed to fetch indexes");
        const data = await res.json();

        container.innerHTML = `
            <div class="index-group">
                <h4><code>records</code> Collection Indexes</h4>
                <div class="index-cards">
                    ${data.records_collection_indexes.map(idx => `
                        <div class="index-card">
                            <div class="index-name">${esc(idx.name)}</div>
                            <div class="index-keys">Key: <code>${esc(JSON.stringify(idx.key))}</code></div>
                            <div class="index-badge ${idx.unique ? 'unique' : 'standard'}">
                                ${idx.unique ? '★ UNIQUE CONSTRAINT' : 'STANDARD INDEX'}
                            </div>
                        </div>
                    `).join("")}
                </div>
            </div>
            <div class="index-group" style="margin-top:16px;">
                <h4><code>duplicate_logs</code> Collection Indexes</h4>
                <div class="index-cards">
                    ${data.duplicate_logs_indexes.map(idx => `
                        <div class="index-card">
                            <div class="index-name">${esc(idx.name)}</div>
                            <div class="index-keys">Key: <code>${esc(JSON.stringify(idx.key))}</code></div>
                            <div class="index-badge standard">STANDARD INDEX</div>
                        </div>
                    `).join("")}
                </div>
            </div>
        `;
    } catch {
        container.innerHTML = `<p class="empty">Unable to inspect indexes.</p>`;
    }
}

async function loadDuplicateLogs() {
    const tbody = document.getElementById("duplicateLogsBody");
    if (!tbody) return;

    try {
        const params = new URLSearchParams({
            page: currentDupPage,
            limit: DUP_LOGS_LIMIT,
        });
        const res = await fetch(`${API}/records/logs/duplicates?${params}`);
        if (!res.ok) throw new Error("Failed to fetch duplicate logs");
        const data = await res.json();

        if (data.logs.length === 0) {
            tbody.innerHTML = `<tr><td colspan="7" class="empty">No duplicate attempts recorded yet. Try submitting identical data!</td></tr>`;
            renderPagination("duplicateLogsPagination", 0, 1, 1, "logs");
            return;
        }

        const offset = (currentDupPage - 1) * DUP_LOGS_LIMIT;
        tbody.innerHTML = data.logs.map((log, i) => `
            <tr>
                <td>${offset + i + 1}</td>
                <td>${esc(log.email)}</td>
                <td>${esc(log.phone)}</td>
                <td><code class="hash-badge">${log.content_hash ? log.content_hash.substring(0, 8) + '…' : '—'}</code></td>
                <td><span class="dup-field-badge">${esc((log.duplicate_fields || []).join(", "))}</span></td>
                <td><span class="saved-badge">+${log.bytes_saved || 0} bytes</span></td>
                <td>${fmtDate(log.detected_at)}</td>
            </tr>
        `).join("");

        const pages = data.pages || Math.max(1, Math.ceil((data.total || 0) / DUP_LOGS_LIMIT));
        renderPagination("duplicateLogsPagination", data.total, data.page, pages, "logs");
    } catch {
        tbody.innerHTML = `<tr><td colspan="7" class="empty">Failed to load audit logs.</td></tr>`;
    }
}

function suggestExplainValue() {
    const field = document.getElementById("explainField").value;
    const input = document.getElementById("explainValue");
    if (!input) return;

    const fallbacks = {
        email: "alice@example.com",
        phone: "9876543210",
        category: "Student",
        name: "Alice Smith",
        content_hash: "ca455d6f99a39a68d68c08b17a2db495f219cb7159cb16a04d6347d8da2539f9",
    };

    input.value = (sampleRecord && sampleRecord[field]) ? sampleRecord[field] : (fallbacks[field] || "");
}

async function runExplain() {
    const field = document.getElementById("explainField").value;
    const value = document.getElementById("explainValue").value.trim();
    const resultBox = document.getElementById("explainResult");

    if (!value) {
        toast("Please enter a value to run explain() on.", "error");
        return;
    }

    resultBox.style.display = "block";
    resultBox.innerHTML = `<span class="spinner"></span> Running MongoDB .explain("executionStats")…`;

    try {
        const res = await fetch(`${API}/records/explain?field=${encodeURIComponent(field)}&value=${encodeURIComponent(value)}`);
        if (!res.ok) throw new Error("Explain query failed");
        const exp = await res.json();

        resultBox.innerHTML = `
            <div class="explain-summary ${exp.is_index_used ? 'opt-indexed' : 'opt-collscan'}">
                <div class="stage-tag ${exp.is_index_used ? 'stage-ixscan' : 'stage-collscan'}">
                    STAGE: ${esc(exp.execution_stage)}
                </div>
                <h4>${exp.is_index_used ? '⚡ Query Optimized via Index' : '⚠️ Unindexed Full Collection Scan'}</h4>
                <p>${esc(exp.summary)}</p>
            </div>
            <div class="explain-metrics-grid">
                <div class="exp-metric">
                    <span class="exp-label">Index Used</span>
                    <strong>${esc(exp.index_used)}</strong>
                </div>
                <div class="exp-metric">
                    <span class="exp-label">Execution Time</span>
                    <strong>${exp.execution_time_millis} ms</strong>
                </div>
                <div class="exp-metric">
                    <span class="exp-label">Keys Examined</span>
                    <strong>${exp.total_keys_examined}</strong>
                </div>
                <div class="exp-metric">
                    <span class="exp-label">Docs Examined</span>
                    <strong>${exp.total_docs_examined}</strong>
                </div>
                <div class="exp-metric">
                    <span class="exp-label">Docs Returned</span>
                    <strong>${exp.n_returned}</strong>
                </div>
            </div>
        `;
    } catch {
        resultBox.innerHTML = `<p class="delete-warning-note">Explain execution failed. Ensure backend is running.</p>`;
    }
}

function fillSampleData() {
    setInputMode("text");
    const demoCategories = ["Computer Science", "Cloud Architecture", "NoSQL Databases", "Cybersecurity", "Data Engineering"];
    const rand = Math.floor(Math.random() * 900) + 100;
    document.getElementById("name").value = `Student Candidate ${rand}`;
    document.getElementById("email").value = `candidate.${rand}@university.edu`;
    document.getElementById("phone").value = `9876543${rand}`;
    document.getElementById("category").value = demoCategories[rand % demoCategories.length];
    document.getElementById("data").value = `Confidential research paper abstract #${rand}: Distributed transactions and indexing in Intelligent NoSQL databases.`;
    ["name", "email", "phone", "category", "data"].forEach(id => {
        document.getElementById(id)?.classList.remove("input-error");
    });
    clearInlineMessage("createMessage");
    toast("Demo sample data filled into form!", "info");
}


// ═════════════════════════════════════════════════════════════════════════
// 11. NOTIFICATIONS & UTILITIES
// ═════════════════════════════════════════════════════════════════════════

function toast(message, type = "info") {
    const container = document.getElementById("toastContainer");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;

    const icon = type === "success" ? "✔" : type === "error" ? "🛡" : "ℹ";
    el.innerHTML = `<span>${icon}</span><span>${esc(message)}</span>`;

    container.appendChild(el);
    requestAnimationFrame(() => el.classList.add("show"));

    setTimeout(() => {
        el.classList.remove("show");
        setTimeout(() => el.remove(), 400);
    }, 4500);
}

function esc(value) {
    if (value == null) return "";
    return String(value)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

function fmtDate(dateStr) {
    if (!dateStr) return "—";
    const d = new Date(dateStr);
    return isNaN(d.getTime()) ? dateStr : d.toLocaleString();
}

function formatBytes(bytes) {
    if (bytes == null || isNaN(bytes) || bytes === 0) return "0 Bytes";
    const k = 1024;
    const sizes = ["Bytes", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + " " + sizes[i];
}

function extractError(result) {
    if (!result.detail) return "An error occurred.";
    if (Array.isArray(result.detail)) {
        return result.detail.map(e => {
            const field = Array.isArray(e.loc) ? e.loc.slice(1).join(".") : "";
            return field ? `${field}: ${e.msg}` : e.msg;
        }).join(", ");
    }
    return result.detail;
}
