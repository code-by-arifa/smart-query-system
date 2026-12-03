"""Protected role-aware API used by all dashboard views."""
# These handlers implement query workflows, authorization checks and dashboard data.
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Literal
import io

try:
    from fastapi import APIRouter, Depends, HTTPException  # pyright: ignore[reportMissingImports]
    from fastapi.responses import StreamingResponse  # pyright: ignore[reportMissingImports]
except ImportError:  # pragma: no cover
    class APIRouter:
        def __init__(self, *args, **kwargs):
            del args, kwargs

        def get(self, *args, **kwargs):
            del args, kwargs
            def decorator(func):
                return func
            return decorator

        def post(self, *args, **kwargs):
            del args, kwargs
            def decorator(func):
                return func
            return decorator

        def patch(self, *args, **kwargs):
            del args, kwargs
            def decorator(func):
                return func
            return decorator

        def delete(self, *args, **kwargs):
            del args, kwargs
            def decorator(func):
                return func
            return decorator

    def Depends(dependency=None):
        return dependency

    class HTTPException(Exception):
        def __init__(self, status_code: int, detail: str | None = None):
            self.status_code = status_code
            self.detail = detail

    class StreamingResponse:
        def __init__(self, content, media_type=None, headers=None):
            self.body_iterator = content
            self.media_type = media_type
            self.headers = headers or {}

try:
    from fpdf import FPDF  # pyright: ignore[reportMissingImports]
except ImportError:  # pragma: no cover
    class FPDF:
        def __init__(self):
            self._lines = []

        def add_page(self):
            pass

        def set_font(self, *args, **kwargs):
            del args, kwargs

        def cell(self, *args, **kwargs):
            if len(args) > 2:
                self._lines.append(str(args[2]))

        def ln(self, *args, **kwargs):
            del args, kwargs

        def multi_cell(self, *args, **kwargs):
            if len(args) > 2:
                self._lines.append(str(args[2]))

        def output(self):
            return ("\n".join(self._lines)).encode()

try:
    from pydantic import BaseModel, EmailStr  # pyright: ignore[reportMissingImports]
except ImportError:  # pragma: no cover
    class BaseModel:
        def model_dump(self, *_args, **_kwargs):
            return self.__dict__.copy()

    class EmailStr(str):
        pass

from .security import current_user

router = APIRouter(prefix="/api", tags=["dashboard"])
# Convert stored UTC timestamps to the university's local calendar date for reports.
LOCAL_TZ = ZoneInfo("Asia/Karachi")

def local_date(value):
    """Supabase stores UTC; return the calendar date in Pakistan time."""
    # A missing timestamp has no calendar date to compare in reports.
    if not value:
        return None
    # Accept both the ISO UTC suffix (Z) and explicit timezone offsets.
    moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    # Older records may have no timezone; interpret those timestamps as UTC.
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    # Convert to Pakistan time before extracting the date, so events near
    # midnight are assigned to the correct local reporting day.
    return moment.astimezone(LOCAL_TZ).date()

def pdf_safe(text):
    """The built-in PDF fonts are Latin-1 only; replace other characters with '?'."""
    # Built-in PDF fonts support Latin-1 only. Replace unsupported characters
    # so international text cannot cause PDF generation to fail.
    return str(text or "").encode("latin-1", "replace").decode("latin-1")

class Assignment(BaseModel): user_id: str
class StatusChange(BaseModel): status: Literal["Pending", "In Progress", "Resolved", "Escalated"]
class UserInput(BaseModel):
    name: str
    email: EmailStr
    role: Literal["Admin", "Instructor", "HOD", "Department"]
    dept_id: str | None = None
    is_active: bool = True
class ReassignInput(BaseModel):
    target: str
    comment: str


# These names are the routing departments defined by the application. Keeping
# the rule on the server prevents clients from assigning a role to a department
# that cannot receive that role's work.
FIXED_ROLE_DEPARTMENTS = {
    "Admin": "Admin",
    "HOD": "HOD",
    "Instructor": "Academic",
}
DEPARTMENT_STAFF_DEPARTMENTS = {"Finance", "Exam", "Registrar", "IT Support"}

def db():
    # Import lazily to avoid a circular import while main.py registers this router.
    from .main import supabase
    return supabase

def user_from_claims(claims=Depends(current_user)):
    # Resolve the token subject to an active database user on each protected request.
    result = db().table("users").select("*").eq("user_id", claims["sub"]).execute()
    if not result.data or not result.data[0].get("is_active", True): raise HTTPException(401, "User is not active")
    return result.data[0]

