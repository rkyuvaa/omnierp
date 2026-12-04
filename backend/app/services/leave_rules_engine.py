"""
Deterministic Leave Rules & Preview Engine for Omni ERP.
Side-effect-free: calculates working days, holidays, weekly offs, monthly/yearly
balances, LOP overflow, overlaps, sandwich-rule impact, and approval routing.
"""
from datetime import date, timedelta
import calendar
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.hr_models import (
    HRAttendanceRecord,
    HREmployee,
    HRHoliday,
    HRLeaveBalance,
    HRLeaveRequest,
    HRLeaveType,
)
from app.routers.hr_config import get_hr_config

_DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _get_branch_holidays(
    db: Session, from_date: date, to_date: date, branch_id: Optional[int]
) -> Dict[date, str]:
    """Return {date: holiday_name} for active holidays matching employee's branch or global."""
    q = db.query(HRHoliday).filter(
        HRHoliday.date >= from_date,
        HRHoliday.date <= to_date,
        HRHoliday.is_active == True,
    )
    if branch_id is not None:
        q = q.filter((HRHoliday.branch_id == branch_id) | (HRHoliday.branch_id == None))
    else:
        q = q.filter(HRHoliday.branch_id == None)
    return {h.date: (h.name or "Public Holiday") for h in q.all()}


def _is_day_covered_by_leave_or_absent(
    db: Session,
    employee_id: int,
    target_date: date,
    req_from: date,
    req_to: date,
    working_days_cfg: List[str],
    holiday_dates: Dict[date, str],
) -> bool:
    """Return True if target_date is within the proposed request (working day) or already absent/leave."""
    if req_from <= target_date <= req_to:
        if _DAY_NAMES[target_date.weekday()] in working_days_cfg and target_date not in holiday_dates:
            return True

    rec = db.query(HRAttendanceRecord).filter(
        HRAttendanceRecord.employee_id == employee_id,
        HRAttendanceRecord.date == target_date,
    ).first()
    if rec and rec.status in ("absent", "leave", "sandwich_lop"):
        return True

    existing = db.query(HRLeaveRequest).filter(
        HRLeaveRequest.employee_id == employee_id,
        HRLeaveRequest.from_date <= target_date,
        HRLeaveRequest.to_date >= target_date,
        HRLeaveRequest.status.in_(["pending", "approved", "auto_approved"]),
    ).first()
    return existing is not None


