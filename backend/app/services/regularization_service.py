"""
10-Day Attendance Regularization Scanner & Month-End Draft Payroll Pipeline.
Reuses existing Omni ERP attendance, payroll, report, and email functions without modifying them.
"""
import asyncio
import calendar
from datetime import date, datetime, timedelta
import uuid
from typing import Any, Dict, List, Optional
from sqlalchemy import extract
from sqlalchemy.orm import Session

from app.hr_models import (
    HRAttendanceRecord,
    HRArrearRecord,
    HREmployee,
    HRLeaveBalance,
    HRLeaveRequest,
    HRLeaveType,
    HRNotification,
    HROnDutyRequest,
    HRPayrollRecord,
)
from app.leave_assistant_models import (
    HRLeaveAssistantAudit,
    HRLeaveAssistantMessage,
    HRLeaveAssistantSession,
    HRRegularizationNudge,
)
from app.models import User
from app.routers.hr_config import get_hr_config


def _period_window(as_of: date):
    """Return (period_key, window_start, window_end) for the 10-day cycle containing as_of."""
    day = as_of.day
    _, last_day = calendar.monthrange(as_of.year, as_of.month)
    ym = f"{as_of.year}-{str(as_of.month).zfill(2)}"
    if day <= 10:
        return f"{ym}-P1", date(as_of.year, as_of.month, 1), as_of
    if day <= 20:
        return f"{ym}-P2", date(as_of.year, as_of.month, 11), as_of
    return f"{ym}-P3", date(as_of.year, as_of.month, 21), min(as_of, date(as_of.year, as_of.month, last_day))


def get_unregularized_absents(
    db: Session,
    employee_id: int,
    from_date: date,
    to_date: date,
) -> List[str]:
    """Find dates marked absent/sandwich_lop with no covering Leave or On-Duty request."""
    recs = (
        db.query(HRAttendanceRecord)
        .filter(
            HRAttendanceRecord.employee_id == employee_id,
            HRAttendanceRecord.date >= from_date,
            HRAttendanceRecord.date <= to_date,
            HRAttendanceRecord.status.in_(["absent", "sandwich_lop"]),
        )
        .order_by(HRAttendanceRecord.date)
        .all()
    )
    if not recs:
        return []

    leaves = db.query(HRLeaveRequest).filter(
        HRLeaveRequest.employee_id == employee_id,
        HRLeaveRequest.status.in_(["pending", "approved", "auto_approved"]),
        HRLeaveRequest.from_date <= to_date,
        HRLeaveRequest.to_date >= from_date,
    ).all()
    onduties = db.query(HROnDutyRequest).filter(
        HROnDutyRequest.employee_id == employee_id,
        HROnDutyRequest.status.in_(["pending", "approved", "auto_approved"]),
        HROnDutyRequest.date >= from_date,
        HROnDutyRequest.date <= to_date,
    ).all()
    od_dates = {o.date for o in onduties}

    unregularized: List[str] = []
    for r in recs:
        if r.date in od_dates:
            continue
        covered = any(lv.from_date <= r.date <= lv.to_date for lv in leaves)
        if not covered:
            unregularized.append(str(r.date))
    return unregularized


def get_paid_leave_snapshot(db: Session, employee_id: int, year: int) -> Dict[str, float]:
    """Return remaining days by leave code (CL, SL, PL, etc.) for active paid leave types."""
    balances = (
        db.query(HRLeaveBalance)
        .join(HRLeaveType, HRLeaveBalance.leave_type_id == HRLeaveType.id)
        .filter(
            HRLeaveBalance.employee_id == employee_id,
            HRLeaveBalance.year == year,
            HRLeaveType.is_paid == True,
            HRLeaveType.is_active == True,
            HRLeaveType.code.notin_(["LOP", "PERM"]),
        )
        .all()
    )
    snapshot: Dict[str, float] = {}
    for bal in balances:
        if bal.leave_type:
            rem = max(0.0, float((bal.allocated_days or 0) - (bal.used_days or 0)))
            snapshot[bal.leave_type.code] = round(rem, 2)
    return snapshot