def allow(*roles):
    # Dependency factory for endpoints restricted to specific staff roles.
    def check(user=Depends(user_from_claims)):
        if user["role"] not in roles: raise HTTPException(403, "Permission denied")
        return user
    return check

def log(user_id, action): db().table("activity_log").insert({"user_id": user_id, "action": action}).execute()
def one(query_id):
    found = db().table("queries").select("*").eq("query_id", query_id).execute()
    if not found.data: raise HTTPException(404, "Query not found")
    return found.data[0]

def one_user(user_id):
    found = db().table("users").select("*").eq("user_id", user_id).execute()
    if not found.data:
        raise HTTPException(404, "User not found")
    return found.data[0]


def user_values(payload: UserInput):
    """Return validated staff data with the role's correct department set."""
    # Copy the validated request into a dictionary before enforcing the
    # application's role-to-department rules on the server.
    values = payload.model_dump()
    required_department = FIXED_ROLE_DEPARTMENTS.get(values["role"])

    if required_department:
        result = db().table("departments").select("dept_id").eq(
            "dept_name", required_department
        ).execute()
        if not result.data:
            raise HTTPException(
                500,
                f"Required department '{required_department}' is missing from the database",
            )
        values["dept_id"] = result.data[0]["dept_id"]
        return values

    if not values["dept_id"]:
        raise HTTPException(400, "A department is required for Department staff")

    result = db().table("departments").select("dept_name").eq(
        "dept_id", values["dept_id"]
    ).execute()
    if not result.data or result.data[0]["dept_name"] not in DEPARTMENT_STAFF_DEPARTMENTS:
        allowed = ", ".join(sorted(DEPARTMENT_STAFF_DEPARTMENTS))
        raise HTTPException(400, f"Department staff must belong to one of: {allowed}")
    return values

def can_view(row, user):
    # Central query visibility policy shared by list and detail endpoints.
    # Admin has global visibility across all departments and query states.
    if user["role"] == "Admin":
        return True
    # HODs need to retain visibility after routing a query to a department.
    if user["role"] == "HOD" and row.get("status") == "Reassigned by HOD":
        return True
    # Escalated work is visible to the role it was sent to.
    if row.get("status") == "Escalated" and row.get("escalated_to_role") == user["role"]:
        return True
    # Department staff and instructors can only see work assigned to their department.
    if user["role"] in ("Department", "Instructor"):
        return row.get("dept_id") == user.get("dept_id")
    return False
@router.get("/auth/profile")
def profile(user=Depends(user_from_claims)): return user

@router.get("/queries")
def queries(status: str | None = None, search: str | None = None, user=Depends(user_from_claims)):
    # Apply visibility first, then optional status and text filters.
    # Apply access control before searching so filters never reveal out-of-scope rows.
    rows = [q for q in db().table("queries").select("*").order("created_at", desc=True).execute().data if can_view(q, user)]
    if status: rows = [q for q in rows if q["status"] == status]
    if search:
        needle = search.lower(); rows = [q for q in rows if needle in q["subject"].lower() or needle in q["student_email"].lower()]
    return rows

@router.get("/query/{query_id}")
def query_detail(query_id: str, user=Depends(user_from_claims)):
    row = one(query_id)
    if not can_view(row, user): raise HTTPException(403, "Query is outside your scope")
    # Fetch the related records needed to display the query's full history.
    row["attachments"] = db().table("query_attachments").select("*").eq("query_id", query_id).execute().data
    row["classification_history"] = db().table("ai_classification_log").select("*").eq("query_id", query_id).execute().data
    row["reply_history"] = db().table("reply_history").select("*").eq("query_id", query_id).execute().data
    return row

@router.patch("/queries/{query_id}/status")
def change_status(query_id: str, payload: StatusChange, user=Depends(user_from_claims)):
    # Update status and audit the action after checking query visibility.
    row = one(query_id)
    if not can_view(row, user): raise HTTPException(403, "Query is outside your scope")
    update = {"status": payload.status, "updated_at": datetime.now(timezone.utc).isoformat()}
    # Keep a dedicated resolution timestamp for reports and resolved-today counts.
    if payload.status == "Resolved": update["resolved_at"] = datetime.now(timezone.utc).isoformat()
    db().table("queries").update(update).eq("query_id", query_id).execute(); log(user["user_id"], f"Set {query_id} to {payload.status}")
    return one(query_id)

