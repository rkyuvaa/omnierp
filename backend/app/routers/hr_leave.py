from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Request
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional, List
from datetime import date, datetime, timedelta
from app.database import get_db, SessionLocal
from app.models import User
from app.auth import get_current_user, require_admin
from app.routers.hr_config import get_hr_config
from app.hr_models import (
    HRLeaveType, HRLeaveBalance, HRLeaveRequest,
    HREmployee, HRAttendanceRecord, HRNotification, HRHoliday
)
from app.utils.push_service import send_push_to_user

router = APIRouter()

# ── Leave Type Schemas ──────────────────────────────────────────────────────
class LeaveTypeCreate(BaseModel):
    name: str
    code: str
    max_days_per_year: float = 12
    is_paid: bool = True
    carry_forward: bool = False
    carry_forward_max: float = 0

class LeaveTypeUpdate(BaseModel):
    name: Optional[str] = None
    max_days_per_year: Optional[float] = None
    is_paid: Optional[bool] = None
    carry_forward: Optional[bool] = None
    carry_forward_max: Optional[float] = None
    is_active: Optional[bool] = None

# ── Leave Request Schemas ───────────────────────────────────────────────────
class LeaveApply(BaseModel):
    employee_id: int
    leave_type_id: int
    from_date: date
    to_date: date
    is_half_day: bool = False
    half_day_session: Optional[str] = None
    reason: Optional[str] = None
    cc_employee_ids: Optional[List[int]] = None

class LeaveAction(BaseModel):
    remarks: Optional[str] = None

class AllocateBalance(BaseModel):
    employee_ids: List[int]
    leave_type_id: int
    year: int
    allocated_days: float

# Day name map shared by helpers below
_DAY_NAMES = {0: "Mon", 1: "Tue", 2: "Wed", 3: "Thu", 4: "Fri", 5: "Sat", 6: "Sun"}

# ── Helpers ─────────────────────────────────────────────────────────────────
def _next_leave_ref(db: Session):
    count = db.query(HRLeaveRequest).count() + 1
    return f"LV{str(count).zfill(5)}"


def _get_holiday_dates(db: Session, from_date: date, to_date: date) -> set:
    """Return a set of public holiday dates (is_active) within the given range."""
    holidays = db.query(HRHoliday).filter(
        HRHoliday.date >= from_date,
        HRHoliday.date <= to_date,
        HRHoliday.is_active == True,
    ).all()
    return {h.date for h in holidays}


def _working_days_count(from_date: date, to_date: date, db: Session) -> float:
    """
    Count working days between from_date and to_date (inclusive).
    Excludes:
      • Days not in the globally configured working_days (e.g. Sundays, alternate Saturdays)
      • Public holidays marked in HRHoliday
    """
    working_days_cfg = get_hr_config(
        db, "working_days", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    )
    holiday_dates = _get_holiday_dates(db, from_date, to_date)
    total = 0.0
    current = from_date
    while current <= to_date:
        if _DAY_NAMES[current.weekday()] in working_days_cfg and current not in holiday_dates:
            total += 1
        current += timedelta(days=1)
    return total

def _notify(db: Session, user_id: int, title: str, message: str, ref_type: str = None, ref_id: int = None):
    notif = HRNotification(user_id=user_id, title=title, message=message,
                           reference_type=ref_type, reference_id=ref_id)
    db.add(notif)
    try:
        send_push_to_user(user_id, title, message, ref_type, ref_id, db)
    except Exception as e:
        print(f"Failed to send push: {e}")


def _recompute_attendance(db: Session, employee_id: int, target_date: date, leave_request_id: int = None):
    """
    Mark an attendance record as 'leave' when a leave request is approved.
    Skips the day entirely if it falls on a public holiday or a configured
    non-working day — those days must never be counted as leave consumption.
    """
    # Skip public holidays
    is_holiday = db.query(HRHoliday).filter(
        HRHoliday.date == target_date,
        HRHoliday.is_active == True,
    ).first()
    if is_holiday:
        return
    # Skip configured non-working days (weekends, alternate Saturdays, etc.)
    working_days_cfg = get_hr_config(
        db, "working_days", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    )
    if _DAY_NAMES[target_date.weekday()] not in working_days_cfg:
        return

    record = db.query(HRAttendanceRecord).filter(
        HRAttendanceRecord.employee_id == employee_id,
        HRAttendanceRecord.date == target_date
    ).first()
    if not record:
        record = HRAttendanceRecord(employee_id=employee_id, date=target_date)
        db.add(record)
    record.status = "leave"
    if leave_request_id:
        record.leave_request_id = leave_request_id
    record.updated_at = datetime.utcnow()