def run_10day_absent_scan(db: Session, as_of_date: Optional[date] = None) -> Dict[str, Any]:
    """
    Scan active employees for unregularized absents in the current 10-day window.
    Creates at most one HRRegularizationNudge + pre-seeded Assistant session per period.
    Never modifies attendance or leave balances silently.
    """
    today = as_of_date or date.today()
    period_key, win_start, win_end = _period_window(today)
    employees = db.query(HREmployee).filter(HREmployee.is_active == True).all()

    nudges_created = 0
    employees_scanned = 0
    details: List[Dict[str, Any]] = []

    for emp in employees:
        employees_scanned += 1
        existing_nudge = db.query(HRRegularizationNudge).filter(
            HRRegularizationNudge.employee_id == emp.id,
            HRRegularizationNudge.period_key == period_key,
        ).first()
        if existing_nudge:
            continue

        absent_dates = get_unregularized_absents(db, emp.id, win_start, win_end)
        if not absent_dates:
            continue

        balances = get_paid_leave_snapshot(db, emp.id, today.year)
        total_paid = sum(balances.values())
        bal_summary = ", ".join(f"{k}: {v:g}d" for k, v in balances.items() if v > 0) or "No paid leave left"

        session_id = str(uuid.uuid4())
        user_id = emp.user_id
        if user_id:
            sess = HRLeaveAssistantSession(
                id=session_id,
                employee_id=emp.id,
                user_id=user_id,
                session_type="regularization_nudge",
                title=f"Absent Regularization ({period_key})",
            )
            db.add(sess)
            db.flush()

            msg_text = (
                f"Hi {emp.name}, you have {len(absent_dates)} unregularized absent day(s) "
                f"({', '.join(absent_dates)}). Your available paid leave balances are: {bal_summary}. "
                + (
                    "Would you like to apply paid leave (CL/SL/PL) or On-Duty to avoid LOP, "
                    "or flag a biometric miss to HR?"
                    if total_paid > 0
                    else "Would you like to apply On-Duty or flag a biometric miss to HR?"
                )
            )
            db.add(
                HRLeaveAssistantMessage(
                    session_id=session_id,
                    role="assistant",
                    content=msg_text,
                    structured_payload={
                        "type": "regularization_card",
                        "period_key": period_key,
                        "absent_dates": absent_dates,
                        "balances": balances,
                    },
                )
            )

        nudge = HRRegularizationNudge(
            employee_id=emp.id,
            period_key=period_key,
            absent_dates=absent_dates,
            suggested_balances=balances,
            status="pending",
            session_id=session_id if user_id else None,
        )
        db.add(nudge)
        db.flush()

        if user_id:
            db.add(
                HRNotification(
                    user_id=user_id,
                    title="Attendance Regularization Reminder",
                    message=(
                        f"You have {len(absent_dates)} absent day(s) ({', '.join(absent_dates)}). "
                        f"Open Leave Assistant to apply leave ({bal_summary}) and avoid LOP."
                    ),
                    reference_type="leave_assistant",
                    reference_id=nudge.id,
                )
            )
            db.add(
                HRLeaveAssistantAudit(
                    session_id=session_id,
                    employee_id=emp.id,
                    user_id=user_id,
                    action_type="regularization_nudge",
                    request_payload={"period_key": period_key, "absent_dates": absent_dates},
                    preview_result={"balances": balances},
                )
            )
            try:
                from app.utils.push_service import send_push_to_user

                send_push_to_user(
                    user_id,
                    "Attendance Regularization Reminder",
                    f"{len(absent_dates)} absent day(s) need action to avoid LOP.",
                    "leave_assistant",
                    nudge.id,
                    db,
                )
            except Exception:
                pass

        nudges_created += 1
        details.append({
            "employee_id": emp.id,
            "employee_name": emp.name,
            "absent_dates": absent_dates,
            "balances": balances,
        })

    db.commit()
    return {
        "period_key": period_key,
        "window_start": str(win_start),
        "window_end": str(win_end),
        "employees_scanned": employees_scanned,
        "nudges_created": nudges_created,
        "details": details,
    }