@router.post("/queries/{query_id}/assign")
def assign(query_id: str, payload: Assignment, user=Depends(allow("Admin", "HOD", "Department"))):
    row = one(query_id)
    # A department operator cannot assign a query from another department.
    if user["role"] == "Department" and row.get("dept_id") != user.get("dept_id"): raise HTTPException(403, "Outside your department")
    # Confirm the chosen staff account belongs to the query's department.
    staff = db().table("users").select("*").eq("user_id", payload.user_id).execute()
    if not staff.data or staff.data[0].get("dept_id") != row.get("dept_id"): raise HTTPException(400, "Assignee must be in this department")
    db().table("queries").update({"assigned_to":payload.user_id, "status":"In Progress", "updated_at":datetime.now(timezone.utc).isoformat()}).eq("query_id", query_id).execute(); log(user["user_id"], f"Assigned {query_id}")
    return one(query_id)

@router.post("/queries/{query_id}/escalate")
def escalate(query_id: str, escalated_to_role: str = "HOD", user=Depends(user_from_claims)):
    if escalated_to_role not in ("HOD", "Admin"):
        raise HTTPException(400, "Invalid escalation target")
    row = one(query_id)
    # Check query visibility before allowing the user to change its routing.
    if not can_view(row, user):
        raise HTTPException(403, "Query is outside your scope")
    db().table("queries").update({
        "status": "Escalated",
        "escalated_to_role": escalated_to_role,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("query_id", query_id).execute()
    # Store an audit entry separately from the query's current status.
    db().table("escalation_record").insert({
        "query_id": query_id,
        "reason": f"Escalated by staff to {escalated_to_role}",
    }).execute()
    log(user["user_id"], f"Escalated {query_id} to {escalated_to_role}")
    return {"status": "Escalated", "escalated_to_role": escalated_to_role}

@router.post("/queries/{query_id}/return")
def return_to_staff(query_id: str, user=Depends(allow("Admin", "HOD"))):
    row = one(query_id)
    if not can_view(row, user):
        raise HTTPException(403, "Query is outside your scope")
    db().table("queries").update({"status":"In Progress", "updated_at":datetime.now(timezone.utc).isoformat()}).eq("query_id", query_id).execute(); log(user["user_id"], f"Returned {query_id}")
    return one(query_id)

@router.get("/dashboard/stats")
def stats(user=Depends(user_from_claims)):
    # Produce the dashboard counters from the signed-in user's visible queries.
    # Reuse this filtered collection for every statistic to keep the counts
    # consistent with the user's query-list permissions.
    rows = [q for q in db().table("queries").select("*").execute().data if can_view(q, user)]
    today = datetime.now(LOCAL_TZ).date()
    return {
        "total": len(rows),
        "pending": sum(q["status"] == "Pending" for q in rows),
        "in_progress": sum(q["status"] == "In Progress" for q in rows),
        "escalated": sum(q["status"] == "Escalated" for q in rows),
        "reassigned": sum(q["status"] == "Reassigned by HOD" for q in rows),
        "resolved_today": sum(q["status"] == "Resolved" and local_date(q.get("resolved_at")) == today for q in rows),
    }

@router.get("/analytics")
def analytics(_user=Depends(allow("Admin", "HOD"))):
    # Aggregate all queries by category and status for authorized analytics viewers.
    if not _user:
        raise HTTPException(401, "User is not active")
    categories, statuses = {}, {}
    # Build frequency tables for query category and status; uncategorized
    # queries are grouped under the label "Unclassified".
        # Show only HOD-reassigned queries that are visible to the current user.
        # Optionally narrow visible escalations to the role receiving them.
    for q in db().table("queries").select("*").execute().data:
        categories[q.get("category") or "Unclassified"] = categories.get(q.get("category") or "Unclassified", 0) + 1; statuses[q["status"]] = statuses.get(q["status"], 0) + 1
    return {"by_category":categories, "by_status":statuses}

@router.get("/reassigned")
def reassigned(user=Depends(user_from_claims)):
    rows = [q for q in db().table("queries").select("*").execute().data
            if q.get("status") == "Reassigned by HOD" and can_view(q, user)]
    return rows

@router.get("/escalations")
def escalations(target: str | None = None, user=Depends(user_from_claims)):
    rows = [q for q in db().table("queries").select("*").eq("status", "Escalated").execute().data if can_view(q, user)]
    if target:
        rows = [q for q in rows if q.get("escalated_to_role") == target]
    return rows

@router.get("/users")
def users(_user=Depends(allow("Admin"))):
    if not _user:
        raise HTTPException(401, "User is not active")
    return db().table("users").select("*").execute().data

@router.post("/users")
def add_user(payload: UserInput, user=Depends(allow("Admin"))):
    item = db().table("users").insert(user_values(payload)).execute().data[0]; log(user["user_id"], f"Created user {payload.email}"); return item
@router.patch("/users/{user_id}")
def edit_user(user_id: str, payload: UserInput, user=Depends(allow("Admin"))):
    item = db().table("users").update(user_values(payload)).eq("user_id", user_id).execute().data[0]; log(user["user_id"], f"Updated user {user_id}"); return item
@router.post("/users/{user_id}/activate")
def activate_user(user_id: str, user=Depends(allow("Admin"))):
    db().table("users").update({"is_active": True}).eq("user_id", user_id).execute()
    log(user["user_id"], f"Activated user {user_id}")
    return {"status": "activated"}

@router.post("/users/{user_id}/deactivate")
def deactivate_user(user_id: str, user=Depends(allow("Admin"))):
    target = one_user(user_id)
    if target["role"] == "Admin":
        raise HTTPException(400, "Admin accounts cannot be deactivated.")
    db().table("users").update({"is_active": False}).eq("user_id", user_id).execute()
    log(user["user_id"], f"Deactivated user {user_id}")
    return {"status": "deactivated"}

@router.delete("/users/{user_id}")
def delete_user(user_id: str, user=Depends(allow("Admin"))):
    target = one_user(user_id)
    if target["role"] == "Admin":
        raise HTTPException(400, "Admin accounts cannot be deleted.")
    db().table("users").delete().eq("user_id", user_id).execute()
    log(user["user_id"], f"Deleted user {user_id}")
    return {"status": "deleted"}

class RoleAssignment(BaseModel):
    assigned_role: Literal["Department", "Instructor", "HOD", "Admin"]

class DeptAssignment(BaseModel):
    dept_id: str

@router.patch("/queries/{query_id}/assign-role")
def reassign_role(query_id: str, payload: RoleAssignment, user=Depends(allow("Admin"))):
    one(query_id)
    db().table("queries").update({"assigned_role": payload.assigned_role}).eq("query_id", query_id).execute()
    log(user["user_id"], f"Reassigned {query_id} to {payload.assigned_role}")
    return one(query_id)

@router.patch("/queries/{query_id}/assign-department")
def reroute_query(query_id: str, payload: DeptAssignment, user=Depends(allow("Admin"))):
    one(query_id)
    db().table("queries").update({
        "dept_id": payload.dept_id,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).eq("query_id", query_id).execute()
    log(user["user_id"], f"Rerouted {query_id} to department {payload.dept_id}")
    return one(query_id)

@router.get("/departments")
def list_departments(user=Depends(user_from_claims)):
    return db().table("departments").select("*").execute().data

@router.get("/reports/daily")
def daily_report(user=Depends(allow("Admin", "HOD"))):
    # Build a downloadable PDF containing queries created during today's local date.
    today = datetime.now(LOCAL_TZ).date()
    rows = [q for q in db().table("queries").select("*").execute().data
            if local_date(q.get("created_at")) == today]

        # Generate the PDF in memory instead of writing a temporary file.
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, f"Daily Queries Report - {today.isoformat()}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.ln(4)
    for q in rows:
        # Use a compact summary line and sanitize it for the PDF's font encoding.
        line = (f"{(q.get('subject') or '')[:50]} | {q.get('student_email') or ''} | "
                f"{q.get('category') or 'N/A'} | {q.get('status')}")
        pdf.multi_cell(0, 7, pdf_safe(line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.cell(0, 10, f"Total queries today: {len(rows)}", new_x="LMARGIN", new_y="NEXT")

    # Wrap the generated PDF bytes in a stream for the HTTP file response.
    buf = io.BytesIO(bytes(pdf.output()))
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="daily_report_{today.isoformat()}.pdf"'},
    )


@router.post("/queries/{query_id}/reassign")
def reassign_by_hod(query_id: str, payload: ReassignInput, user=Depends(allow("HOD"))):
    # HOD forwards a query to a department or Admin and records the reason/comment.
    row = one(query_id)
    if not can_view(row, user):
        raise HTTPException(403, "Query is outside your scope")
    if not payload.comment.strip():
        raise HTTPException(400, "A comment is required")
    # ADMIN is a special destination; any other target must match a real
    # department ID before it can be saved on the query.
    if payload.target != "ADMIN":
        valid = {d["dept_id"] for d in db().table("departments").select("dept_id").execute().data}
        if payload.target not in valid:
            raise HTTPException(400, "Unknown department")
    # Mark the new workflow state, clear any escalation recipient, and store
    # the HOD's comment alongside the chosen destination.
    update = {
        "status": "Reassigned by HOD",
        "escalated_to_role": None,
        "hod_comment": payload.comment,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "dept_id": None if payload.target == "ADMIN" else payload.target,
    }
    db().table("queries").update(update).eq("query_id", query_id).execute()
    log(user["user_id"], f"Reassigned {query_id} to {payload.target}")
    return one(query_id)
