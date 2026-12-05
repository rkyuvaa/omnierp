"""
Leave & Attendance Regularization Assistant Orchestrator.
Enforces strict Read + Create-only AI boundaries, native Omni ERP RBAC scopes
(own / team / branch / all), explicit preview-before-confirm, idempotency, and audit logging.
"""
import calendar
from datetime import date, datetime, time, timedelta
import uuid
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.auth import HRAccessContext, get_allowed_employee_ids
from app.hr_models import (
    HREmployee,
    HRLeaveBalance,
    HRLeaveRequest,
    HRLeaveType,
    HRNotification,
    HROnDutyRequest,
)
from app.leave_assistant_models import (
    HRLeaveAssistantAudit,
    HRLeaveAssistantMessage,
    HRLeaveAssistantSession,
    HRRegularizationNudge,
)
from app.models import User
from app.routers.hr_config import get_hr_config
from app.services.leave_rules_engine import preview_leave
from app.services.llm_provider import LLMUnavailableError, run_tool_chat
from app.services.policy_rag import search_active_policy
from app.services.regularization_service import (
    get_month_end_readiness,
    get_unregularized_absents,
)


def _bool_cfg(db: Session, key: str, default: bool) -> bool:
    val = get_hr_config(db, key, default)
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "on")
    return bool(val)


def get_assistant_config(db: Session, ctx: HRAccessContext) -> Dict[str, Any]:
    pilot_ids = get_hr_config(db, "leave_assistant_pilot_employee_ids", []) or []
    enabled = _bool_cfg(db, "leave_assistant_enabled", True)
    preview_enabled = _bool_cfg(db, "leave_assistant_preview_enabled", True)
    submit_enabled = _bool_cfg(db, "leave_assistant_submit_enabled", False)

    in_pilot = True
    if isinstance(pilot_ids, list) and len(pilot_ids) > 0 and not ctx.is_hr_admin:
        emp_id = ctx.employee.id if ctx.employee else None
        in_pilot = emp_id in pilot_ids

    open_nudges = 0
    if ctx.employee:
        open_nudges = (
            db.query(HRRegularizationNudge)
            .filter(
                HRRegularizationNudge.employee_id == ctx.employee.id,
                HRRegularizationNudge.status == "pending",
            )
            .count()
        )

    return {
        "enabled": enabled and in_pilot,
        "preview_enabled": preview_enabled and in_pilot,
        "submit_enabled": submit_enabled and in_pilot,
        "can_read": ctx.can_read,
        "can_create": ctx.can_create,
        "can_edit_ai": False,
        "scope": ctx.scope,
        "is_hr_admin": ctx.is_hr_admin,
        "employee_id": ctx.employee.id if ctx.employee else None,
        "employee_name": ctx.employee.name if ctx.employee else ctx.user.name,
        "open_nudges_count": open_nudges,
        "hr_contact_email": get_hr_config(db, "hr_contact_email", "hr@company.com"),
        "hr_contact_note": get_hr_config(
            db,
            "hr_contact_note",
            "For policy exceptions, attendance corrections, or urgent help, please contact HR.",
        ),
    }


def _next_leave_ref(db: Session) -> str:
    count = db.query(HRLeaveRequest).count() + 1
    return f"LV{str(count).zfill(5)}"


def _next_od_ref(db: Session) -> str:
    count = db.query(HROnDutyRequest).count() + 1
    return f"OD{str(count).zfill(5)}"


