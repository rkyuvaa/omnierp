"""
Additive FastAPI Router for the HRMS Leave & Attendance Regularization Assistant.
Mounted at /api/hr/leave-assistant.
"""
import calendar
from datetime import date
import uuid
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth import get_allowed_employee_ids, get_hr_access_context, HRAccessContext
from app.database import get_db
from app.hr_models import HREmployee, HRLeaveType
from app.leave_assistant_models import (
    HRLeaveAssistantAudit,
    HRLeaveAssistantMessage,
    HRLeaveAssistantSession,
    HRLeavePolicyDocument,
    HRRegularizationNudge,
)
from app.routers.hr_config import get_hr_config, set_hr_config
from app.services.leave_assistant_service import (
    confirm_and_submit,
    get_assistant_config,
    handle_chat,
)
from app.services.leave_rules_engine import preview_leave
from app.services.policy_rag import (
    activate_policy,
    extract_text_from_pdf,
    ingest_policy,
)
from app.services.regularization_service import (
    run_10day_absent_scan,
    run_month_end_payroll_pipeline,
)

router = APIRouter()


class ChatRequest(BaseModel):
    session_id: Optional[str] = None
    message: str


class PreviewRequest(BaseModel):
    leave_type_code: str
    from_date: date
    to_date: date
    is_half_day: bool = False
    half_day_session: Optional[str] = "morning"


class ConfirmRequest(BaseModel):
    action: str  # confirm_leave | confirm_onduty | flag_biometric | cancel
    idempotency_key: str
    preview_audit_id: Optional[int] = None
    session_id: Optional[str] = None
    reason: Optional[str] = None
    onduty_date: Optional[date] = None
    from_time: str = "09:00"
    to_time: str = "18:00"
    work_location: Optional[str] = None
    nudge_id: Optional[int] = None


class AdminSettingsPayload(BaseModel):
    leave_assistant_enabled: Optional[bool] = None
    leave_assistant_preview_enabled: Optional[bool] = None
    leave_assistant_submit_enabled: Optional[bool] = None
    leave_assistant_pilot_employee_ids: Optional[List[int]] = None
    leave_assistant_instructions: Optional[str] = None
    ten_day_regularization_enabled: Optional[bool] = None
    regularization_scan_days: Optional[List[str]] = None
    auto_month_end_draft_payroll: Optional[bool] = None
    hr_payroll_report_emails: Optional[str] = None
    hr_contact_email: Optional[str] = None
    hr_contact_note: Optional[str] = None
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    gemini_api_key: Optional[str] = None
    llm_api_key: Optional[str] = None
    llm_base_url: Optional[str] = None


class SandboxPromptRequest(BaseModel):
    message: str


class MonthEndTriggerRequest(BaseModel):
    month: Optional[int] = None
    year: Optional[int] = None
    send_hr_email: bool = True


def _require_hr_admin(ctx: HRAccessContext):
    if not ctx.is_hr_admin:
        raise HTTPException(status_code=403, detail="HR Admin access required.")