# ── Leave Type Routes ────────────────────────────────────────────────────────
def seed_default_leave_types(db: Session):
    """Seed standard Leave Types including Permission, Casual Leave, Sick Leave, Privilege Leave, and Comp-Off if missing."""
    default_types = [
        {"name": "Privilege Leave", "code": "PL", "max_days_per_year": 15, "is_paid": True, "carry_forward": True, "carry_forward_max": 30},
        {"name": "Casual Leave", "code": "CL", "max_days_per_year": 12, "is_paid": True, "carry_forward": False, "carry_forward_max": 0},
        {"name": "Sick Leave", "code": "SL", "max_days_per_year": 12, "is_paid": True, "carry_forward": False, "carry_forward_max": 0},
        {"name": "Comp-Off", "code": "CO", "max_days_per_year": 0, "is_paid": True, "carry_forward": False, "carry_forward_max": 0},
        {"name": "Permission", "code": "PERM", "max_days_per_year": 24, "is_paid": True, "carry_forward": False, "carry_forward_max": 0},
        {"name": "Leave Without Pay", "code": "LOP", "max_days_per_year": 0, "is_paid": False, "carry_forward": False, "carry_forward_max": 0},
    ]
    for dt in default_types:
        existing = db.query(HRLeaveType).filter(
            (HRLeaveType.code == dt["code"]) | (HRLeaveType.name.ilike(dt["name"]))
        ).first()
        if not existing:
            new_lt = HRLeaveType(**dt, is_active=True)
            db.add(new_lt)
    db.commit()