def _build_system_prompt(db: Session, ctx: HRAccessContext, cfg: Dict[str, Any]) -> str:
    custom_instructions = get_hr_config(db, "leave_assistant_instructions", "") or ""
    today_str = str(date.today())
    first_name = (cfg["employee_name"] or "Employee").split()[0]

    prompt = f"""You are the Omni ERP Leave & Attendance Regularization Assistant.
Today's date is {today_str}.
Authenticated user: {first_name} (Role Scope: {ctx.scope}, can_create={cfg['can_create']}).

STRICT RULES:
1. You can ONLY READ scoped HR data and PREVIEW new leave requests. You CANNOT edit, delete, approve, reject, revoke, or finalize payroll. If asked to edit/approve/delete, politely explain that edits/approvals must be done in the HRMS UI.
2. NEVER invent leave balances, LOP counts, sandwich rules, or approval outcomes. Always call the provided tools for numbers and policy passages.
3. When answering policy questions, call `search_leave_policy` and cite the active policy title, version, and section reference. If policy is missing or unclear, direct the user to HR ({cfg['hr_contact_email']}).
4. When the user wants to apply leave:
   - If dates or leave type (e.g., CL, SL, PL) are missing, ask a concise clarifying question.
   - Once known, call `preview_leave_request` (if preview_enabled={cfg['preview_enabled']} and can_create={cfg['can_create']}).
   - Explain the preview clearly (days deducted, holidays/weekly offs, any sandwich-rule effect, any expected LOP, and approver name) and tell the user to use the Confirm & Submit button on the preview card.
5. Keep responses concise, friendly, and in clear English. Never expose sensitive salary or personal ID numbers.
"""
    if custom_instructions.strip():
        prompt += f"\nHR CUSTOM PLAYBOOK INSTRUCTIONS:\n{custom_instructions.strip()}\n"
    return prompt