@router.get("/config")
def assistant_config(
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    cfg = get_assistant_config(db, ctx)
    leave_types = (
        db.query(HRLeaveType)
        .filter(HRLeaveType.is_active == True, HRLeaveType.code != "PERM")
        .all()
    )
    cfg["leave_types"] = [
        {"id": lt.id, "code": lt.code, "name": lt.name, "is_paid": lt.is_paid}
        for lt in leave_types
    ]
    return cfg


@router.post("/chat")
def assistant_chat(
    data: ChatRequest,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    res = handle_chat(db, ctx, data.session_id, data.message, is_sandbox=False)
    if res.get("denied"):
        raise HTTPException(status_code=403, detail=res["detail"])
    return res


@router.post("/preview")
def assistant_preview(
    data: PreviewRequest,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    if not ctx.can_create:
        raise HTTPException(status_code=403, detail="You do not have create permission for Leave Assistant.")
    if not ctx.employee:
        raise HTTPException(status_code=400, detail="Current user is not linked to an Employee record.")

    cfg = get_assistant_config(db, ctx)
    if not cfg["preview_enabled"]:
        raise HTTPException(status_code=403, detail="Leave preview via assistant is disabled by HR.")

    code = data.leave_type_code.upper().strip()
    lt = db.query(HRLeaveType).filter(HRLeaveType.code == code, HRLeaveType.is_active == True).first()
    if not lt:
        raise HTTPException(status_code=404, detail=f"Leave type '{code}' not found.")

    prev = preview_leave(
        db=db,
        employee_id=ctx.employee.id,
        leave_type_id=lt.id,
        from_date=data.from_date,
        to_date=data.to_date,
        is_half_day=data.is_half_day,
        half_day_session=data.half_day_session,
    )
    audit = HRLeaveAssistantAudit(
        employee_id=ctx.employee.id,
        user_id=ctx.user.id,
        action_type="preview",
        request_payload=data.model_dump(mode="json"),
        preview_result=prev,
        confirmation_status="pending" if prev.get("eligible") else "not_eligible",
    )
    db.add(audit)
    db.commit()
    db.refresh(audit)

    return {
        "preview_audit_id": audit.id,
        "idempotency_key": str(uuid.uuid4()),
        "can_submit": bool(cfg["submit_enabled"] and prev.get("eligible")),
        "preview": prev,
    }


@router.post("/confirm")
def assistant_confirm(
    data: ConfirmRequest,
    background_tasks: BackgroundTasks,
    request: Request,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    origin = request.headers.get("origin") or ""
    try:
        return confirm_and_submit(
            db=db,
            ctx=ctx,
            action=data.action,
            idempotency_key=data.idempotency_key,
            preview_audit_id=data.preview_audit_id,
            session_id=data.session_id,
            reason=data.reason,
            onduty_date=data.onduty_date,
            from_time=data.from_time,
            to_time=data.to_time,
            work_location=data.work_location,
            nudge_id=data.nudge_id,
            background_tasks=background_tasks,
            origin=origin,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/regularizations")
def list_regularizations(
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    if not ctx.can_read:
        raise HTTPException(status_code=403, detail="Read permission required.")
    allowed_ids = get_allowed_employee_ids(ctx, db)
    q = db.query(HRRegularizationNudge).filter(HRRegularizationNudge.status == "pending")
    if allowed_ids is not None:
        if not allowed_ids:
            return []
        q = q.filter(HRRegularizationNudge.employee_id.in_(allowed_ids))
    nudges = q.order_by(HRRegularizationNudge.created_at.desc()).limit(50).all()

    emp_map = {}
    if nudges:
        eids = {n.employee_id for n in nudges}
        emps = db.query(HREmployee).filter(HREmployee.id.in_(eids)).all()
        emp_map = {e.id: e.name for e in emps}

    return [
        {
            "id": n.id,
            "employee_id": n.employee_id,
            "employee_name": emp_map.get(n.employee_id, "Employee"),
            "is_own": bool(ctx.employee and n.employee_id == ctx.employee.id),
            "period_key": n.period_key,
            "absent_dates": n.absent_dates or [],
            "suggested_balances": n.suggested_balances or {},
            "status": n.status,
            "session_id": n.session_id,
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in nudges
    ]


@router.get("/sessions")
def list_sessions(
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    if not ctx.can_read:
        raise HTTPException(status_code=403, detail="Read permission required.")
    sessions = (
        db.query(HRLeaveAssistantSession)
        .filter(HRLeaveAssistantSession.user_id == ctx.user.id)
        .order_by(HRLeaveAssistantSession.updated_at.desc())
        .limit(30)
        .all()
    )
    return [
        {
            "id": s.id,
            "title": s.title,
            "session_type": s.session_type,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "updated_at": s.updated_at.isoformat() if s.updated_at else None,
        }
        for s in sessions
    ]


@router.get("/sessions/{session_id}")
def get_session_messages(
    session_id: str,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    sess = db.query(HRLeaveAssistantSession).filter(HRLeaveAssistantSession.id == session_id).first()
    if not sess:
        raise HTTPException(status_code=404, detail="Session not found.")
    if sess.user_id != ctx.user.id and not ctx.is_hr_admin:
        raise HTTPException(status_code=403, detail="Access denied.")
    msgs = (
        db.query(HRLeaveAssistantMessage)
        .filter(HRLeaveAssistantMessage.session_id == session_id)
        .order_by(HRLeaveAssistantMessage.created_at)
        .all()
    )
    return {
        "id": sess.id,
        "title": sess.title,
        "session_type": sess.session_type,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "structured_payload": m.structured_payload,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
    }


# ── HR Admin Policy, Settings, Sandbox & Audit Routes ─────────────────────────
@router.get("/policies")
def list_policies(
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    docs = (
        db.query(HRLeavePolicyDocument)
        .order_by(HRLeavePolicyDocument.created_at.desc())
        .all()
    )
    return [
        {
            "id": d.id,
            "title": d.title,
            "version": d.version,
            "effective_date": str(d.effective_date),
            "is_active": d.is_active,
            "source_filename": d.source_filename,
            "chunk_count": len(d.chunks),
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d in docs
    ]


@router.post("/policies")
async def upload_policy(
    title: str = Form(...),
    version: str = Form(...),
    effective_date: date = Form(...),
    activate: bool = Form(True),
    raw_text: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    content = (raw_text or "").strip()
    filename = None
    if file is not None:
        filename = file.filename
        data = await file.read()
        if filename and filename.lower().endswith(".pdf"):
            content = extract_text_from_pdf(data)
        else:
            content = data.decode("utf-8", errors="ignore")

    if not content:
        raise HTTPException(status_code=400, detail="Provide policy text or upload a non-empty PDF/Markdown file.")

    doc = ingest_policy(
        db=db,
        title=title,
        version=version,
        effective_date=effective_date,
        raw_content=content,
        source_filename=filename,
        created_by_user_id=ctx.user.id,
        activate=activate,
    )
    return {
        "id": doc.id,
        "title": doc.title,
        "version": doc.version,
        "is_active": doc.is_active,
        "chunk_count": len(doc.chunks),
    }


@router.post("/policies/{policy_id}/activate")
def activate_policy_version(
    policy_id: int,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    doc = activate_policy(db, policy_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Policy not found.")
    return {"id": doc.id, "title": doc.title, "version": doc.version, "is_active": doc.is_active}


@router.get("/settings")
def get_admin_settings(
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    return {
        "leave_assistant_enabled": get_hr_config(db, "leave_assistant_enabled", True),
        "leave_assistant_preview_enabled": get_hr_config(db, "leave_assistant_preview_enabled", True),
        "leave_assistant_submit_enabled": get_hr_config(db, "leave_assistant_submit_enabled", False),
        "leave_assistant_pilot_employee_ids": get_hr_config(db, "leave_assistant_pilot_employee_ids", []),
        "leave_assistant_instructions": get_hr_config(db, "leave_assistant_instructions", ""),
        "ten_day_regularization_enabled": get_hr_config(db, "ten_day_regularization_enabled", False),
        "regularization_scan_days": get_hr_config(db, "regularization_scan_days", ["10", "20", "EOM-2"]),
        "auto_month_end_draft_payroll": get_hr_config(db, "auto_month_end_draft_payroll", False),
        "hr_payroll_report_emails": get_hr_config(db, "hr_payroll_report_emails", ""),
        "hr_contact_email": get_hr_config(db, "hr_contact_email", "hr@company.com"),
        "hr_contact_note": get_hr_config(
            db,
            "hr_contact_note",
            "For policy exceptions, attendance corrections, or urgent help, please contact HR.",
        ),
        "llm_provider": get_hr_config(db, "llm_provider", "gemini"),
        "llm_model": get_hr_config(db, "llm_model", "gemini-2.5-flash"),
        "llm_base_url": get_hr_config(db, "llm_base_url", ""),
        "has_gemini_api_key": bool(get_hr_config(db, "gemini_api_key", "")),
        "has_llm_api_key": bool(get_hr_config(db, "llm_api_key", "")),
    }


@router.post("/settings")
def save_admin_settings(
    payload: AdminSettingsPayload,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    data = payload.model_dump(exclude_none=True)
    for secret_key in ("gemini_api_key", "llm_api_key"):
        if secret_key in data and not str(data[secret_key]).strip():
            data.pop(secret_key)
    for k, v in data.items():
        set_hr_config(db, k, v)
    return {"message": "Leave Assistant settings saved."}


@router.post("/admin/test-prompt")
def test_prompt_sandbox(
    data: SandboxPromptRequest,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    return handle_chat(db, ctx, session_id=None, user_message=data.message, is_sandbox=True)


@router.get("/audit")
def get_audit_logs(
    action_type: Optional[str] = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    q = db.query(HRLeaveAssistantAudit)
    if action_type:
        q = q.filter(HRLeaveAssistantAudit.action_type == action_type)
    rows = q.order_by(HRLeaveAssistantAudit.created_at.desc()).limit(min(limit, 200)).all()
    return [
        {
            "id": r.id,
            "employee_id": r.employee_id,
            "user_id": r.user_id,
            "action_type": r.action_type,
            "policy_version": r.policy_version,
            "policy_sections": r.policy_sections,
            "confirmation_status": r.confirmation_status,
            "leave_request_id": r.leave_request_id,
            "onduty_request_id": r.onduty_request_id,
            "error_detail": r.error_detail,
            "request_payload": r.request_payload,
            "preview_result": r.preview_result,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.post("/regularizations/run-scan")
def trigger_10day_scan(
    as_of: Optional[date] = None,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    return run_10day_absent_scan(db, as_of_date=as_of)


@router.post("/month-end/run-draft-payroll")
def trigger_month_end_pipeline(
    data: MonthEndTriggerRequest,
    db: Session = Depends(get_db),
    ctx: HRAccessContext = Depends(get_hr_access_context),
):
    _require_hr_admin(ctx)
    today = date.today()
    m = data.month or today.month
    y = data.year or today.year
    return run_month_end_payroll_pipeline(
        db=db,
        month=m,
        year=y,
        triggered_by_user=ctx.user,
        send_hr_email=data.send_hr_email,
    )