def preview_leave(
    db: Session,
    employee_id: int,
    leave_type_id: int,
    from_date: date,
    to_date: date,
    is_half_day: bool = False,
    half_day_session: Optional[str] = "morning",
) -> Dict[str, Any]:
    """
    Simulate a leave request without mutating any database rows.
    Returns a structured preview dictionary for the UI, Assistant, and tests.
    """
    emp = db.query(HREmployee).filter(HREmployee.id == employee_id).first()
    if not emp:
        return {"eligible": False, "error": "Employee record not found."}

    leave_type = db.query(HRLeaveType).filter(HRLeaveType.id == leave_type_id).first()
    if not leave_type:
        return {"eligible": False, "error": "Leave type not found."}
    if leave_type.code == "PERM":
        return {
            "eligible": False,
            "error": "Permission must be submitted via the Permission workflow.",
        }
    if from_date > to_date:
        return {"eligible": False, "error": "From date cannot be after To date."}
    if is_half_day and from_date != to_date:
        return {
            "eligible": False,
            "error": "Half-day leave must have the same From date and To date.",
        }

    # Check overlapping leave requests
    overlaps = db.query(HRLeaveRequest).filter(
        HRLeaveRequest.employee_id == employee_id,
        HRLeaveRequest.status.in_(["pending", "approved", "auto_approved"]),
        HRLeaveRequest.from_date <= to_date,
        HRLeaveRequest.to_date >= from_date,
    ).all()
    overlap_list = [
        {
            "id": o.id,
            "reference": o.reference,
            "from_date": str(o.from_date),
            "to_date": str(o.to_date),
            "status": o.status,
        }
        for o in overlaps
    ]

    working_days_cfg = get_hr_config(
        db, "working_days", ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    )
    # Fetch holidays with 2-day padding for sandwich checks
    holiday_map = _get_branch_holidays(
        db, from_date - timedelta(days=2), to_date + timedelta(days=2), emp.branch_id
    )

    working_dates: List[date] = []
    holidays_in_range: List[Dict[str, str]] = []
    weekly_offs_in_range: List[str] = []

    cur = from_date
    while cur <= to_date:
        day_name = _DAY_NAMES[cur.weekday()]
        if cur in holiday_map:
            holidays_in_range.append({"date": str(cur), "name": holiday_map[cur]})
        elif day_name not in working_days_cfg:
            weekly_offs_in_range.append(str(cur))
        else:
            working_dates.append(cur)
        cur += timedelta(days=1)

    requested_days = 0.5 if (is_half_day and len(working_dates) > 0) else float(len(working_dates))
    warnings: List[str] = []

    if overlap_list:
        refs = ", ".join(o["reference"] for o in overlap_list)
        warnings.append(f"Overlaps with existing leave request(s): {refs}.")

    if requested_days <= 0:
        warnings.append("Selected date range contains only holidays or weekly offs (0 working days).")

    # Balance & LOP overflow calculation
    paid_days = 0.0
    overflow_lop_days = 0.0
    yearly_available = 0.0
    monthly_available = None

    if leave_type.code == "LOP" or not leave_type.is_paid:
        overflow_lop_days = requested_days
    else:
        bal = db.query(HRLeaveBalance).filter(
            HRLeaveBalance.employee_id == employee_id,
            HRLeaveBalance.leave_type_id == leave_type_id,
            HRLeaveBalance.year == from_date.year,
        ).first()
        yearly_available = max(0.0, float((bal.allocated_days - bal.used_days) if bal else 0.0))

        available = yearly_available
        if bal and bal.monthly_limit and bal.monthly_limit > 0:
            month_start = date(from_date.year, from_date.month, 1)
            _, last_d = calendar.monthrange(from_date.year, from_date.month)
            month_end = date(from_date.year, from_date.month, last_d)
            month_reqs = db.query(HRLeaveRequest).filter(
                HRLeaveRequest.employee_id == employee_id,
                HRLeaveRequest.leave_type_id == leave_type_id,
                HRLeaveRequest.status.in_(["approved", "auto_approved", "pending"]),
                HRLeaveRequest.from_date <= month_end,
                HRLeaveRequest.to_date >= month_start,
            ).all()
            used_month = sum(0.5 if r.is_half_day else float(r.total_days or 0) for r in month_reqs)
            monthly_available = max(0.0, float(bal.monthly_limit) - used_month)
            available = min(yearly_available, monthly_available)

        if available >= requested_days:
            paid_days = requested_days
        else:
            lop_overflow = bool(get_hr_config(db, "lop_overflow", True))
            if not lop_overflow:
                warnings.append(
                    f"Insufficient {leave_type.name} balance (Available: {available:g}d, Required: {requested_days:g}d)."
                )
                paid_days = available
                overflow_lop_days = max(0.0, requested_days - available)
            else:
                paid_days = available
                overflow_lop_days = max(0.0, requested_days - available)
                warnings.append(
                    f"Insufficient {leave_type.name} balance ({available:g}d available). "
                    f"Request will auto-split: {paid_days:g}d {leave_type.code} + {overflow_lop_days:g}d LOP."
                )

    # Sandwich rule simulation across weekly offs inside or adjacent to the range
    enable_sandwich = bool(get_hr_config(db, "enable_sandwich_highlight", True))
    auto_deduct_sandwich = bool(get_hr_config(db, "auto_deduct_sandwich", False))
    sandwich_dates: List[str] = []

    if enable_sandwich and requested_days > 0:
        scan_start = from_date - timedelta(days=1)
        scan_end = to_date + timedelta(days=1)
        d = scan_start
        while d <= scan_end:
            is_weekly_off = _DAY_NAMES[d.weekday()] not in working_days_cfg
            is_holiday = d in holiday_map
            if is_weekly_off and not is_holiday:
                prev_d = d - timedelta(days=1)
                next_d = d + timedelta(days=1)
                if _is_day_covered_by_leave_or_absent(
                    db, employee_id, prev_d, from_date, to_date, working_days_cfg, holiday_map
                ) and _is_day_covered_by_leave_or_absent(
                    db, employee_id, next_d, from_date, to_date, working_days_cfg, holiday_map
                ):
                    sandwich_dates.append(str(d))
            d += timedelta(days=1)

    sandwich_lop_days = float(len(sandwich_dates)) if auto_deduct_sandwich else 0.0
    if sandwich_dates:
        if auto_deduct_sandwich:
            warnings.append(
                f"Sandwich rule applies on {', '.join(sandwich_dates)}: "
                f"{sandwich_lop_days:g} additional day(s) will be counted as Sandwich LOP."
            )
        else:
            warnings.append(
                f"Potential sandwich day(s) detected on {', '.join(sandwich_dates)} "
                "(auto-deduct is currently off, subject to HR sandwich review)."
            )

    # Approval routing
    approver_name = None
    if emp.manager_id:
        mgr = db.query(HREmployee).filter(HREmployee.id == emp.manager_id).first()
        approver_name = mgr.name if mgr else None
    auto_approve_hours = get_hr_config(db, "leave_auto_approve_hours", 6)

    lop_overflow_enabled = bool(get_hr_config(db, "lop_overflow", True))
    has_blocking_balance_error = (
        leave_type.is_paid
        and leave_type.code != "LOP"
        and not lop_overflow_enabled
        and overflow_lop_days > 0
    )
    eligible = (requested_days > 0) and (len(overlap_list) == 0) and (not has_blocking_balance_error)

    return {
        "eligible": eligible,
        "employee_id": employee_id,
        "employee_name": emp.name,
        "leave_type_id": leave_type.id,
        "leave_type_code": leave_type.code,
        "leave_type_name": leave_type.name,
        "from_date": str(from_date),
        "to_date": str(to_date),
        "is_half_day": is_half_day,
        "half_day_session": half_day_session if is_half_day else None,
        "requested_working_days": requested_days,
        "paid_days_deducted": paid_days,
        "overflow_lop_days": overflow_lop_days,
        "sandwich_dates": sandwich_dates,
        "sandwich_lop_days": sandwich_lop_days,
        "total_expected_lop_days": overflow_lop_days + sandwich_lop_days,
        "yearly_available_before": yearly_available,
        "monthly_available_before": monthly_available,
        "holidays_in_range": holidays_in_range,
        "weekly_offs_in_range": weekly_offs_in_range,
        "overlaps": overlap_list,
        "requires_approval": True,
        "approver_id": emp.manager_id,
        "approver_name": approver_name or "HR / Auto-Approval Queue",
        "auto_approve_hours": auto_approve_hours,
        "warnings": warnings,
    }