def handle_chat(
    db: Session,
    ctx: HRAccessContext,
    session_id: Optional[str],
    user_message: str,
    is_sandbox: bool = False,
) -> Dict[str, Any]:
    cfg = get_assistant_config(db, ctx)
    if not ctx.can_read and not is_sandbox:
        db.add(
            HRLeaveAssistantAudit(
                user_id=ctx.user.id,
                employee_id=ctx.employee.id if ctx.employee else None,
                action_type="rbac_denied",
                request_payload={"message": user_message[:200]},
                error_detail="User lacks read permission for Leave Assistant.",
            )
        )
        db.commit()
        return {"denied": True, "detail": "You do not have permission to use Leave Assistant."}

    if not cfg["enabled"] and not is_sandbox:
        return {
            "session_id": session_id,
            "reply": f"Leave Assistant is currently disabled. {cfg['hr_contact_note']} ({cfg['hr_contact_email']})",
            "cards": [],
            "citations": [],
        }

    # Ensure session exists (skip persistence in sandbox mode)
    history: List[Dict[str, str]] = []
    if not is_sandbox:
        if not session_id:
            session_id = str(uuid.uuid4())
            db.add(
                HRLeaveAssistantSession(
                    id=session_id,
                    employee_id=ctx.employee.id if ctx.employee else None,
                    user_id=ctx.user.id,
                    session_type="chat",
                    title=user_message[:60] or "Leave Chat",
                )
            )
            db.flush()
        else:
            sess = db.query(HRLeaveAssistantSession).filter(HRLeaveAssistantSession.id == session_id).first()
            if not sess or (sess.user_id != ctx.user.id and not ctx.is_hr_admin):
                session_id = str(uuid.uuid4())
                db.add(
                    HRLeaveAssistantSession(
                        id=session_id,
                        employee_id=ctx.employee.id if ctx.employee else None,
                        user_id=ctx.user.id,
                        session_type="chat",
                        title=user_message[:60] or "Leave Chat",
                    )
                )
                db.flush()
            else:
                past = (
                    db.query(HRLeaveAssistantMessage)
                    .filter(HRLeaveAssistantMessage.session_id == session_id)
                    .order_by(HRLeaveAssistantMessage.created_at)
                    .all()
                )
                history = [{"role": m.role, "content": m.content} for m in past]

    allowed_ids = get_allowed_employee_ids(ctx, db)
    captured_cards: List[Dict[str, Any]] = []
    captured_citations: List[Dict[str, Any]] = []
    policy_version_used: Optional[str] = None
    policy_sections_used: List[str] = []

    def _resolve_target_emp(target_emp_id: Optional[int]) -> Optional[int]:
        if target_emp_id is None:
            return ctx.employee.id if ctx.employee else None
        if allowed_ids is not None and target_emp_id not in allowed_ids:
            return -1  # Denied sentinel
        return target_emp_id

    def tool_executor(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal policy_version_used
        if name == "get_leave_balances":
            tid = _resolve_target_emp(args.get("employee_id"))
            if tid == -1 or tid is None:
                return {"error": "Access denied or employee record not linked."}
            year = int(args.get("year") or date.today().year)
            bals = (
                db.query(HRLeaveBalance)
                .join(HRLeaveType, HRLeaveBalance.leave_type_id == HRLeaveType.id)
                .filter(HRLeaveBalance.employee_id == tid, HRLeaveBalance.year == year)
                .all()
            )
            return {
                "employee_id": tid,
                "year": year,
                "balances": [
                    {
                        "code": b.leave_type.code,
                        "name": b.leave_type.name,
                        "allocated": b.allocated_days,
                        "used": b.used_days,
                        "remaining": max(0.0, (b.allocated_days or 0) - (b.used_days or 0)),
                        "monthly_limit": b.monthly_limit or 0,
                    }
                    for b in bals
                    if b.leave_type and b.leave_type.is_active
                ],
            }

        if name == "get_leave_requests":
            tid = _resolve_target_emp(args.get("employee_id"))
            if tid == -1 or tid is None:
                return {"error": "Access denied or employee record not linked."}
            q = db.query(HRLeaveRequest).filter(HRLeaveRequest.employee_id == tid)
            if args.get("status"):
                q = q.filter(HRLeaveRequest.status == args["status"])
            reqs = q.order_by(HRLeaveRequest.created_at.desc()).limit(10).all()
            return {
                "requests": [
                    {
                        "id": r.id,
                        "reference": r.reference,
                        "leave_type": r.leave_type.code if r.leave_type else None,
                        "from_date": str(r.from_date),
                        "to_date": str(r.to_date),
                        "total_days": r.total_days,
                        "status": r.status,
                    }
                    for r in reqs
                ]
            }

        if name == "get_unregularized_absents":
            tid = _resolve_target_emp(args.get("employee_id"))
            if tid == -1 or tid is None:
                return {"error": "Access denied or employee record not linked."}
            today = date.today()
            m = int(args.get("month") or today.month)
            y = int(args.get("year") or today.year)
            _, last_d = calendar.monthrange(y, m)
            dates = get_unregularized_absents(db, tid, date(y, m, 1), min(today, date(y, m, last_d)))
            return {"employee_id": tid, "month": m, "year": y, "unregularized_absent_dates": dates}

        if name == "search_leave_policy":
            res = search_active_policy(db, str(args.get("query") or ""), top_k=4)
            if res.get("has_active_policy") and res.get("policy"):
                policy_version_used = res["policy"]["version"]
                for p in res.get("passages", []):
                    policy_sections_used.append(p["section_ref"])
                    captured_citations.append({
                        "title": res["policy"]["title"],
                        "version": res["policy"]["version"],
                        "effective_date": res["policy"]["effective_date"],
                        "section_ref": p["section_ref"],
                        "heading": p["heading"],
                    })
            return res

        if name == "preview_leave_request":
            if not cfg["can_create"] or not cfg["preview_enabled"]:
                return {"error": "Leave preview/creation is currently disabled for your account."}
            if not ctx.employee:
                return {"error": "No employee profile linked to your login."}
            code = str(args.get("leave_type_code") or "").upper().strip()
            lt = db.query(HRLeaveType).filter(HRLeaveType.code == code, HRLeaveType.is_active == True).first()
            if not lt:
                return {"error": f"Leave type '{code}' not found. Valid codes include CL, SL, PL, LOP."}
            try:
                f_date = date.fromisoformat(str(args.get("from_date")))
                t_date = date.fromisoformat(str(args.get("to_date") or args.get("from_date")))
            except ValueError:
                return {"error": "Invalid date format. Please use YYYY-MM-DD."}

            prev = preview_leave(
                db=db,
                employee_id=ctx.employee.id,
                leave_type_id=lt.id,
                from_date=f_date,
                to_date=t_date,
                is_half_day=bool(args.get("is_half_day", False)),
                half_day_session=args.get("half_day_session") or "morning",
            )
            if not is_sandbox:
                idem_key = str(uuid.uuid4())
                audit = HRLeaveAssistantAudit(
                    session_id=session_id,
                    employee_id=ctx.employee.id,
                    user_id=ctx.user.id,
                    action_type="preview",
                    request_payload=args,
                    preview_result=prev,
                    policy_version=policy_version_used,
                    policy_sections=list(dict.fromkeys(policy_sections_used)),
                    confirmation_status="pending" if prev.get("eligible") else "not_eligible",
                    idempotency_key=None,
                )
                db.add(audit)
                db.flush()
                captured_cards.append({
                    "type": "preview_card",
                    "preview_audit_id": audit.id,
                    "idempotency_key": idem_key,
                    "can_submit": bool(cfg["submit_enabled"] and prev.get("eligible")),
                    "preview": prev,
                })
            else:
                captured_cards.append({
                    "type": "preview_card",
                    "preview_audit_id": None,
                    "idempotency_key": None,
                    "can_submit": False,
                    "preview": prev,
                })
            return prev

        if name == "get_month_end_readiness":
            if not ctx.is_hr_admin and ctx.scope != "all":
                return {"error": "Access denied. HR Admin scope required."}
            today = date.today()
            return get_month_end_readiness(
                db, int(args.get("month") or today.month), int(args.get("year") or today.year)
            )

        return {"error": f"Unknown tool: {name}"}

    tool_specs = [
        {
            "name": "get_leave_balances",
            "description": "Get current leave balances (CL, SL, PL, etc.) for the employee or a scoped team member.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "employee_id": {"type": "INTEGER", "description": "Optional employee ID within RBAC scope."},
                    "year": {"type": "INTEGER", "description": "Optional year (defaults to current year)."},
                },
            },
        },
        {
            "name": "get_leave_requests",
            "description": "List recent leave requests and their approval status.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "employee_id": {"type": "INTEGER", "description": "Optional employee ID within RBAC scope."},
                    "status": {"type": "STRING", "description": "Optional status filter: pending, approved, rejected, cancelled."},
                },
            },
        },
        {
            "name": "get_unregularized_absents",
            "description": "List absent attendance dates in a month that do not have a covering leave or on-duty request.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "employee_id": {"type": "INTEGER"},
                    "month": {"type": "INTEGER"},
                    "year": {"type": "INTEGER"},
                },
            },
        },
        {
            "name": "search_leave_policy",
            "description": "Search the active HR-approved leave policy document for rules, sandwich rules, or LOP policy.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "query": {"type": "STRING", "description": "Keywords or question about the leave policy."},
                },
                "required": ["query"],
            },
        },
    ]

    if cfg["can_create"] and cfg["preview_enabled"]:
        tool_specs.append({
            "name": "preview_leave_request",
            "description": "Calculate an authoritative preview of a leave request (days, LOP, sandwich impact, approver) without submitting.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "leave_type_code": {"type": "STRING", "description": "Leave code such as CL, SL, PL, or LOP."},
                    "from_date": {"type": "STRING", "description": "Start date in YYYY-MM-DD format."},
                    "to_date": {"type": "STRING", "description": "End date in YYYY-MM-DD format."},
                    "is_half_day": {"type": "BOOLEAN"},
                    "half_day_session": {"type": "STRING", "description": "morning or afternoon"},
                },
                "required": ["leave_type_code", "from_date", "to_date"],
            },
        })

    if ctx.is_hr_admin or ctx.scope == "all":
        tool_specs.append({
            "name": "get_month_end_readiness",
            "description": "HR Admin only: summarize unresolved absents and pending approvals for month-end payroll.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "month": {"type": "INTEGER"},
                    "year": {"type": "INTEGER"},
                },
            },
        })

    provider_name = get_hr_config(db, "llm_provider", None)
    model_name = get_hr_config(db, "llm_model", None)
    effective_provider = (provider_name or "gemini").lower()
    cfg_api_key = (
        get_hr_config(db, "gemini_api_key", None)
        if effective_provider == "gemini"
        else get_hr_config(db, "llm_api_key", None)
    )
    cfg_base_url = get_hr_config(db, "llm_base_url", None)
    system_prompt = _build_system_prompt(db, ctx, cfg)

    try:
        llm_resp = run_tool_chat(
            provider_name=provider_name,
            model_name=model_name,
            system_prompt=system_prompt,
            history=history,
            user_message=user_message,
            tool_specs=tool_specs,
            tool_executor=tool_executor,
            api_key=cfg_api_key or None,
            base_url=cfg_base_url or None,
        )
        reply_text = llm_resp.text or "Please review the details below."
    except LLMUnavailableError as exc:
        reply_text = (
            "I cannot reach the AI service right now to process your message, "
            f"so no changes were made. {cfg['hr_contact_note']} ({cfg['hr_contact_email']})"
        )
        if ctx.is_hr_admin or is_sandbox:
            reply_text += f"\n\n[Admin Diagnostic: {exc}]"
        if not is_sandbox:
            db.add(
                HRLeaveAssistantAudit(
                    session_id=session_id,
                    employee_id=ctx.employee.id if ctx.employee else None,
                    user_id=ctx.user.id,
                    action_type="handoff",
                    request_payload={"message": user_message[:500]},
                    error_detail=str(exc),
                )
            )

    structured = {"cards": captured_cards, "citations": captured_citations}

    if not is_sandbox:
        db.add(HRLeaveAssistantMessage(session_id=session_id, role="user", content=user_message))
        db.add(
            HRLeaveAssistantMessage(
                session_id=session_id,
                role="assistant",
                content=reply_text,
                structured_payload=structured,
            )
        )
        db.add(
            HRLeaveAssistantAudit(
                session_id=session_id,
                employee_id=ctx.employee.id if ctx.employee else None,
                user_id=ctx.user.id,
                action_type="query",
                request_payload={"message": user_message[:500]},
                policy_version=policy_version_used,
                policy_sections=list(dict.fromkeys(policy_sections_used)),
                advice_shown=reply_text,
            )
        )
        db.commit()

    return {
        "session_id": session_id,
        "reply": reply_text,
        "cards": captured_cards,
        "citations": captured_citations,
    }


