from datetime import date
from fastapi import HTTPException
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Branch, User
from app.routers.hr_holidays import (
    HolidayCreate,
    HolidayUpdate,
    create_holiday,
    delete_holiday,
    list_holidays,
    update_holiday,
)


def _setup_holiday_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    admin = User(name="HR Admin", email="admin@test.com", password_hash="x", is_superadmin=True, is_active=True)
    emp_user = User(name="Employee", email="emp@test.com", password_hash="x", is_superadmin=False, is_active=True)
    branch = Branch(name="Chennai", code="CHN")
    db.add_all([admin, emp_user, branch])
    db.commit()
    return db, admin, emp_user, branch


def test_update_holiday_clears_branch_to_all_branches():
    db, admin, _, branch = _setup_holiday_db()

    created = create_holiday(
        HolidayCreate(name="Pongal", date=date(2026, 1, 14), branch_id=branch.id, holiday_type="national"),
        db=db,
        current_user=admin,
    )
    assert created["branch_id"] == branch.id
    assert created["branch_name"] == "Chennai"

    updated = update_holiday(
        created["id"],
        HolidayUpdate(name="Pongal", date=date(2026, 1, 15), branch_id=""),
        db=db,
        current_user=admin,
    )
    assert updated["date"] == "2026-01-15"
    assert updated["branch_id"] is None
    assert updated["branch_name"] == "All Branches"


def test_list_holidays_supports_month_and_admin_guard():
    db, admin, emp_user, _ = _setup_holiday_db()

    create_holiday(HolidayCreate(name="New Year", date=date(2026, 1, 1)), db=db, current_user=admin)
    create_holiday(HolidayCreate(name="Christmas", date=date(2026, 12, 25)), db=db, current_user=admin)

    dec = list_holidays(year=2026, month=12, db=db, current_user=emp_user)
    assert len(dec) == 1
    assert dec[0]["name"] == "Christmas"

    with pytest.raises(HTTPException) as exc:
        create_holiday(HolidayCreate(name="Test", date=date(2026, 5, 1)), db=db, current_user=emp_user)
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        delete_holiday(1, db=db, current_user=emp_user)
    assert exc2.value.status_code == 403