@router.get("/types")
def list_leave_types(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    seed_default_leave_types(db)
    types = db.query(HRLeaveType).all()
    return [{"id": t.id, "name": t.name, "code": t.code,
             "max_days_per_year": t.max_days_per_year, "is_paid": t.is_paid,
             "carry_forward": t.carry_forward, "carry_forward_max": t.carry_forward_max,
             "is_active": t.is_active} for t in types]

@router.post("/types")
def create_leave_type(data: LeaveTypeCreate, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    if db.query(HRLeaveType).filter(HRLeaveType.code == data.code).first():
        raise HTTPException(400, "Leave type code already exists")
    lt = HRLeaveType(**data.model_dump())
    db.add(lt); db.commit(); db.refresh(lt)
    return {"id": lt.id, "name": lt.name, "code": lt.code}

@router.put("/types/{type_id}")
def update_leave_type(type_id: int, data: LeaveTypeUpdate, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    lt = db.query(HRLeaveType).filter(HRLeaveType.id == type_id).first()
    if not lt: raise HTTPException(404, "Not found")
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(lt, k, v)
    db.commit(); db.refresh(lt)
    return {"id": lt.id, "name": lt.name}

@router.delete("/types/{type_id}")
def delete_leave_type(type_id: int, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    lt = db.query(HRLeaveType).filter(HRLeaveType.id == type_id).first()
    if not lt: raise HTTPException(404, "Not found")
    lt.is_active = False
    db.commit()
    return {"message": "Deactivated"}

# ── Leave Balance Routes ─────────────────────────────────────────────────────
@router.get("/balances")
def get_balances(
    employee_id: Optional[int] = None,
    year: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from app.auth import is_hr_admin
    if not is_hr_admin(current_user, db):
        from app.auth import get_current_employee_optional
        emp = get_current_employee_optional(current_user, db)
        if not emp:
            return []
        if employee_id and employee_id != emp.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only view your own balance.")
        employee_id = emp.id

    year = year or datetime.now().year
    q = db.query(HRLeaveBalance).filter(HRLeaveBalance.year == year)
    if employee_id:
        q = q.filter(HRLeaveBalance.employee_id == employee_id)
    balances = q.all()
    return [{
        "id": b.id, "employee_id": b.employee_id,
        "employee_name": b.employee.name if b.employee else None,
        "leave_type_id": b.leave_type_id,
        "leave_type_name": b.leave_type.name if b.leave_type else None,
        "leave_type_code": b.leave_type.code if b.leave_type else None,
        "year": b.year,
        "allocated_days": b.allocated_days,
        "used_days": b.used_days,
        "remaining_days": b.allocated_days - b.used_days,
        "monthly_limit": b.monthly_limit or 0.0,
    } for b in balances]

@router.post("/allocate")
def allocate_balances(data: AllocateBalance, db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    created, updated = 0, 0
    for emp_id in data.employee_ids:
        existing = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == emp_id,
            HRLeaveBalance.leave_type_id == data.leave_type_id,
            HRLeaveBalance.year == data.year
        ).first()
        if existing:
            existing.allocated_days = data.allocated_days
            updated += 1
        else:
            b = HRLeaveBalance(employee_id=emp_id, leave_type_id=data.leave_type_id,
                               year=data.year, allocated_days=data.allocated_days)
            db.add(b)
            created += 1
    db.commit()
    return {"created": created, "updated": updated}

class SingleBalanceUpdate(BaseModel):
    leave_type_id: int
    allocated_days: float
    monthly_limit: Optional[float] = 0.0

@router.post("/balances/{employee_id}")
def update_employee_balances(employee_id: int, data: List[SingleBalanceUpdate], db: Session = Depends(get_db), current_user: User = Depends(require_admin)):
    year = datetime.now().year
    for item in data:
        existing = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == employee_id,
            HRLeaveBalance.leave_type_id == item.leave_type_id,
            HRLeaveBalance.year == year
        ).first()
        if existing:
            existing.allocated_days = item.allocated_days
            existing.monthly_limit = item.monthly_limit or 0.0
        else:
            b = HRLeaveBalance(employee_id=employee_id, leave_type_id=item.leave_type_id,
                               year=year, allocated_days=item.allocated_days,
                               monthly_limit=item.monthly_limit or 0.0)
            db.add(b)
    db.commit()
    return {"message": "Balances updated"}

# ── Leave Application Routes ─────────────────────────────────────────────────
@router.post("/apply")
def apply_leave(data: LeaveApply, background_tasks: BackgroundTasks, request: Request, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    origin = request.headers.get("origin")
    if not origin:
        referer = request.headers.get("referer")
        if referer:
            from urllib.parse import urlparse
            parsed = urlparse(referer)
            origin = f"{parsed.scheme}://{parsed.netloc}"

    from app.auth import is_hr_admin
    if not is_hr_admin(current_user, db):
        from app.auth import get_current_employee
        emp_resolved = get_current_employee(current_user, db)
        if data.employee_id != emp_resolved.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only apply leave for yourself.")

    emp = db.query(HREmployee).filter(HREmployee.id == data.employee_id).first()
    if not emp: raise HTTPException(404, "Employee not found")

    leave_type = db.query(HRLeaveType).filter(HRLeaveType.id == data.leave_type_id).first()
    if not leave_type: raise HTTPException(404, "Leave type not found")
    if leave_type.code == "PERM":
        raise HTTPException(400, "Permission must be submitted via the Permission workflow (/hr/permission/apply).")

    total_days = 0.5 if data.is_half_day else _working_days_count(data.from_date, data.to_date, db)

    # Check balance (skip for LOP)
    if leave_type.code != "LOP" and leave_type.is_paid:
        year = data.from_date.year
        balance = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == data.employee_id,
            HRLeaveBalance.leave_type_id == data.leave_type_id,
            HRLeaveBalance.year == year
        ).first()
        yearly_available = (balance.allocated_days - balance.used_days) if balance else 0.0
        
        monthly_available = float('inf')
        if balance and balance.monthly_limit and balance.monthly_limit > 0:
            import calendar
            month_start = date(data.from_date.year, data.from_date.month, 1)
            _, last_d = calendar.monthrange(data.from_date.year, data.from_date.month)
            month_end = date(data.from_date.year, data.from_date.month, last_d)
            
            existing_month_reqs = db.query(HRLeaveRequest).filter(
                HRLeaveRequest.employee_id == data.employee_id,
                HRLeaveRequest.leave_type_id == data.leave_type_id,
                HRLeaveRequest.status.in_(["approved", "auto_approved", "pending"]),
                HRLeaveRequest.from_date <= month_end,
                HRLeaveRequest.to_date >= month_start
            ).all()
            
            used_in_month = 0.0
            for r in existing_month_reqs:
                if r.is_half_day:
                    used_in_month += 0.5
                else:
                    used_in_month += r.total_days
            
            monthly_available = max(0.0, balance.monthly_limit - used_in_month)
            
        available = min(yearly_available, monthly_available)
        
        if available < total_days:
            lop_overflow = get_hr_config(db, "lop_overflow", True)
            if not lop_overflow:
                raise HTTPException(400, f"Insufficient {leave_type.name} balance. Available: {available} days")
            
            # Auto-split!
            paid_days = max(0.0, available)
            unpaid_days = total_days - paid_days
            
            if paid_days == 0:
                lop_type = db.query(HRLeaveType).filter(HRLeaveType.code == "LOP").first()
                if not lop_type:
                    raise HTTPException(400, "LOP leave type not configured in master.")
                leave_type = lop_type
                data.leave_type_id = lop_type.id
                # Proceeds to save a full LOP request
            else:
                # Split dates precisely using working-days config + public holidays
                _split_working_cfg = get_hr_config(
                    db, "working_days", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
                )
                _split_holidays = _get_holiday_dates(db, data.from_date, data.to_date)
                current = data.from_date
                days_counted = 0.0
                while days_counted < paid_days:
                    if (
                        _DAY_NAMES[current.weekday()] in _split_working_cfg
                        and current not in _split_holidays
                    ):
                        days_counted += 0.5 if data.is_half_day else 1.0
                    if days_counted >= paid_days:
                        break
                    current += timedelta(days=1)

                paid_to_date = current
                unpaid_from_date = paid_to_date + timedelta(days=1)
                # Advance to the next working day that is not a holiday
                while (
                    _DAY_NAMES[unpaid_from_date.weekday()] not in _split_working_cfg
                    or unpaid_from_date in _split_holidays
                ):
                    unpaid_from_date += timedelta(days=1)
                
                lop_type = db.query(HRLeaveType).filter(HRLeaveType.code == "LOP").first()
                if not lop_type:
                    raise HTTPException(400, "LOP leave type not configured in master.")
                
                auto_approve_hours = get_hr_config(db, "leave_auto_approve_hours", 6)
                auto_approve_at = datetime.utcnow() + timedelta(hours=float(auto_approve_hours))
                # Determine final CC employee IDs
                cc_ids = data.cc_employee_ids if data.cc_employee_ids is not None else (getattr(emp, "cc_manager_ids", []) or [])

                ref_paid = _next_leave_ref(db)
                req_paid = HRLeaveRequest(
                    reference=ref_paid,
                    employee_id=data.employee_id,
                    leave_type_id=data.leave_type_id,
                    from_date=data.from_date,
                    to_date=paid_to_date,
                    total_days=paid_days,
                    is_half_day=data.is_half_day,
                    half_day_session=data.half_day_session,
                    reason=data.reason,
                    approver_id=emp.manager_id,
                    l1_approver_id=emp.manager_id,
                    l2_approver_id=None,
                    cc_employee_ids=cc_ids,
                    auto_approve_at=auto_approve_at,
                )
                db.add(req_paid)
                db.flush()
                
                ref_unpaid = _next_leave_ref(db)
                req_unpaid = HRLeaveRequest(
                    reference=ref_unpaid,
                    employee_id=data.employee_id,
                    leave_type_id=lop_type.id,
                    from_date=unpaid_from_date,
                    to_date=data.to_date,
                    total_days=unpaid_days,
                    is_half_day=data.is_half_day,
                    half_day_session=data.half_day_session,
                    reason=f"{data.reason or ''} (Overflow from {leave_type.code})".strip(),
                    approver_id=emp.manager_id,
                    l1_approver_id=emp.manager_id,
                    l2_approver_id=None,
                    cc_employee_ids=cc_ids,
                    auto_approve_at=auto_approve_at,
                )
                db.add(req_unpaid)
                
                if emp.manager_id:
                    manager = db.query(HREmployee).filter(HREmployee.id == emp.manager_id).first()
                    if manager and manager.user_id:
                        _notify(db, manager.user_id,
                                "Leave Split Submitted",
                                f"{emp.name} requested leave which was split: {paid_days}d of {leave_type.name} and {unpaid_days}d of LOP.",
                                "leave", req_paid.id)
                # Notify CC recipients
                if cc_ids:
                    cc_emps = db.query(HREmployee).filter(HREmployee.id.in_(cc_ids)).all()
                    for cc_emp in cc_emps:
                        if cc_emp.user_id:
                            _notify(db, cc_emp.user_id,
                                    "Leave Request CC Notice",
                                    f"{emp.name} requested leave (Split) from {data.from_date} to {data.to_date}.",
                                    "leave", req_paid.id)
                db.commit()
                background_tasks.add_task(_send_leave_email_notification, req_paid.id, True, origin)
                return {
                    "id": req_paid.id,
                    "reference": req_paid.reference,
                    "status": "pending",
                    "message": f"Applied successfully. Split into {paid_days} days of {leave_type.name} (Paid) and {unpaid_days} days of LOP (Unpaid) due to insufficient balance."
                }

    # Normal single request creation
    cc_ids = data.cc_employee_ids if data.cc_employee_ids is not None else (getattr(emp, "cc_manager_ids", []) or [])
    auto_approve_hours = get_hr_config(db, "leave_auto_approve_hours", 6)
    auto_approve_at = datetime.utcnow() + timedelta(hours=float(auto_approve_hours))
    req = HRLeaveRequest(
        reference=_next_leave_ref(db),
        employee_id=data.employee_id,
        leave_type_id=data.leave_type_id,
        from_date=data.from_date,
        to_date=data.to_date,
        total_days=total_days,
        is_half_day=data.is_half_day,
        half_day_session=(data.half_day_session or "morning") if data.is_half_day else None,
        reason=data.reason,
        approver_id=emp.manager_id,
        l1_approver_id=emp.manager_id,
        l2_approver_id=None,
        cc_employee_ids=cc_ids,
        auto_approve_at=auto_approve_at,
    )
    db.add(req); db.commit(); db.refresh(req)

    # Notify manager (in-app + email)
    if emp.manager_id:
        manager = db.query(HREmployee).filter(HREmployee.id == emp.manager_id).first()
        if manager and manager.user_id:
            _notify(db, manager.user_id,
                    "Leave Request Pending",
                    f"{emp.name} has applied for {leave_type.name} from {data.from_date} to {data.to_date}.",
                    "leave", req.id)
    # Notify CC recipients (informational only)
    if cc_ids:
        cc_emps = db.query(HREmployee).filter(HREmployee.id.in_(cc_ids)).all()
        for cc_emp in cc_emps:
            if cc_emp.user_id:
                _notify(db, cc_emp.user_id,
                        "Leave Request CC Notice",
                        f"{emp.name} has applied for {leave_type.name} from {data.from_date} to {data.to_date}.",
                        "leave", req.id)
    db.commit()
    background_tasks.add_task(_send_leave_email_notification, req.id, True, origin)
    return {"id": req.id, "reference": req.reference, "status": req.status, "auto_approve_at": auto_approve_at.isoformat() + "Z"}

@router.get("/my-requests")
def my_requests(
    employee_id: int,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from app.auth import is_hr_admin
    if not is_hr_admin(current_user, db):
        from app.auth import get_current_employee_optional
        emp = get_current_employee_optional(current_user, db)
        if not emp:
            return []
        if employee_id != emp.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only view your own requests.")
        employee_id = emp.id

    q = db.query(HRLeaveRequest).filter(HRLeaveRequest.employee_id == employee_id)
    if status:
        q = q.filter(HRLeaveRequest.status == status)
    reqs = q.order_by(HRLeaveRequest.created_at.desc()).all()
    return [_serialize_request(r) for r in reqs]

@router.get("/pending")
def pending_approvals(
    approver_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from app.auth import is_hr_admin
    if not is_hr_admin(current_user, db):
        from app.auth import get_current_employee_optional
        emp = get_current_employee_optional(current_user, db)
        if not emp:
            return []
        if approver_id and approver_id != emp.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only view your own pending approvals.")
        reqs = db.query(HRLeaveRequest).filter(
            HRLeaveRequest.approver_id == emp.id,
            HRLeaveRequest.status == "pending"
        ).order_by(HRLeaveRequest.created_at).all()
    else:
        if approver_id is None:
            # Superadmin with no filter — return ALL pending
            reqs = db.query(HRLeaveRequest).filter(
                HRLeaveRequest.status == "pending"
            ).order_by(HRLeaveRequest.created_at).all()
        else:
            reqs = db.query(HRLeaveRequest).filter(
                (HRLeaveRequest.approver_id == approver_id) | (HRLeaveRequest.approver_id == None),
                HRLeaveRequest.status == "pending"
            ).order_by(HRLeaveRequest.created_at).all()
    return [_serialize_request(r) for r in reqs]

def _send_leave_email_notification(req_id: int, to_manager: bool = False, origin: Optional[str] = None):
    db = SessionLocal()
    try:
        req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
        if not req or not req.employee:
            return
        from app.utils.email_service import send_template_email

        # ── Email to EMPLOYEE on status update (approve / reject) ──
        if not to_manager:
            if not req.employee.email or "@" not in req.employee.email:
                return
            variables = {
                "employee_name": req.employee.name,
                "leave_type": req.leave_type.name if req.leave_type else "Leave",
                "from_date": str(req.from_date),
                "to_date": str(req.to_date),
                "status": req.status,
                "approver_name": req.approver.name if req.approver else "HR/Manager",
                "reason": req.approver_remarks or "No remarks provided"
            }
            send_template_email(
                db=db,
                to_email=req.employee.email,
                template_name="leave_status_update",
                variables=variables
            )

        # ── Email to MANAGER & CC recipients on new application ──
        else:
            target_approver_id = req.approver_id or req.l1_approver_id
            manager = db.query(HREmployee).filter(HREmployee.id == target_approver_id).first() if target_approver_id else None
            if manager and manager.email and "@" in manager.email:
                from app.utils.approval_tokens import build_approval_action_urls, get_public_base_url
                frontend_url = get_public_base_url(origin or "")
                action_url = f"{frontend_url}/hr/approvals?type=leave&id={req.id}"
                stage = "l2" if (req.l2_approver_id and target_approver_id == req.l2_approver_id and req.l1_status == "approved") else "l1"
                action_urls = build_approval_action_urls(
                    db=db,
                    entity_type="leave",
                    entity_id=req.id,
                    approver_employee_id=manager.id,
                    stage=stage,
                    origin=origin or "",
                )
                variables = {
                    "employee_name": req.employee.name,
                    "leave_type": req.leave_type.name if req.leave_type else "Leave",
                    "from_date": str(req.from_date),
                    "to_date": str(req.to_date),
                    "total_days": str(req.total_days),
                    "reason": req.reason or "No reason provided",
                    "approver_name": manager.name,
                    "action_url": action_url,
                    "approve_url": action_urls["approve_url"],
                    "reject_url": action_urls["reject_url"],
                }
                try:
                    send_template_email(
                        db=db,
                        to_email=manager.email,
                        template_name="leave_new_request",
                        variables=variables
                    )
                except Exception as mgr_err:
                    print(f"⚠️ Failed to send manager leave email to {manager.email}: {mgr_err}")

            # Send informational email to CC recipients
            raw_cc = getattr(req, "cc_employee_ids", None)
            cc_ids = []
            if raw_cc:
                if isinstance(raw_cc, str):
                    try:
                        import json
                        cc_ids = json.loads(raw_cc)
                    except:
                        cc_ids = []
                elif isinstance(raw_cc, list):
                    cc_ids = raw_cc
            
            clean_cc_ids = []
            for cid in cc_ids:
                try:
                    clean_cc_ids.append(int(cid))
                except (ValueError, TypeError):
                    pass

            if clean_cc_ids:
                cc_emps = db.query(HREmployee).filter(HREmployee.id.in_(clean_cc_ids)).all()
                for cc_emp in cc_emps:
                    target_email = cc_emp.email or (cc_emp.user.email if cc_emp.user else None)
                    if target_email and "@" in target_email:
                        try:
                            send_template_email(
                                db=db,
                                to_email=target_email,
                                template_name="leave_cc_notice",
                                variables={
                                    "employee_name": req.employee.name,
                                    "leave_type": req.leave_type.name if req.leave_type else "Leave",
                                    "from_date": str(req.from_date),
                                    "to_date": str(req.to_date),
                                    "total_days": str(req.total_days),
                                    "reason": req.reason or "No reason provided",
                                }
                            )
                        except Exception as cc_err:
                            print(f"⚠️ Failed to send CC leave email to {target_email}: {cc_err}")
                    else:
                        print(f"⚠️ CC employee #{cc_emp.id} ({cc_emp.name}) has no valid email on Employee or User record.")
    except Exception as e:
        print(f"⚠️ Failed to send leave email for req {req_id}: {e}")
    finally:
        db.close()

@router.get("/all")
def all_requests(
    status: Optional[str] = None,
    employee_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    q = db.query(HRLeaveRequest)
    if status: q = q.filter(HRLeaveRequest.status == status)
    if employee_id: q = q.filter(HRLeaveRequest.employee_id == employee_id)
    return [_serialize_request(r) for r in q.order_by(HRLeaveRequest.created_at.desc()).all()]

def process_leave_decision(
    db: Session,
    req: HRLeaveRequest,
    action: str,
    actor_emp: Optional[HREmployee],
    is_super: bool,
    remarks: Optional[str],
    background_tasks: Optional[BackgroundTasks] = None,
    origin: str = "",
) -> dict:
    """Execute leave approve/reject logic shared by authenticated routes and email action tokens."""
    from app.utils.approval_tokens import invalidate_entity_tokens

    if not is_super:
        if not actor_emp or req.approver_id != actor_emp.id:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied. You are not authorized to {action} this request.",
            )
    if req.status != "pending":
        raise HTTPException(400, f"Request is already {req.status}")

    is_l1 = (req.l1_approver_id == actor_emp.id) if actor_emp else False
    is_l2 = (req.l2_approver_id == actor_emp.id) if actor_emp else False

    if action == "approve":
        final_approval = False
        if is_l1 and not is_l2 and req.l1_status == "pending":
            req.l1_status = "approved"
            req.l1_remarks = remarks
            req.l1_approved_at = datetime.utcnow()
            if req.l2_approver_id:
                req.approver_id = req.l2_approver_id
                l2_manager = db.query(HREmployee).filter(HREmployee.id == req.l2_approver_id).first()
                if l2_manager and l2_manager.user_id:
                    _notify(
                        db,
                        l2_manager.user_id,
                        "Leave Request Pending (L2)",
                        f"{req.employee.name if req.employee else 'Employee'} leave approved by L1. Pending your final approval.",
                        "leave",
                        req.id,
                    )
                invalidate_entity_tokens(db, "leave", req.id, "approved_l1")
                db.commit()
                if background_tasks:
                    background_tasks.add_task(_send_leave_email_notification, req.id, True, origin)
                else:
                    _send_leave_email_notification(req.id, True, origin)
                return {"message": "Approved (L1), pending L2", "id": req.id, "final_status": "pending_l2"}
            final_approval = True
        elif is_l2 and (req.l2_status == "pending" or not req.l2_status):
            req.l2_status = "approved"
            req.l2_remarks = remarks
            req.l2_approved_at = datetime.utcnow()
            final_approval = True
        elif is_super:
            final_approval = True
        else:
            raise HTTPException(400, "You cannot approve this request in its current state.")

        if final_approval:
            req.status = "approved"
            req.approver_remarks = remarks
            req.approved_at = datetime.utcnow()

        if req.leave_type and req.leave_type.code != "LOP":
            balance = db.query(HRLeaveBalance).filter(
                HRLeaveBalance.employee_id == req.employee_id,
                HRLeaveBalance.leave_type_id == req.leave_type_id,
                HRLeaveBalance.year == req.from_date.year,
            ).first()
            if balance:
                balance.used_days += req.total_days

        current_date = req.from_date
        while current_date <= req.to_date:
            _recompute_attendance(db, req.employee_id, current_date, req.id)
            current_date += timedelta(days=1)

        if req.employee and req.employee.user_id:
            _notify(
                db,
                req.employee.user_id,
                "Leave Approved ✓",
                f"Your {req.leave_type.name if req.leave_type else 'leave'} from {req.from_date} to {req.to_date} has been approved.",
                "leave",
                req.id,
            )
        invalidate_entity_tokens(db, "leave", req.id, "approved")
        db.commit()
        if background_tasks:
            background_tasks.add_task(_send_leave_email_notification, req.id)
        else:
            _send_leave_email_notification(req.id)
        return {"message": "Approved", "id": req.id, "final_status": "approved"}

    elif action == "reject":
        if is_l1 and req.l1_status == "pending":
            req.l1_status = "rejected"
            req.l1_remarks = remarks
            req.l1_approved_at = datetime.utcnow()
        elif is_l2 and (req.l2_status == "pending" or not req.l2_status):
            req.l2_status = "rejected"
            req.l2_remarks = remarks
            req.l2_approved_at = datetime.utcnow()

        req.status = "rejected"
        req.approver_remarks = remarks
        req.approved_at = datetime.utcnow()
        if req.employee and req.employee.user_id:
            _notify(
                db,
                req.employee.user_id,
                "Leave Rejected ✗",
                f"Your leave from {req.from_date} to {req.to_date} was rejected. Reason: {remarks or 'No reason given'}",
                "leave",
                req.id,
            )
        invalidate_entity_tokens(db, "leave", req.id, "rejected")
        db.commit()
        if background_tasks:
            background_tasks.add_task(_send_leave_email_notification, req.id)
        else:
            _send_leave_email_notification(req.id)
        return {"message": "Rejected", "id": req.id, "final_status": "rejected"}

    raise HTTPException(400, f"Invalid action: {action}")


@router.post("/{req_id}/approve")
def approve_leave(req_id: int, data: LeaveAction, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
    if not req: raise HTTPException(404, "Request not found")
    from app.auth import is_hr_admin, get_current_employee
    is_super = is_hr_admin(current_user, db)
    emp = None if is_super else get_current_employee(current_user, db)
    res = process_leave_decision(db, req, "approve", emp, is_super, data.remarks, background_tasks)
    return {"message": res["message"], "id": req.id}

@router.post("/{req_id}/reject")
def reject_leave(req_id: int, data: LeaveAction, background_tasks: BackgroundTasks, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
    if not req: raise HTTPException(404, "Request not found")
    from app.auth import is_hr_admin, get_current_employee
    is_super = is_hr_admin(current_user, db)
    emp = None if is_super else get_current_employee(current_user, db)
    res = process_leave_decision(db, req, "reject", emp, is_super, data.remarks, background_tasks)
    return {"message": res["message"]}

@router.post("/{req_id}/cancel")
def cancel_leave(req_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
    if not req: raise HTTPException(404, "Request not found")
    from app.auth import is_hr_admin
    if not is_hr_admin(current_user, db):
        from app.auth import get_current_employee
        emp = get_current_employee(current_user, db)
        if req.employee_id != emp.id:
            raise HTTPException(status_code=403, detail="Access denied. You can only cancel your own requests.")
    if req.status != "pending": raise HTTPException(400, "Only pending requests can be cancelled")
    from app.utils.approval_tokens import invalidate_entity_tokens
    req.status = "cancelled"
    invalidate_entity_tokens(db, "leave", req.id, "cancelled")
    db.commit()
    return {"message": "Cancelled"}


class RevokeLeaveAction(BaseModel):
    remarks: Optional[str] = None


@router.post("/{req_id}/revoke")
def revoke_leave(
    req_id: int,
    data: RevokeLeaveAction,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    HR-admin-only: Revoke an approved (or auto_approved) leave request.

    This action:
      1. Sets the request status to 'revoked'.
      2. Refunds the leave balance (used_days -= total_days) for paid leave types.
      3. Resets attendance records that were marked 'leave' by this request back
         to 'absent', so they are re-evaluated correctly by payroll.
      4. Notifies the employee.

    Use this to correct employee mistakes (e.g. wrong leave type applied).
    After revoking, HR can apply a new leave request for the correct type.
    """
    req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
    if not req:
        raise HTTPException(404, "Leave request not found")

    revocable_statuses = {"approved", "auto_approved"}
    if req.status not in revocable_statuses:
        raise HTTPException(
            400,
            f"Only approved leaves can be revoked. Current status: '{req.status}'"
        )

    # 1. Mark as revoked
    req.status = "revoked"
    req.approver_remarks = (
        f"[REVOKED by HR] {data.remarks or 'HR correction'}"
    )
    req.updated_at = datetime.utcnow()

    # 2. Refund balance (only for paid leave types, skip LOP)
    if req.leave_type and req.leave_type.code != "LOP" and req.leave_type.is_paid:
        balance = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == req.employee_id,
            HRLeaveBalance.leave_type_id == req.leave_type_id,
            HRLeaveBalance.year == req.from_date.year,
        ).first()
        if balance:
            balance.used_days = max(0.0, balance.used_days - req.total_days)

    # 3. Reset attendance records that belonged to this request back to 'absent'
    #    so they are correctly recalculated by the next payroll run or recompute.
    affected_records = db.query(HRAttendanceRecord).filter(
        HRAttendanceRecord.employee_id == req.employee_id,
        HRAttendanceRecord.leave_request_id == req_id,
    ).all()
    for rec in affected_records:
        rec.status = "absent"
        rec.leave_request_id = None
        rec.updated_at = datetime.utcnow()

    # 4. Notify employee
    if req.employee and req.employee.user_id:
        _notify(
            db,
            req.employee.user_id,
            "Leave Revoked by HR",
            f"Your {req.leave_type.name if req.leave_type else 'leave'} from "
            f"{req.from_date} to {req.to_date} has been revoked by HR. "
            f"Reason: {data.remarks or 'HR correction'}. "
            f"Please re-apply with the correct leave type if needed.",
            "leave",
            req.id,
        )

    db.commit()
    return {
        "message": "Leave revoked successfully. Balance refunded and attendance reset.",
        "id": req.id,
        "revoked_days": req.total_days,
        "leave_type": req.leave_type.name if req.leave_type else None,
        "dates": f"{req.from_date} → {req.to_date}",
    }


class ChangeLeaveTypeAction(BaseModel):
    new_leave_type_id: int
    remarks: Optional[str] = None


@router.post("/{req_id}/change-type")
def change_leave_type(
    req_id: int,
    data: ChangeLeaveTypeAction,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """
    HR-admin-only: Change the leave type of an already-approved leave request.

    This is an atomic action that:
      1. Refunds the balance from the OLD leave type.
      2. Deducts the balance from the NEW leave type.
      3. Updates the leave request in-place (status stays 'approved').
      4. Attendance records remain 'leave' — only the linked type changes.
      5. Notifies the employee.

    Use this to fix employee mistakes (e.g. applied SL when they should have used CL).
    """
    req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
    if not req:
        raise HTTPException(404, "Leave request not found")

    if req.status not in {"approved", "auto_approved"}:
        raise HTTPException(
            400,
            f"Only approved leaves can have their type changed. Current status: '{req.status}'"
        )

    if req.leave_type_id == data.new_leave_type_id:
        raise HTTPException(400, "New leave type is the same as the current type. No change needed.")

    new_leave_type = db.query(HRLeaveType).filter(
        HRLeaveType.id == data.new_leave_type_id,
        HRLeaveType.is_active == True,
    ).first()
    if not new_leave_type:
        raise HTTPException(404, "New leave type not found or is inactive")

    old_leave_type_name = req.leave_type.name if req.leave_type else "Unknown"
    year = req.from_date.year

    # 1. Refund OLD leave balance
    if req.leave_type and req.leave_type.code != "LOP" and req.leave_type.is_paid:
        old_bal = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == req.employee_id,
            HRLeaveBalance.leave_type_id == req.leave_type_id,
            HRLeaveBalance.year == year,
        ).first()
        if old_bal:
            old_bal.used_days = max(0.0, old_bal.used_days - req.total_days)

    # 2. Deduct NEW leave balance
    if new_leave_type.code != "LOP" and new_leave_type.is_paid:
        new_bal = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == req.employee_id,
            HRLeaveBalance.leave_type_id == data.new_leave_type_id,
            HRLeaveBalance.year == year,
        ).first()
        if new_bal:
            new_bal.used_days += req.total_days
        # If no balance record exists at all, we allow the change but log it.

    # 3. Update the leave request type in-place (keep status as approved)
    req.leave_type_id = data.new_leave_type_id
    req.approver_remarks = (
        f"[Type changed by HR: {old_leave_type_name} → {new_leave_type.name}] "
        f"{data.remarks or 'HR correction'}"
    )
    req.updated_at = datetime.utcnow()

    # 4. Notify employee
    if req.employee and req.employee.user_id:
        _notify(
            db,
            req.employee.user_id,
            "Leave Type Updated by HR",
            f"Your leave from {req.from_date} to {req.to_date} has been changed from "
            f"{old_leave_type_name} to {new_leave_type.name} by HR. "
            f"Reason: {data.remarks or 'HR correction'}.",
            "leave",
            req.id,
        )

    db.commit()
    return {
        "message": f"Leave type changed from '{old_leave_type_name}' to '{new_leave_type.name}' successfully.",
        "id": req.id,
        "old_leave_type": old_leave_type_name,
        "new_leave_type": new_leave_type.name,
        "days": req.total_days,
        "dates": f"{req.from_date} → {req.to_date}",
    }


def _serialize_request(r: HRLeaveRequest):
    remaining = None
    if r.auto_approve_at:
        diff = (r.auto_approve_at - datetime.utcnow()).total_seconds()
        remaining = max(0, int(diff))
    is_half = bool(r.is_half_day or (r.total_days is not None and float(r.total_days) == 0.5))
    if is_half:
        sess = (r.half_day_session or "morning").lower()
        if sess in ["afternoon", "second_half", "2nd_half"]:
            session_str = "Second Half"
        else:
            session_str = "First Half"
        day_label = f"0.5 day ({session_str})"
    else:
        days = float(r.total_days or 1)
        days_str = f"{int(days)}" if days.is_integer() else f"{days}"
        day_label = f"{days_str} day{'s' if days > 1 else ''} (Full Day)"

    return {
        "id": r.id,
        "reference": r.reference,
        "employee_id": r.employee_id,
        "employee_name": r.employee.name if r.employee else None,
        "leave_type_id": r.leave_type_id,
        "leave_type_name": r.leave_type.name if r.leave_type else None,
        "leave_type_code": r.leave_type.code if r.leave_type else None,
        "from_date": str(r.from_date),
        "to_date": str(r.to_date),
        "total_days": r.total_days,
        "is_half_day": r.is_half_day,
        "half_day_session": r.half_day_session,
        "day_label": day_label,
        "reason": r.reason,
        "status": r.status,
        "approver_id": r.approver_id,
        "approver_name": r.approver.name if r.approver else None,
        "approver_remarks": r.approver_remarks,
        "l1_approver_id": getattr(r, 'l1_approver_id', None),
        "l1_status": getattr(r, 'l1_status', None),
        "l2_approver_id": getattr(r, 'l2_approver_id', None),
        "l2_status": getattr(r, 'l2_status', None),
        "cc_employee_ids": getattr(r, 'cc_employee_ids', []) or [],
        "is_auto_approved": r.is_auto_approved,
        "auto_approve_at": r.auto_approve_at.isoformat() + "Z" if r.auto_approve_at else None,
        "seconds_until_auto_approve": remaining,
        "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
    }


@router.get("/export")
def export_leave_excel(
    employee_id: Optional[int] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Export Leave requests to Excel (HR Admin only)."""
    from app.auth import is_hr_admin
    if not is_hr_admin(current_user, db):
        raise HTTPException(status_code=403, detail="Admin access required")

    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    from fastapi.responses import StreamingResponse

    q = db.query(HRLeaveRequest)
    if employee_id is not None:
        q = q.filter(HRLeaveRequest.employee_id == employee_id)
    if status and status != "all":
        if status == "approved":
            q = q.filter(HRLeaveRequest.status.in_(["approved", "auto_approved"]))
        else:
            q = q.filter(HRLeaveRequest.status == status)

    reqs = q.order_by(HRLeaveRequest.created_at.desc()).all()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Leave Requests"

    headers = [
        "Reference", "Employee", "Leave Type", "From Date", "To Date",
        "Total Days", "Purpose / Reason", "Status", "L1 Status", "L2 Status",
        "Approver", "Approver Remarks", "Created At"
    ]
    ws.append(headers)
    header_fill = PatternFill(start_color="166534", end_color="166534", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for r in reqs:
        ws.append([
            getattr(r, "reference", None) or "",
            r.employee.name if r.employee else "",
            r.leave_type.name if r.leave_type else "",
            str(r.from_date) if r.from_date else "",
            str(r.to_date) if r.to_date else "",
            r.total_days or "",
            r.reason or "",
            r.status or "",
            (getattr(r, "l1_status", None) or "").upper(),
            (getattr(r, "l2_status", None) or "").upper(),
            r.approver.name if r.approver else "",
            r.approver_remarks or "",
            r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
        ])

    for col_idx in range(1, len(headers) + 1):
        max_len = max((len(str(ws.cell(row=row_idx, column=col_idx).value or "")) for row_idx in range(1, ws.max_row + 1)), default=10)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 3, 12), 50)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="leave_requests_report.xlsx"'},
    )
