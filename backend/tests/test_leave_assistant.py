from datetime import date
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.auth import get_allowed_employee_ids, get_hr_access_context
from app.database import Base
from app.hr_models import HRConfig, HREmployee, HRLeaveBalance, HRLeaveRequest, HRLeaveType, HRNotification
from app.leave_assistant_models import HRLeaveAssistantAudit
from app.models import Role, User
from app.services.leave_assistant_service import confirm_and_submit, handle_chat
from app.services.leave_rules_engine import preview_leave
from app.services.llm_provider import LLMUnavailableError
from app.services.policy_rag import activate_policy, ingest_policy, search_active_policy


def _setup_assistant_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    db = Session()

    emp_role = Role(
        name="Employee",
        permissions={
            "modules": {
                "hr": {
                    "enabled": True,
                    "scope": "own",
                    "menus": {"/hr/leave-assistant": {"read": True, "create": True}},
                }
            }
        },
    )
    mgr_role = Role(
        name="Manager",
        permissions={
            "modules": {
                "hr": {
                    "enabled": True,
                    "scope": "team",
                    "menus": {"/hr/leave-assistant": {"read": True, "create": True}},
                }
            }
        },
    )
    readonly_role = Role(
        name="ReadOnly",
        permissions={
            "modules": {
                "hr": {
                    "enabled": True,
                    "scope": "own",
                    "menus": {"/hr/leave-assistant": {"read": True, "create": False}},
                }
            }
        },
    )
    db.add_all([emp_role, mgr_role, readonly_role])
    db.flush()

    u_mgr = User(name="Boss", email="boss@test.com", password_hash="x", role_id=mgr_role.id, is_active=True)
    u_alice = User(name="Alice", email="alice@test.com", password_hash="x", role_id=emp_role.id, is_active=True)
    u_bob = User(name="Bob", email="bob@test.com", password_hash="x", role_id=readonly_role.id, is_active=True)
    db.add_all([u_mgr, u_alice, u_bob])
    db.flush()

    e_mgr = HREmployee(employee_id="E001", name="Boss", user_id=u_mgr.id, is_active=True)
    db.add(e_mgr)
    db.flush()
    e_alice = HREmployee(employee_id="E002", name="Alice", user_id=u_alice.id, manager_id=e_mgr.id, is_active=True)
    e_bob = HREmployee(employee_id="E003", name="Bob", user_id=u_bob.id, is_active=True)
    db.add_all([e_alice, e_bob])
    db.flush()

    cl = HRLeaveType(name="Casual Leave", code="CL", is_paid=True, is_active=True)
    db.add(cl)
    db.flush()
    db.add(HRLeaveBalance(employee_id=e_alice.id, leave_type_id=cl.id, year=2026, allocated_days=12, used_days=2))
    db.add(HRConfig(key="leave_assistant_enabled", value=True))
    db.add(HRConfig(key="leave_assistant_preview_enabled", value=True))
    db.add(HRConfig(key="leave_assistant_submit_enabled", value=True))
    db.commit()
    return db, u_mgr, u_alice, u_bob, e_mgr, e_alice, e_bob, cl


def test_rbac_scopes_and_read_create_only():
    db, u_mgr, u_alice, u_bob, e_mgr, e_alice, e_bob, _ = _setup_assistant_db()

    ctx_alice = get_hr_access_context(u_alice, db)
    assert ctx_alice.scope == "own"
    assert ctx_alice.can_read is True
    assert ctx_alice.can_create is True
    assert ctx_alice.can_edit_ai is False
    assert get_allowed_employee_ids(ctx_alice, db) == {e_alice.id}

    ctx_mgr = get_hr_access_context(u_mgr, db)
    assert ctx_mgr.scope == "team"
    assert get_allowed_employee_ids(ctx_mgr, db) == {e_mgr.id, e_alice.id}
    assert e_bob.id not in get_allowed_employee_ids(ctx_mgr, db)

    ctx_bob = get_hr_access_context(u_bob, db)
    assert ctx_bob.can_read is True
    assert ctx_bob.can_create is False


def test_policy_version_activation_and_search():
    db, *_ = _setup_assistant_db()
    p1 = ingest_policy(
        db,
        title="Leave Policy",
        version="1.0",
        effective_date=date(2026, 1, 1),
        raw_content="# Sandwich Rule\nOld rule says 2 days.",
        activate=True,
    )
    p2 = ingest_policy(
        db,
        title="Leave Policy",
        version="2.0",
        effective_date=date(2026, 6, 1),
        raw_content="# Sandwich Rule\nNew rule says Sunday between absent Sat and Mon counts as LOP.",
        activate=False,
    )
    res1 = search_active_policy(db, "sandwich")
    assert res1["policy"]["version"] == "1.0"

    activate_policy(db, p2.id)
    res2 = search_active_policy(db, "sandwich")
    assert res2["policy"]["version"] == "2.0"
    assert "Sunday" in res2["passages"][0]["content"]


def test_confirm_idempotency_and_manager_notification():
    db, u_mgr, u_alice, _, e_mgr, e_alice, _, cl = _setup_assistant_db()
    ctx_alice = get_hr_access_context(u_alice, db)

    prev = preview_leave(db, e_alice.id, cl.id, date(2026, 12, 14), date(2026, 12, 14))
    audit = HRLeaveAssistantAudit(
        employee_id=e_alice.id,
        user_id=u_alice.id,
        action_type="preview",
        preview_result=prev,
        confirmation_status="pending",
    )
    db.add(audit)
    db.commit()

    r1 = confirm_and_submit(
        db,
        ctx_alice,
        action="confirm_leave",
        idempotency_key="idem-123",
        preview_audit_id=audit.id,
        reason="Personal work",
    )
    assert r1["status"] == "submitted"
    req_id = r1["leave_request_id"]

    # Duplicate submit with same key must NOT create a second leave request
    r2 = confirm_and_submit(
        db,
        ctx_alice,
        action="confirm_leave",
        idempotency_key="idem-123",
        preview_audit_id=audit.id,
    )
    assert r2["status"] == "already_submitted"
    assert r2["leave_request_id"] == req_id
    assert db.query(HRLeaveRequest).count() == 1

    req = db.query(HRLeaveRequest).filter(HRLeaveRequest.id == req_id).first()
    assert req.l1_approver_id == e_mgr.id
    mgr_notifs = db.query(HRNotification).filter(HRNotification.user_id == u_mgr.id).all()
    assert len(mgr_notifs) == 1


def test_llm_outage_safe_fallback():
    db, _, u_alice, *_ = _setup_assistant_db()
    ctx_alice = get_hr_access_context(u_alice, db)

    with patch("app.services.leave_assistant_service.run_tool_chat", side_effect=LLMUnavailableError("timeout")):
        res = handle_chat(db, ctx_alice, None, "What is my balance?")
    assert "cannot reach the AI service" in res["reply"]
    assert db.query(HRLeaveRequest).count() == 0
