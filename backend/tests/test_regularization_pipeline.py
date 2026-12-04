from datetime import date
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.hr_models import (
    HRAttendanceRecord,
    HRConfig,
    HREmployee,
    HRLeaveBalance,
    HRLeaveType,
    HRNotification,
    HRPayrollRecord,
)
from app.leave_assistant_models import HRRegularizationNudge
from app.models import User
from app.services.regularization_service import (
    run_10day_absent_scan,
    run_month_end_payroll_pipeline,
)


def _setup_pipeline_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    u_admin = User(name="HR Admin", email="hr@test.com", password_hash="x", is_superadmin=True, is_active=True)
    u_emp = User(name="Ramesh", email="ramesh@test.com", password_hash="x", is_active=True)
    db.add_all([u_admin, u_emp])
    db.flush()

    emp = HREmployee(
        employee_id="EMP101",
        name="Ramesh",
        email="ramesh@test.com",
        user_id=u_emp.id,
        basic_salary=30000,
        is_active=True,
    )
    db.add(emp)
    db.flush()

    cl = HRLeaveType(name="Casual Leave", code="CL", is_paid=True, is_active=True)
    sl = HRLeaveType(name="Sick Leave", code="SL", is_paid=True, is_active=True)
    db.add_all([cl, sl])
    db.flush()

    db.add(HRLeaveBalance(employee_id=emp.id, leave_type_id=cl.id, year=2026, allocated_days=12, used_days=2))
    db.add(HRLeaveBalance(employee_id=emp.id, leave_type_id=sl.id, year=2026, allocated_days=8, used_days=1))

    # Absent on Dec 3 and Dec 4, 2026 (within P1: Dec 1-10)
    db.add(HRAttendanceRecord(employee_id=emp.id, date=date(2026, 12, 3), status="absent"))
    db.add(HRAttendanceRecord(employee_id=emp.id, date=date(2026, 12, 4), status="absent"))

    db.add(HRConfig(key="working_days", value=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]))
    db.add(HRConfig(key="hr_payroll_report_emails", value="hr@test.com"))
    db.commit()
    return db, u_admin, u_emp, emp


def test_10day_absent_scan_creates_nudge_once_without_mutating_attendance():
    db, _, u_emp, emp = _setup_pipeline_db()

    res1 = run_10day_absent_scan(db, as_of_date=date(2026, 12, 10))
    assert res1["nudges_created"] == 1
    assert res1["details"][0]["absent_dates"] == ["2026-12-03", "2026-12-04"]
    assert res1["details"][0]["balances"]["CL"] == 10.0
    assert res1["details"][0]["balances"]["SL"] == 7.0

    # Attendance must remain untouched ("absent")
    rec = db.query(HRAttendanceRecord).filter(
        HRAttendanceRecord.employee_id == emp.id,
        HRAttendanceRecord.date == date(2026, 12, 3),
    ).first()
    assert rec.status == "absent"
    assert db.query(HRNotification).filter(HRNotification.user_id == u_emp.id).count() == 1

    # Re-running in same period does not duplicate
    res2 = run_10day_absent_scan(db, as_of_date=date(2026, 12, 10))
    assert res2["nudges_created"] == 0
    assert db.query(HRRegularizationNudge).count() == 1


def test_month_end_draft_payroll_and_hr_email():
    db, u_admin, _, emp = _setup_pipeline_db()

    with patch("app.utils.email_service.send_email") as mock_send:
        res = run_month_end_payroll_pipeline(
            db, month=12, year=2026, triggered_by_user=u_admin, send_hr_email=True
        )

    assert res["draft_count"] == 1
    assert "sent to hr@test.com" in res["email_status"]
    assert mock_send.called
    kwargs = mock_send.call_args.kwargs
    assert kwargs["to_email"] == "hr@test.com"
    assert kwargs["attachment_filename"] == "payroll_2026_12.xlsx"
    assert len(kwargs["attachment_bytes"]) > 100

    pr = db.query(HRPayrollRecord).filter(HRPayrollRecord.employee_id == emp.id).first()
    assert pr is not None
    assert pr.status == "draft"
