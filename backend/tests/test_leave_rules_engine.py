from datetime import date
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Branch, User
from app.hr_models import (
    HRConfig,
    HREmployee,
    HRHoliday,
    HRLeaveBalance,
    HRLeaveRequest,
    HRLeaveType,
)
from app.leave_assistant_models import *  # noqa
from app.services.leave_rules_engine import preview_leave


def _setup_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    branch = Branch(name="HQ", code="HQ")
    db.add(branch)
    db.flush()

    mgr = HREmployee(employee_id="EMP000", name="Manager One", branch_id=branch.id, is_active=True)
    db.add(mgr)
    db.flush()

    emp = HREmployee(
        employee_id="EMP001",
        name="Alice",
        branch_id=branch.id,
        manager_id=mgr.id,
        is_active=True,
    )
    db.add(emp)
    db.flush()

    cl = HRLeaveType(name="Casual Leave", code="CL", is_paid=True, is_active=True)
    lop = HRLeaveType(name="Leave Without Pay", code="LOP", is_paid=False, is_active=True)
    db.add_all([cl, lop])
    db.flush()

    db.add(
        HRLeaveBalance(
            employee_id=emp.id,
            leave_type_id=cl.id,
            year=2026,
            allocated_days=6.0,
            used_days=4.0,
            monthly_limit=2.0,
        )
    )
    db.add(HRConfig(key="working_days", value=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]))
    db.add(HRConfig(key="lop_overflow", value=True))
    db.add(HRConfig(key="enable_sandwich_highlight", value=True))
    db.add(HRConfig(key="auto_deduct_sandwich", value=True))
    db.commit()
    return db, emp, cl


def test_preview_excludes_holiday_and_sunday():
    db, emp, cl = _setup_db()
    # 2026-12-07 is Mon, 2026-12-08 is Tue (holiday), 2026-12-09 is Wed
    db.add(HRHoliday(name="Festival", date=date(2026, 12, 8), is_active=True))
    db.commit()

    res = preview_leave(db, emp.id, cl.id, date(2026, 12, 7), date(2026, 12, 9))
    assert res["eligible"] is True
    assert res["requested_working_days"] == 2.0
    assert res["paid_days_deducted"] == 2.0
    assert res["overflow_lop_days"] == 0.0
    assert len(res["holidays_in_range"]) == 1
    assert res["approver_name"] == "Manager One"


def test_preview_sandwich_rule_saturday_to_monday():
    db, emp, cl = _setup_db()
    # 2026-12-05 is Sat, 2026-12-06 is Sun (weekly off), 2026-12-07 is Mon
    res = preview_leave(db, emp.id, cl.id, date(2026, 12, 5), date(2026, 12, 7))
    assert res["requested_working_days"] == 2.0
    assert "2026-12-06" in res["sandwich_dates"]
    assert res["sandwich_lop_days"] == 1.0
    assert res["total_expected_lop_days"] == 1.0


def test_preview_lop_overflow_split_and_overlap_block():
    db, emp, cl = _setup_db()
    # Employee has 2.0 CL remaining, asks for 3 working days (Thu, Fri, Sat)
    res = preview_leave(db, emp.id, cl.id, date(2026, 12, 10), date(2026, 12, 12))
    assert res["eligible"] is True
    assert res["paid_days_deducted"] == 2.0
    assert res["overflow_lop_days"] == 1.0

    # Add overlapping request -> preview must mark eligible=False
    db.add(
        HRLeaveRequest(
            reference="LV00001",
            employee_id=emp.id,
            leave_type_id=cl.id,
            from_date=date(2026, 12, 11),
            to_date=date(2026, 12, 11),
            total_days=1.0,
            status="pending",
        )
    )
    db.commit()

    res2 = preview_leave(db, emp.id, cl.id, date(2026, 12, 10), date(2026, 12, 12))
    assert res2["eligible"] is False
    assert len(res2["overlaps"]) == 1