def get_month_end_readiness(db: Session, month: int, year: int) -> Dict[str, Any]:
    """Summarize unresolved absents, pending approvals, and open nudges for a month."""
    _, last_day = calendar.monthrange(year, month)
    m_start = date(year, month, 1)
    m_end = date(year, month, last_day)

    active_emps = db.query(HREmployee).filter(HREmployee.is_active == True).all()
    employees_with_absents = []
    for emp in active_emps:
        abs_dates = get_unregularized_absents(db, emp.id, m_start, m_end)
        if abs_dates:
            employees_with_absents.append({
                "employee_id": emp.id,
                "employee_code": emp.employee_id,
                "employee_name": emp.name,
                "absent_dates": abs_dates,
                "balances": get_paid_leave_snapshot(db, emp.id, year),
            })

    pending_leaves = (
        db.query(HRLeaveRequest)
        .filter(
            HRLeaveRequest.status == "pending",
            HRLeaveRequest.from_date <= m_end,
            HRLeaveRequest.to_date >= m_start,
        )
        .count()
    )
    pending_onduty = (
        db.query(HROnDutyRequest)
        .filter(
            HROnDutyRequest.status == "pending",
            HROnDutyRequest.date >= m_start,
            HROnDutyRequest.date <= m_end,
        )
        .count()
    )
    open_nudges = (
        db.query(HRRegularizationNudge)
        .filter(
            HRRegularizationNudge.period_key.like(f"{year}-{str(month).zfill(2)}-%"),
            HRRegularizationNudge.status == "pending",
        )
        .count()
    )

    return {
        "month": month,
        "year": year,
        "total_active_employees": len(active_emps),
        "employees_with_unregularized_absents": len(employees_with_absents),
        "unregularized_details": employees_with_absents,
        "pending_leave_approvals": pending_leaves,
        "pending_onduty_approvals": pending_onduty,
        "open_regularization_nudges": open_nudges,
        "ready_for_finalization": (
            len(employees_with_absents) == 0 and pending_leaves == 0 and pending_onduty == 0
        ),
    }


def _collect_streaming_bytes(resp) -> bytes:
    async def _read():
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk if isinstance(chunk, (bytes, bytearray)) else chunk.encode("utf-8"))
        return b"".join(chunks)

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor() as pool:
            return pool.submit(asyncio.run, _read()).result()
    return asyncio.run(_read())


