from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from app.database import engine, Base
from fastapi.staticfiles import StaticFiles
import os
from app.routers import auth, users, branches, departments, roles, modules, crm, installation, installationlayout, service, studio, dashboard, audit, warranty, crm_layout, forms, konwertcare, issue_matrix, admin, admin_settings, tasks
from app.routers import hr_employees, hr_shifts, hr_holidays, hr_leave, hr_onduty, hr_attendance, hr_biometric, hr_reports, hr_payroll, hr_notifications, hr_salary_templates, hr_salary_components, hr_config, hr_push_subscriptions, hr_lop_rules, hr_leave_ledger, hr_permission, hr_leave_assistant
from app.routers import bank
from app.routers import finance
from app.routers import expenses
from app.routers import notifications
from app.routers import public_approvals
from app.hr_models import *  # register HR models with Base
from app.leave_assistant_models import *  # register Leave Assistant models with Base
from app.bank_models import *  # register Bank models with Base
from app.expense_models import *  # register Expense models with Base
from app.hr_scheduler import start_scheduler


app = FastAPI(title="OmniERP API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://app.konwertindiamotors.com"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

try:
    from patch_db import patch_db
    patch_db()
except Exception as _pe:
    print(f"⚠️ Database patch_db notice: {_pe}")

Base.metadata.create_all(bind=engine)

# Seed Email Templates & System Modules & Default Leave Types
from app.database import SessionLocal
from app.routers.admin_settings import seed_email_templates
from app.routers.modules import seed_modules
from app.routers.hr_leave import seed_default_leave_types
_db = SessionLocal()
try:
    seed_email_templates(_db)
    print("✅ Email templates seeded successfully")
    seed_modules(_db)
    print("✅ System modules seeded successfully")
    seed_default_leave_types(_db)
    print("✅ Default leave types (including Permission) seeded successfully")
except Exception as e:
    print(f"⚠️ Error seeding database: {e}")
finally:
    _db.close()

# Auto-link Employees and User Accounts by email case-insensitively
from app.models import User
from app.hr_models import HREmployee
_db = SessionLocal()
try:
    unlinked_emps = _db.query(HREmployee).filter(HREmployee.user_id == None, HREmployee.email != None).all()
    if unlinked_emps:
        linked_count = 0
        for emp in unlinked_emps:
            # Match by case-insensitive email
            user = _db.query(User).filter(User.email.ilike(emp.email)).first()
            if user:
                emp.user_id = user.id
                linked_count += 1
        if linked_count > 0:
            _db.commit()
            print(f"✅ Auto-linked {linked_count} employees to user accounts by email case-insensitively")
except Exception as e:
    print(f"⚠️ Error auto-linking employees to user accounts: {e}")
finally:
    _db.close()

# Auto-migrate: add any missing columns safely
from sqlalchemy import text as _text, inspect as _inspect
def _safe_add_columns():
    """Add new columns to existing tables if they don't exist."""
    inspector = _inspect(engine)
    migrations = [
        # (table, column, sql_type)
        ("hr_salary_components", "apply_if_gross_below", "DOUBLE PRECISION"),
        ("hr_salary_components", "apply_if_gross_above", "DOUBLE PRECISION"),
        ("hr_payroll_records", "arrears_held", "DOUBLE PRECISION"),
        ("hr_payroll_records", "arrears_paid", "DOUBLE PRECISION"),
        ("branches", "latitude", "DOUBLE PRECISION"),
        ("branches", "longitude", "DOUBLE PRECISION"),
        ("branches", "radius", "DOUBLE PRECISION"),
        ("users", "totp_secret", "VARCHAR(100)"),
        ("users", "totp_enabled", "BOOLEAN DEFAULT FALSE"),
        ("users", "fcm_token", "TEXT"),
        ("hr_employees", "manager_l2_id", "INTEGER"),
        ("hr_employees", "cc_manager_ids", "JSON DEFAULT '[]'::json"),
        ("hr_leave_requests", "cc_employee_ids", "JSON DEFAULT '[]'::json"),
        ("hr_leave_requests", "l1_approver_id", "INTEGER"),
        ("hr_leave_requests", "l1_status", "VARCHAR(20) DEFAULT 'pending'"),
        ("hr_leave_requests", "l1_remarks", "TEXT"),
        ("hr_leave_requests", "l1_approved_at", "TIMESTAMP"),
        ("hr_leave_requests", "l2_approver_id", "INTEGER"),
        ("hr_leave_requests", "l2_status", "VARCHAR(20)"),
        ("hr_leave_requests", "l2_remarks", "TEXT"),
        ("hr_leave_requests", "l2_approved_at", "TIMESTAMP"),
        ("hr_onduty_requests", "l1_approver_id", "INTEGER"),
        ("hr_onduty_requests", "l1_status", "VARCHAR(20) DEFAULT 'pending'"),
        ("hr_onduty_requests", "l1_remarks", "TEXT"),
        ("hr_onduty_requests", "l1_approved_at", "TIMESTAMP"),
        ("hr_onduty_requests", "l2_approver_id", "INTEGER"),
        ("hr_onduty_requests", "l2_status", "VARCHAR(20)"),
        ("hr_onduty_requests", "l2_remarks", "TEXT"),
        ("hr_onduty_requests", "l2_approved_at", "TIMESTAMP"),
        # Finance module new columns
        ("bank_transactions", "transaction_type", "VARCHAR(10) DEFAULT 'DEBIT'"),
        ("bank_transactions", "debit_amount", "DOUBLE PRECISION DEFAULT 0"),
        ("bank_transactions", "credit_amount", "DOUBLE PRECISION DEFAULT 0"),
        ("bank_transactions", "account_head_id", "INTEGER"),
        ("bank_transactions", "import_batch_id", "INTEGER"),
        ("bank_transactions", "week_number", "INTEGER"),
        ("bank_transactions", "week_year", "INTEGER"),
        ("bank_accounts", "opening_balance", "DOUBLE PRECISION DEFAULT 0"),
        ("bank_accounts", "last_statement_balance", "DOUBLE PRECISION"),
        ("bank_accounts", "last_import_at", "TIMESTAMP"),
        # Expense & Advance module new columns
        ("hr_employees", "advance_opening_balance", "DOUBLE PRECISION DEFAULT 0"),
        ("expense_advance_requests", "paid_at", "TIMESTAMP"),
        ("expense_advance_requests", "payout_remarks", "TEXT"),
        ("expense_categories", "max_limit", "DOUBLE PRECISION"),
        ("expense_claims", "reimbursement_ref", "VARCHAR(100)"),
        ("expense_claims", "reimbursement_mode", "VARCHAR(20)"),
        ("expense_advance_settlement_lines", "gst_number", "VARCHAR(100)"),
        ("expense_advance_settlement_lines", "account_verification", "VARCHAR(150)"),
        # Comp-Off hours on attendance records
        ("hr_attendance_records", "comp_off_hours", "DOUBLE PRECISION DEFAULT 0"),
        ("hr_salary_components", "deduct_from", "VARCHAR(50) DEFAULT 'gross'"),
    ]
    with engine.connect() as conn:
        for table, col, col_type in migrations:
            if table in inspector.get_table_names():
                existing = [c["name"] for c in inspector.get_columns(table)]
                if col not in existing:
                    try:
                        conn.execute(_text(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}"))
                        conn.commit()
                        print(f"✅ Added column {table}.{col}")
                    except Exception as e:
                        print(f"⚠️ Column migration {table}.{col}: {e}")
        try:
            conn.execute(_text("UPDATE branches SET radius = 100.0 WHERE radius IS NULL"))
            conn.commit()
        except Exception as e:
            print(f"⚠️ Error seeding default branch radius: {e}")

        # Sync deduct_from settings for all existing templates and employees
        try:
            res = conn.execute(_text("SELECT id, code, deduct_from FROM hr_salary_components")).fetchall()
            comp_map = {row[0]: row[2] for row in res}
            code_map = {row[1]: row[2] for row in res}
            
            # 1. Update salary templates
            templates = conn.execute(_text("SELECT id, name, components FROM hr_salary_templates")).fetchall()
            for t_id, t_name, comps in templates:
                if comps and isinstance(comps, list):
                    updated = False
                    for c in comps:
                        cid = c.get("component_id")
                        code = c.get("code")
                        expected = comp_map.get(cid) or code_map.get(code)
                        if expected and c.get("deduct_from") != expected:
                            c["deduct_from"] = expected
                            updated = True
                    if updated:
                        import json
                        conn.execute(
                            _text("UPDATE hr_salary_templates SET components = :comps WHERE id = :id"),
                            {"comps": json.dumps(comps), "id": t_id}
                        )
                        conn.commit()
                        print(f"✅ Synced template components for '{t_name}'")
                        
            # 2. Update employee profiles
            employees = conn.execute(_text("SELECT id, name, salary_components FROM hr_employees")).fetchall()
            for emp_id, emp_name, comps in employees:
                if comps and isinstance(comps, list):
                    updated = False
                    for c in comps:
                        cid = c.get("component_id")
                        code = c.get("code") or c.get("name")
                        expected = comp_map.get(cid) or code_map.get(code)
                        if expected and c.get("deduct_from") != expected:
                            c["deduct_from"] = expected
                            updated = True
                    if updated:
                        import json
                        conn.execute(
                            _text("UPDATE hr_employees SET salary_components = :comps WHERE id = :id"),
                            {"comps": json.dumps(comps), "id": emp_id}
                        )
                        conn.commit()
                        print(f"✅ Synced employee salary components for '{emp_name}'")
        except Exception as e:
            print(f"⚠️ Error running template/employee deduct_from sync: {e}")

try:
    _safe_add_columns()
except Exception as e:
    print(f"Migration check skipped: {e}")

# Start background scheduler
_scheduler = start_scheduler()

app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(notifications.router, prefix="/api/notifications", tags=["Notifications"])
app.include_router(users.router, prefix="/api/users", tags=["users"])
app.include_router(branches.router, prefix="/api/branches", tags=["branches"])
app.include_router(departments.router, prefix="/api/departments", tags=["departments"])
app.include_router(roles.router, prefix="/api/roles", tags=["roles"])
app.include_router(modules.router, prefix="/api/modules", tags=["modules"])
app.include_router(crm.router, prefix="/api/crm", tags=["crm"])
app.include_router(installation.router, prefix="/api/installation", tags=["installation"])
app.include_router(installationlayout.router, prefix="/api/installation/layout", tags=["installation-layout"])
app.include_router(service.router, prefix="/api/service", tags=["service"])
app.include_router(studio.router, prefix="/api/studio", tags=["studio"])
app.include_router(dashboard.router, prefix="/api/dashboard", tags=["dashboard"])
app.include_router(audit.router, prefix="/api/audit", tags=["audit"])
app.include_router(warranty.router, prefix="/api/warranty", tags=["warranty"])
app.include_router(crm_layout.router, prefix="/api/crm-layout", tags=["crm-layout"])
app.include_router(forms.router, prefix="/api/forms", tags=["Forms"])
app.include_router(konwertcare.router, prefix="/api/konwertcare", tags=["konwertcare"])
app.include_router(issue_matrix.router, prefix="/api/issue-matrix", tags=["issue-matrix"])
app.include_router(admin.router, prefix="/api/admin", tags=["admin"])
app.include_router(admin_settings.router, prefix="/api/admin/settings", tags=["admin-settings"])
app.include_router(tasks.router, prefix="/api/tasks", tags=["Tasks"])

# ── Attendance & HR Routers ──────────────────────────────────────────────────
app.include_router(hr_employees.router, prefix="/api/hr/employees", tags=["HR-Employees"])
app.include_router(hr_shifts.router, prefix="/api/hr/shifts", tags=["HR-Shifts"])
app.include_router(hr_holidays.router, prefix="/api/hr/holidays", tags=["HR-Holidays"])
app.include_router(hr_leave.router, prefix="/api/hr/leave", tags=["HR-Leave"])
app.include_router(hr_permission.router, prefix="/api/hr/permission", tags=["HR-Permission"])
app.include_router(hr_onduty.router, prefix="/api/hr/onduty", tags=["HR-OnDuty"])
app.include_router(hr_attendance.router, prefix="/api/hr/attendance", tags=["HR-Attendance"])
app.include_router(hr_biometric.router, prefix="/api/hr/biometric", tags=["HR-Biometric"])
app.include_router(hr_salary_templates.router, prefix="/api/hr/salary-templates", tags=["Salary Templates"])
app.include_router(hr_salary_components.router, prefix="/api/hr/salary-components", tags=["Salary Components"])
app.include_router(hr_reports.router, prefix="/api/hr/reports", tags=["HR-Reports"])
app.include_router(hr_payroll.router, prefix="/api/hr/payroll", tags=["HR-Payroll"])
app.include_router(hr_notifications.router, prefix="/api/hr/notifications", tags=["HR-Notifications"])

app.include_router(hr_push_subscriptions.router, prefix="/api/hr/push-subscriptions", tags=["HR-Push-Subscriptions"])
app.include_router(hr_config.router, prefix="/api/hr/config", tags=["HR-Config"])
app.include_router(hr_lop_rules.router, prefix="/api/hr/lop-rules", tags=["HR-LOP-Rules"])
app.include_router(hr_leave_ledger.router, prefix="/api/hr/ledger", tags=["HR-Leave-Ledger"])
app.include_router(hr_leave_assistant.router, prefix="/api/hr/leave-assistant", tags=["HR-Leave-Assistant"])
app.include_router(bank.router, prefix="/api/bank", tags=["Bank"])
app.include_router(finance.router, prefix="/api/finance", tags=["Finance"])
app.include_router(expenses.router, prefix="/api/expenses", tags=["Expenses"])
app.include_router(public_approvals.router, prefix="/api/public/approvals", tags=["Public Email Approvals"])


# Seed Finance module default data
from app.routers.finance import seed_finance_data as _seed_finance
_db2 = SessionLocal()
try:
    _seed_finance(_db2)
except Exception as e:
    print(f"⚠️ Finance seed skipped: {e}")
finally:
    _db2.close()

# Seed Expense default categories
from app.routers.expenses import seed_expense_categories as _seed_expenses
_db3 = SessionLocal()
try:
    _seed_expenses(_db3)
    print("✅ Expense categories seeded successfully")
except Exception as e:
    print(f"⚠️ Expense seed skipped: {e}")
finally:
    _db3.close()


from fastapi.responses import FileResponse

# Ensure static/uploads exists
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
static_dir = os.path.join(BASE_DIR, "static")
upload_dir = os.path.join(static_dir, "uploads")

if not os.path.exists(upload_dir):
    os.makedirs(upload_dir, exist_ok=True)

@app.get("/api/uploads/{filename}")
@app.get("/api/static/uploads/{filename}")
@app.get("/uploads/{filename}")
def serve_upload(filename: str):
    file_path = os.path.join(upload_dir, filename)
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="File not found on disk")
    return FileResponse(file_path)

@app.get("/api/uploads/attendance/{filename}")
@app.get("/api/static/uploads/attendance/{filename}")
@app.get("/uploads/attendance/{filename}")
def serve_attendance_upload(filename: str):
    # 1. Primary path: backend/static/uploads/attendance/{filename}
    file_path = os.path.join(upload_dir, "attendance", filename)
    if os.path.isfile(file_path):
        return FileResponse(file_path)
    
    # 2. Fallback path: backend/app/static/uploads/attendance/{filename}
    fallback_path = os.path.join(BASE_DIR, "app", "static", "uploads", "attendance", filename)
    if os.path.isfile(fallback_path):
        return FileResponse(fallback_path)
        
    raise HTTPException(status_code=404, detail="Selfie file not found on disk")

# Keep the general static mount for other things

@app.get("/api/uploads/expenses/{filename}")
@app.get("/uploads/expenses/{filename}")
def serve_expense_upload(filename: str):
    file_path = os.path.join(upload_dir, "expenses", filename)
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="Receipt file not found")
    return FileResponse(file_path)

app.mount("/api/static", StaticFiles(directory=static_dir), name="static")



@app.get("/")
def root():
    return {"message": "OmniERP API Running"}