def confirm_and_submit(
    db: Session,
    ctx: HRAccessContext,
    action: str,
    idempotency_key: str,
    preview_audit_id: Optional[int] = None,
    session_id: Optional[str] = None,
    reason: Optional[str] = None,
    onduty_date: Optional[date] = None,
    from_time: str = "09:00",
    to_time: str = "18:00",
    work_location: Optional[str] = None,
    nudge_id: Optional[int] = None,
    background_tasks: Any = None,
    origin: str = "",
) -> Dict[str, Any]:
    """
    Explicit employee confirmation handler (Create-only).
    Enforces idempotency_key in HRLeaveAssistantAudit so duplicate clicks never double-submit.
    """
    if action == "cancel":
        if preview_audit_id:
            audit = db.query(HRLeaveAssistantAudit).filter(HRLeaveAssistantAudit.id == preview_audit_id).first()
            if audit and (audit.user_id == ctx.user.id or ctx.is_hr_admin):
                audit.confirmation_status = "cancelled"
                db.commit()
        return {"status": "cancelled", "message": "Request was cancelled and nothing was submitted."}

    if not ctx.can_create:
        raise PermissionError("You do not have permission to create requests via Leave Assistant.")
    if not ctx.employee:
        raise ValueError("Current user is not linked to an Employee record.")

    # Idempotency check
    existing_audit = db.query(HRLeaveAssistantAudit).filter(
        HRLeaveAssistantAudit.idempotency_key == idempotency_key
    ).first()
    if existing_audit and existing_audit.confirmation_status == "confirmed":
        return {
            "status": "already_submitted",
            "leave_request_id": existing_audit.leave_request_id,
            "onduty_request_id": existing_audit.onduty_request_id,
            "result": existing_audit.preview_result,
        }

    cfg = get_assistant_config(db, ctx)

    if action == "flag_biometric":
        hr_users = db.query(User).filter(User.is_superadmin == True, User.is_active == True).all()
        for hu in hr_users:
            db.add(
                HRNotification(
                    user_id=hu.id,
                    title="Biometric Attendance Flagged",
                    message=f"{ctx.employee.name} flagged an absent date for biometric review: {reason or 'No reason provided.'}",
                    reference_type="attendance",
                    reference_id=ctx.employee.id,
                )
            )
        if nudge_id:
            nudge = db.query(HRRegularizationNudge).filter(
                HRRegularizationNudge.id == nudge_id,
                HRRegularizationNudge.employee_id == ctx.employee.id,
            ).first()
            if nudge:
                nudge.status = "flagged_biometric"
                nudge.resolved_at = datetime.utcnow()

        db.add(
            HRLeaveAssistantAudit(
                session_id=session_id,
                employee_id=ctx.employee.id,
                user_id=ctx.user.id,
                action_type="biometric_flag",
                request_payload={"nudge_id": nudge_id, "reason": reason},
                confirmation_status="confirmed",
                idempotency_key=idempotency_key,
            )
        )
        db.commit()
        return {"status": "flagged", "message": "Flagged for HR review. No attendance record was altered."}

    if not cfg["submit_enabled"]:
        raise PermissionError("Leave submission via assistant is currently disabled by HR.")

    if action == "confirm_onduty":
        if not onduty_date:
            raise ValueError("On-Duty date is required.")
        auto_hours = get_hr_config(db, "leave_auto_approve_hours", 6)
        auto_at = datetime.utcnow() + timedelta(hours=float(auto_hours))
        od = HROnDutyRequest(
            reference=_next_od_ref(db),
            employee_id=ctx.employee.id,
            date=onduty_date,
            from_time=from_time,
            to_time=to_time,
            work_location=work_location,
            purpose=reason or "Regularized via Assistant",
            approver_id=ctx.employee.manager_id,
            l1_approver_id=ctx.employee.manager_id,
            auto_approve_at=auto_at,
        )
        db.add(od)
        db.flush()

        if ctx.employee.manager_id:
            mgr = db.query(HREmployee).filter(HREmployee.id == ctx.employee.manager_id).first()
            if mgr and mgr.user_id:
                db.add(
                    HRNotification(
                        user_id=mgr.user_id,
                        title="On-Duty Request Pending",
                        message=f"{ctx.employee.name} submitted On-Duty for {onduty_date}.",
                        reference_type="onduty",
                        reference_id=od.id,
                    )
                )

        if nudge_id:
            nudge = db.query(HRRegularizationNudge).filter(
                HRRegularizationNudge.id == nudge_id,
                HRRegularizationNudge.employee_id == ctx.employee.id,
            ).first()
            if nudge:
                nudge.status = "resolved"
                nudge.resolved_at = datetime.utcnow()

        res_payload = {"id": od.id, "reference": od.reference, "status": od.status, "date": str(od.date)}
        db.add(
            HRLeaveAssistantAudit(
                session_id=session_id,
                employee_id=ctx.employee.id,
                user_id=ctx.user.id,
                action_type="submit_success",
                request_payload={"action": "confirm_onduty", "date": str(onduty_date)},
                preview_result=res_payload,
                confirmation_status="confirmed",
                onduty_request_id=od.id,
                idempotency_key=idempotency_key,
            )
        )
        db.commit()
        return {"status": "submitted", "onduty_request_id": od.id, "result": res_payload}

    if action == "confirm_leave":
        if not preview_audit_id:
            raise ValueError("preview_audit_id is required to confirm a leave request.")
        prev_audit = db.query(HRLeaveAssistantAudit).filter(HRLeaveAssistantAudit.id == preview_audit_id).first()
        if not prev_audit or prev_audit.employee_id != ctx.employee.id:
            raise PermissionError("Preview record not found or access denied.")

        prev_data = prev_audit.preview_result or {}
        f_date = date.fromisoformat(prev_data["from_date"])
        t_date = date.fromisoformat(prev_data["to_date"])
        lt_id = int(prev_data["leave_type_id"])
        is_half = bool(prev_data.get("is_half_day", False))
        half_sess = prev_data.get("half_day_session") or "morning"

        # Re-validate deterministically before writing
        fresh = preview_leave(db, ctx.employee.id, lt_id, f_date, t_date, is_half, half_sess)
        if not fresh.get("eligible"):
            raise ValueError("; ".join(fresh.get("warnings") or [fresh.get("error", "Request is no longer eligible.")]))

        auto_hours = get_hr_config(db, "leave_auto_approve_hours", 6)
        auto_at = datetime.utcnow() + timedelta(hours=float(auto_hours))
        cc_ids = getattr(ctx.employee, "cc_manager_ids", []) or []

        req = HRLeaveRequest(
            reference=_next_leave_ref(db),
            employee_id=ctx.employee.id,
            leave_type_id=lt_id,
            from_date=f_date,
            to_date=t_date,
            total_days=fresh["requested_working_days"],
            is_half_day=is_half,
            half_day_session=half_sess if is_half else None,
            reason=reason or "Applied via Leave Assistant",
            approver_id=ctx.employee.manager_id,
            l1_approver_id=ctx.employee.manager_id,
            l2_approver_id=None,
            cc_employee_ids=cc_ids,
            auto_approve_at=auto_at,
        )
        db.add(req)
        db.flush()

        if ctx.employee.manager_id:
            mgr = db.query(HREmployee).filter(HREmployee.id == ctx.employee.manager_id).first()
            if mgr and mgr.user_id:
                db.add(
                    HRNotification(
                        user_id=mgr.user_id,
                        title="Leave Request Pending",
                        message=f"{ctx.employee.name} applied {fresh['leave_type_name']} from {f_date} to {t_date}.",
                        reference_type="leave",
                        reference_id=req.id,
                    )
                )

        if nudge_id:
            nudge = db.query(HRRegularizationNudge).filter(
                HRRegularizationNudge.id == nudge_id,
                HRRegularizationNudge.employee_id == ctx.employee.id,
            ).first()
            if nudge:
                nudge.status = "resolved"
                nudge.resolved_at = datetime.utcnow()

        prev_audit.confirmation_status = "confirmed"
        res_payload = {
            "id": req.id,
            "reference": req.reference,
            "status": req.status,
            "from_date": str(req.from_date),
            "to_date": str(req.to_date),
            "total_days": req.total_days,
            "approver_name": fresh["approver_name"],
        }
        db.add(
            HRLeaveAssistantAudit(
                session_id=session_id or prev_audit.session_id,
                employee_id=ctx.employee.id,
                user_id=ctx.user.id,
                action_type="submit_success",
                request_payload={"preview_audit_id": preview_audit_id, "reason": reason},
                preview_result=res_payload,
                policy_version=prev_audit.policy_version,
                policy_sections=prev_audit.policy_sections,
                confirmation_status="confirmed",
                leave_request_id=req.id,
                idempotency_key=idempotency_key,
            )
        )
        db.commit()

        # Dispatch existing manager approval email notification if background_tasks provided
        if background_tasks is not None:
            try:
                from app.routers.hr_leave import _send_leave_email_notification

                background_tasks.add_task(_send_leave_email_notification, req.id, True, origin)
            except Exception:
                pass

        return {"status": "submitted", "leave_request_id": req.id, "result": res_payload}

    raise ValueError(f"Unsupported confirmation action: {action}")