def run_month_end_payroll_pipeline(
    db: Session,
    month: int,
    year: int,
    triggered_by_user: Optional[User] = None,
    send_hr_email: bool = True,
) -> Dict[str, Any]:
    """
    Month-end pipeline:
    1. Check readiness (unresolved absents & pending approvals)
    2. Recompute attendance for the month (reusing hr_attendance.compute_record)
    3. Generate Draft HRPayrollRecord rows (reusing hr_payroll._calculate_payroll)
    4. Export Payroll Statement Excel (reusing hr_reports.payroll_export_excel) & email HR
    """
    from app.routers.hr_attendance import compute_record
    from app.routers.hr_payroll import (
        _calculate_payroll,
        _revert_auto_consumed_leaves,
    )
    from app.routers.hr_reports import payroll_export_excel

    readiness = get_month_end_readiness(db, month, year)
    _, last_day = calendar.monthrange(year, month)
    today = date.today()

    employees = db.query(HREmployee).filter(HREmployee.is_active == True).all()

    # 2. Recompute month attendance up to today
    for emp in employees:
        for d in range(1, last_day + 1):
            dt = date(year, month, d)
            if dt <= today:
                compute_record(db, emp.id, dt)
    db.commit()

    # 3. Generate Draft Payroll (skip finalized)
    draft_count = 0
    skipped_finalized = 0
    total_net_salary = 0.0
    total_lop_days = 0.0

    for emp in employees:
        existing = db.query(HRPayrollRecord).filter(
            HRPayrollRecord.employee_id == emp.id,
            HRPayrollRecord.month == month,
            HRPayrollRecord.year == year,
        ).first()
        if existing and existing.status == "finalized":
            skipped_finalized += 1
            total_net_salary += float(existing.net_salary or 0)
            total_lop_days += float(existing.lop_days or 0)
            continue

        arrears_held = db.query(HRArrearRecord).filter(
            HRArrearRecord.employee_id == emp.id,
            HRArrearRecord.held_month == month,
            HRArrearRecord.held_year == year,
            HRArrearRecord.status.in_(["held", "one_time"]),
        ).all()
        held_list = [(float(a.amount_held or 0), a.remarks, a.status) for a in arrears_held]

        arrears_paid = db.query(HRArrearRecord).filter(
            HRArrearRecord.employee_id == emp.id,
            HRArrearRecord.paid_in_month == month,
            HRArrearRecord.paid_in_year == year,
            HRArrearRecord.status == "paid",
        ).all()
        paid_list = [(float(a.amount_held or 0), a.remarks, a.held_month, a.held_year) for a in arrears_paid]

        if existing:
            _revert_auto_consumed_leaves(db, existing)
            db.flush()

        calc = _calculate_payroll(db, emp, month, year, None, held_list, paid_list)
        calc.pop("lop_alert", None)
        auto_consumed = calc.pop("auto_consumed", [])
        if "components_breakdown" in calc and isinstance(calc["components_breakdown"], dict):
            bd = dict(calc["components_breakdown"])
            bd["auto_consumed_leaves"] = auto_consumed
            calc["components_breakdown"] = bd

        if existing:
            for k, v in calc.items():
                setattr(existing, k, v)
            existing.status = "draft"
            existing.updated_at = datetime.utcnow()
        else:
            db.add(HRPayrollRecord(employee_id=emp.id, year=year, month=month, status="draft", **calc))

        draft_count += 1
        total_net_salary += float(calc.get("net_salary") or 0)
        total_lop_days += float(calc.get("lop_days") or 0)

    db.commit()

    # 4. Build Payroll Statement Excel & email HR
    hr_emails_raw = get_hr_config(db, "hr_payroll_report_emails", "") or ""
    recipients = [e.strip() for e in str(hr_emails_raw).split(",") if "@" in e.strip()]
    email_status = "skipped (no HR report email configured)"

    if send_hr_email and recipients:
        try:
            actor = triggered_by_user or db.query(User).filter(User.is_superadmin == True).first()
            excel_resp = payroll_export_excel(month=month, year=year, branch_id=None, db=db, current_user=actor)
            excel_bytes = _collect_streaming_bytes(excel_resp)
            filename = f"payroll_{year}_{str(month).zfill(2)}.xlsx"

            from app.utils.email_service import send_email

            body_html = f"""
            <h3>Month-End Draft Payroll Statement ({month:02d}/{year})</h3>
            <p>Here is the automated Draft Payroll Statement for your review and finalization in Omni ERP.</p>
            <ul>
              <li><strong>Draft Payrolls Computed:</strong> {draft_count} (Skipped Finalized: {skipped_finalized})</li>
              <li><strong>Total Net Salary:</strong> {total_net_salary:,.2f}</li>
              <li><strong>Total LOP Days:</strong> {total_lop_days:g}</li>
              <li><strong>Employees with Unregularized Absents:</strong> {readiness['employees_with_unregularized_absents']}</li>
              <li><strong>Pending Leave / On-Duty Approvals:</strong> {readiness['pending_leave_approvals']} / {readiness['pending_onduty_approvals']}</li>
            </ul>
            <p>Please review the attached Excel statement and finalize payroll under <strong>HR &rarr; Payroll</strong>.</p>
            """
            send_email(
                db=db,
                to_email=recipients[0],
                cc_emails=recipients[1:] if len(recipients) > 1 else None,
                subject=f"HR Payroll Statement (Draft) - {month:02d}/{year}",
                body_html=body_html,
                attachment_bytes=excel_bytes,
                attachment_filename=filename,
            )
            email_status = f"sent to {', '.join(recipients)}"
        except Exception as exc:
            email_status = f"failed: {exc}"

    if triggered_by_user:
        db.add(
            HRLeaveAssistantAudit(
                user_id=triggered_by_user.id,
                action_type="month_end_payroll_draft",
                request_payload={"month": month, "year": year},
                preview_result={
                    "draft_count": draft_count,
                    "skipped_finalized": skipped_finalized,
                    "total_net_salary": round(total_net_salary, 2),
                    "total_lop_days": total_lop_days,
                    "email_status": email_status,
                    "readiness": {
                        "unregularized_absents": readiness["employees_with_unregularized_absents"],
                        "pending_leaves": readiness["pending_leave_approvals"],
                        "pending_onduty": readiness["pending_onduty_approvals"],
                    },
                },
            )
        )
        db.commit()

    return {
        "month": month,
        "year": year,
        "draft_count": draft_count,
        "skipped_finalized": skipped_finalized,
        "total_net_salary": round(total_net_salary, 2),
        "total_lop_days": total_lop_days,
        "email_status": email_status,
        "readiness": readiness,
    }
