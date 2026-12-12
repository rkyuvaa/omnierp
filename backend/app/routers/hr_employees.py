from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from pydantic import BaseModel
from typing import Optional, List
from datetime import date, datetime
from fastapi.responses import StreamingResponse
import openpyxl
import io
from app.database import get_db
from app.models import User, EmailTemplate, SystemSetting
from app.auth import get_current_user
from app.hr_models import HREmployee, HRShift, HRLeaveBalance, HRLeaveType
from app.utils.employee_sync import (
    dispatch_employee_sync,
    get_sync_settings,
    save_sync_settings,
    test_sync_webhook,
    sync_all_employees_to_webhook,
)

router = APIRouter()

# ── Pydantic Schemas ──────────────────────────────────────────────────────────
class EmployeeCreate(BaseModel):
    employee_id: str
    name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    designation: Optional[str] = None
    department_id: Optional[int] = None
    branch_id: Optional[int] = None
    manager_id: Optional[int] = None
    manager_l2_id: Optional[int] = None
    cc_manager_ids: Optional[List[int]] = []
    shift_id: Optional[int] = None
    date_of_joining: Optional[date] = None
    basic_salary: Optional[float] = 0
    salary_components: Optional[List] = []
    biometric_id: Optional[str] = None
    salary_template_id: Optional[int] = None
    user_id: Optional[int] = None
    salary_category: Optional[str] = "regular"
    enable_mobile_punch: Optional[bool] = False
    uan: Optional[str] = None
    esi_number: Optional[str] = None

class EmployeeUpdate(BaseModel):
    employee_id: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    designation: Optional[str] = None
    department_id: Optional[int] = None
    branch_id: Optional[int] = None
    manager_id: Optional[int] = None
    manager_l2_id: Optional[int] = None
    cc_manager_ids: Optional[List[int]] = None
    shift_id: Optional[int] = None
    date_of_joining: Optional[date] = None
    date_of_leaving: Optional[date] = None
    basic_salary: Optional[float] = None
    salary_components: Optional[List] = None
    biometric_id: Optional[str] = None
    salary_template_id: Optional[int] = None
    user_id: Optional[int] = None
    is_active: Optional[bool] = None
    salary_category: Optional[str] = None
    enable_mobile_punch: Optional[bool] = None
    uan: Optional[str] = None
    esi_number: Optional[str] = None

class SyncSettingsSchema(BaseModel):
    enabled: bool = False
    webhook_url: str = ""
    auth_token: Optional[str] = ""
    auth_header: Optional[str] = "Authorization"
    sync_on_create: Optional[bool] = True
    sync_on_update: Optional[bool] = True
    sync_on_delete: Optional[bool] = True

class SyncTestRequestSchema(BaseModel):
    webhook_url: str
    auth_token: Optional[str] = ""
    auth_header: Optional[str] = "Authorization"

class SyncAllRequestSchema(BaseModel):
    batch: Optional[bool] = True

# ── Serializer ────────────────────────────────────────────────────────────────
def serialize(
    e: HREmployee,
    is_admin: bool = True,
    manager_name: Optional[str] = None,
    dept_name: Optional[str] = None,
    branch_name: Optional[str] = None,
    shift_name: Optional[str] = None
):
    final_dept = dept_name or (e.department.name if e.department else None)
    final_branch = branch_name or (e.branch.name if e.branch else None)
    final_shift = shift_name or (e.shift.name if e.shift else None)
    final_manager = manager_name or getattr(e, "_manager_name", None)

    return {
        "id": e.id,
        "employee_id": e.employee_id,
        "user_id": e.user_id,
        "name": e.name,
        "email": e.email,
        "phone": e.phone if is_admin else None,
        "designation": e.designation,
        "department_id": e.department_id,
        "department_name": final_dept,
        "department": final_dept,
        "branch_id": e.branch_id,
        "branch_name": final_branch,
        "branch": final_branch,
        "manager_id": e.manager_id,
        "manager_name": final_manager,
        "reporting_manager": final_manager,
        "manager_l2_id": getattr(e, "manager_l2_id", None),
        "cc_manager_ids": getattr(e, "cc_manager_ids", []) or [],
        "shift_id": e.shift_id,
        "shift_name": final_shift,
        "shift": final_shift,
        "date_of_joining": str(e.date_of_joining) if (e.date_of_joining and is_admin) else None,
        "date_of_leaving": str(e.date_of_leaving) if (e.date_of_leaving and is_admin) else None,
        "basic_salary": float(e.basic_salary or 0) if is_admin else 0,
        "gross_salary": float(e.basic_salary or 0) if is_admin else 0,
        "salary_components": (e.salary_components or []) if is_admin else [],
        "biometric_id": e.biometric_id if is_admin else None,
        "salary_template_id": e.salary_template_id if is_admin else None,
        "salary_category": e.salary_category or "regular",
        "enable_mobile_punch": e.enable_mobile_punch or False,
        "uan": (e.uan or "") if is_admin else "",
        "esi_number": (e.esi_number or "") if is_admin else "",
        "is_active": e.is_active,
        "created_at": str(e.created_at),
    }

# ── Routes ────────────────────────────────────────────────────────────────────
@router.get("/")
def list_employees(
    branch_id: Optional[int] = None,
    department_id: Optional[int] = None,
    shift_id: Optional[int] = None,
    is_active: Optional[bool] = None,
    search: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    from app.auth import is_hr_admin
    admin_flag = is_hr_admin(current_user, db)
    q = db.query(HREmployee)

    if not admin_flag:
        # Non-admins can list active employees for CC / manager dropdowns
        q = q.filter(HREmployee.is_active == True)
    else:
        if is_active is not None:
            q = q.filter(HREmployee.is_active == is_active)

    if branch_id:
        q = q.filter(HREmployee.branch_id == branch_id)
    if department_id:
        q = q.filter(HREmployee.department_id == department_id)
    if shift_id:
        q = q.filter(HREmployee.shift_id == shift_id)
    if search:
        q = q.filter(
            HREmployee.name.ilike(f"%{search}%") |
            HREmployee.employee_id.ilike(f"%{search}%") |
            HREmployee.email.ilike(f"%{search}%")
        )
    return [serialize(e, is_admin=admin_flag) for e in q.order_by(HREmployee.name).all()]


@router.post("/")
def create_employee(
    data: EmployeeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    if db.query(HREmployee).filter(HREmployee.employee_id == data.employee_id).first():
        raise HTTPException(400, "Employee ID already exists")
    emp = HREmployee(**data.model_dump())
    db.add(emp); db.commit(); db.refresh(emp)
    manager_name = None
    if emp.manager_id:
        mgr = db.query(HREmployee).filter(HREmployee.id == emp.manager_id).first()
        manager_name = mgr.name if mgr else None
    serialized = serialize(emp, is_admin=True, manager_name=manager_name)
    dispatch_employee_sync("employee.created", serialized)
    return serialized


@router.get("/next-id")
def next_employee_id(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    last = db.query(HREmployee).order_by(HREmployee.id.desc()).first()
    if not last:
        return {"next_id": "EMP001"}
    try:
        num = int(last.employee_id.replace("EMP", "")) + 1
        return {"next_id": f"EMP{str(num).zfill(3)}"}
    except:
        return {"next_id": "EMP001"}


# ── Employee Webhook / External App Sync ───────────────────────────────────────
@router.get("/sync/settings")
def get_employee_sync_settings_route(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    return get_sync_settings(db)


@router.post("/sync/settings")
def save_employee_sync_settings_route(
    payload: SyncSettingsSchema,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    saved = save_sync_settings(payload.model_dump(), db)
    return {"message": "Employee sync settings saved successfully", "settings": saved}


@router.post("/sync/test")
def test_employee_sync_route(
    payload: SyncTestRequestSchema,
    current_user: User = Depends(get_current_user)
):
    res = test_sync_webhook(
        url=payload.webhook_url,
        auth_token=payload.auth_token,
        auth_header=payload.auth_header or "Authorization"
    )
    return res


@router.post("/sync/all")
def sync_all_employees_route(
    payload: Optional[SyncAllRequestSchema] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    batch = payload.batch if payload else True
    res = sync_all_employees_to_webhook(db, batch=batch)
    if not res.get("success"):
        raise HTTPException(400, res.get("message", "Sync failed"))
    return res


@router.get("/{emp_id}")
def get_employee(emp_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    emp = db.query(HREmployee).filter(HREmployee.id == emp_id).first()
    if not emp:
        raise HTTPException(404, "Employee not found")
    result = serialize(emp)
    # Include leave balances for this year
    year = datetime.now().year
    balances = db.query(HRLeaveBalance).filter(
        HRLeaveBalance.employee_id == emp_id,
        HRLeaveBalance.year == year
    ).all()
    result["leave_balances"] = [
        {
            "leave_type_id": b.leave_type_id,
            "leave_type_name": b.leave_type.name if b.leave_type else None,
            "leave_type_code": b.leave_type.code if b.leave_type else None,
            "allocated_days": b.allocated_days,
            "used_days": b.used_days,
            "remaining_days": b.allocated_days - b.used_days,
            "monthly_limit": b.monthly_limit or 0.0,
        }
        for b in balances
    ]
    return result


@router.put("/{emp_id}")
def update_employee(
    emp_id: int,
    data: EmployeeUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    emp = db.query(HREmployee).filter(HREmployee.id == emp_id).first()
    if not emp:
        raise HTTPException(404, "Employee not found")
        
    if data.employee_id and data.employee_id != emp.employee_id:
        existing = db.query(HREmployee).filter(HREmployee.employee_id == data.employee_id).first()
        if existing:
            raise HTTPException(400, "Employee ID already exists")
            
    for k, v in data.model_dump(exclude_none=True).items():
        setattr(emp, k, v)
    db.commit(); db.refresh(emp)
    manager_name = None
    if emp.manager_id:
        mgr = db.query(HREmployee).filter(HREmployee.id == emp.manager_id).first()
        manager_name = mgr.name if mgr else None
    serialized = serialize(emp, is_admin=True, manager_name=manager_name)
    dispatch_employee_sync("employee.updated", serialized)
    return serialized


@router.delete("/{emp_id}")
def delete_employee(emp_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    emp = db.query(HREmployee).filter(HREmployee.id == emp_id).first()
    if not emp:
        raise HTTPException(404, "Employee not found")
    emp_payload = {"id": emp.id, "employee_id": emp.employee_id, "name": emp.name}
    try:
        # Before deleting the employee, also delete their leave balances to prevent FK constraint failures
        db.query(HRLeaveBalance).filter(HRLeaveBalance.employee_id == emp_id).delete()
        db.delete(emp)
        db.commit()
        dispatch_employee_sync("employee.deleted", emp_payload)
        return {"message": "Employee deleted successfully"}
    except Exception as e:
        db.rollback()
        raise HTTPException(400, "Cannot delete employee as they have active payroll, attendance, or other records. Please deactivate them instead.")


class WelcomeEmailRequestSchema(BaseModel):
    cc_emails: Optional[List[str]] = None
    custom_cc: Optional[str] = None


@router.post("/{emp_id}/send-welcome-email")
def send_employee_welcome_email(
    emp_id: int,
    payload: Optional[WelcomeEmailRequestSchema] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    """
    Dedicated endpoint to send a welcome email to an onboarded employee using
    the separately configured 'welcome_email_template' with optional CC recipients.
    Validates official company email, does not affect existing employee records
    upon email delivery failure, and records the event in AuditLog.
    """
    emp = db.query(HREmployee).filter(HREmployee.id == emp_id).first()
    if not emp:
        raise HTTPException(404, "Employee record not found")

    if not emp.email or "@" not in emp.email or "." not in emp.email.split("@")[-1]:
        raise HTTPException(400, "Employee does not have a valid official company email address configured.")

    # Fetch dedicated welcome email template
    tpl = db.query(EmailTemplate).filter(EmailTemplate.name == "welcome_email_template").first()
    if not tpl:
        try:
            from app.routers.admin_settings import seed_email_templates
            seed_email_templates(db)
            tpl = db.query(EmailTemplate).filter(EmailTemplate.name == "welcome_email_template").first()
        except Exception:
            pass

    dept_name = emp.department.name if emp.department else "General"
    placeholders = {
        "employee_name": emp.name or "",
        "company_email": emp.email or "",
        "department": dept_name,
        "designation": emp.designation or "Team Member",
        "company_name": "Konwert India Motors",
        "employee_id": emp.employee_id or "",
        "date_of_joining": str(emp.date_of_joining) if emp.date_of_joining else "N/A"
    }

    if tpl:
        subject = tpl.subject
        body_html = tpl.body_html
        for k, v in placeholders.items():
            subject = subject.replace(f"{{{k}}}", str(v))
            body_html = body_html.replace(f"{{{k}}}", str(v))
    else:
        subject = f"Welcome to {placeholders['company_name']}, {placeholders['employee_name']}!"
        body_html = f"""<div style="font-family: Arial, sans-serif; padding: 24px; color: #1e293b;">
          <h2 style="color: #195402;">Welcome to {placeholders['company_name']}!</h2>
          <p>Dear {placeholders['employee_name']},</p>
          <p>We are delighted to welcome you to our team. Your employee profile has been set up in KIM ERP.</p>
          <ul>
            <li><strong>Employee ID:</strong> {placeholders['employee_id']}</li>
            <li><strong>Official Email:</strong> {placeholders['company_email']}</li>
            <li><strong>Designation:</strong> {placeholders['designation']}</li>
            <li><strong>Department:</strong> {placeholders['department']}</li>
          </ul>
        </div>"""

    # Resolve CC recipients from request payload and system settings
    cc_list = []
    if payload:
        if payload.custom_cc:
            for c in payload.custom_cc.split(","):
                c = c.strip()
                if c and "@" in c and c.lower() not in [x.lower() for x in cc_list]:
                    cc_list.append(c)
        if payload.cc_emails:
            for item in payload.cc_emails:
                if isinstance(item, str):
                    for sub in item.split(","):
                        sub = sub.strip()
                        if sub and "@" in sub and sub.lower() not in [x.lower() for x in cc_list]:
                            cc_list.append(sub)

    # Merge configured default CC and auto-manager CC from SystemSetting
    setting = db.query(SystemSetting).filter(SystemSetting.key == "welcome_email_settings").first()
    if setting and isinstance(setting.value, dict):
        cfg_cc = setting.value.get("default_cc", "")
        if cfg_cc:
            for c in cfg_cc.split(","):
                c = c.strip()
                if c and "@" in c and c.lower() not in [x.lower() for x in cc_list]:
                    cc_list.append(c)
        if setting.value.get("auto_cc_manager") and emp.manager_id:
            mgr = db.query(HREmployee).filter(HREmployee.id == emp.manager_id).first()
            if mgr and mgr.email and "@" in mgr.email:
                mgr_email = mgr.email.strip()
                if mgr_email.lower() not in [x.lower() for x in cc_list]:
                    cc_list.append(mgr_email)

    # Exclude recipient's own email from CC list
    cc_list = [c for c in cc_list if c.lower() != emp.email.strip().lower()]

    from app.utils.email_service import send_email
    from app.auth import log_action
    import logging
    _logger = logging.getLogger(__name__)

    try:
        send_email(db, to_email=emp.email, subject=subject, body_html=body_html, cc_emails=cc_list)
        log_action(db, current_user, "SEND_WELCOME_EMAIL", "HR_EMPLOYEE", emp.id, emp.employee_id, {
            "recipient": emp.email,
            "cc": cc_list,
            "status": "SENT",
            "timestamp": datetime.utcnow().isoformat()
        })
        cc_msg = f" (CC: {', '.join(cc_list)})" if cc_list else ""
        return {
            "success": True,
            "message": f"Welcome email sent successfully to {emp.email}{cc_msg}",
            "recipient": emp.email,
            "cc": cc_list
        }
    except Exception as e:
        _logger.error(f"Failed to send welcome email to {emp.email}: {e}")
        try:
            log_action(db, current_user, "SEND_WELCOME_EMAIL", "HR_EMPLOYEE", emp.id, emp.employee_id, {
                "recipient": emp.email,
                "cc": cc_list,
                "status": "FAILED",
                "error": str(e),
                "timestamp": datetime.utcnow().isoformat()
            })
        except Exception:
            pass
        return {
            "success": False,
            "message": f"Welcome email could not be sent: {str(e)}",
            "recipient": emp.email,
            "cc": cc_list
        }


@router.get("/export/excel")
def export_employees_excel(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Employees Master"

    headers = [
        "System ID", "Employee ID", "Full Name", "Email", "Phone", "Designation",
        "Department ID", "Department Name", "Branch ID", "Branch Name",
        "Manager ID", "Manager Name", "L2 Manager ID", "CC Manager IDs",
        "Shift ID", "Shift Name", "Date of Joining", "Date of Leaving",
        "Basic Salary", "CTC", "Salary Category", "Salary Template ID", "Biometric ID",
        "UAN", "ESI Number", "Mobile Punch Enabled", "Advance Opening Balance",
        "Status", "Linked User ID", "Linked User Name", "Created At"
    ]

    from openpyxl.styles import Font, PatternFill, Alignment
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="4F46E5")
    
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")

    employees = db.query(HREmployee).order_by(HREmployee.id.asc()).all()

    # Pre-fetch manager map and user map for fast name lookup
    emp_map = {e.id: e.name for e in employees}

    from app.models import User
    from app.routers.hr_payroll import _resolve_components, _calculate_components
    users = db.query(User).all()
    user_map = {u.id: (u.username or u.name or u.email) for u in users}

    for row_idx, e in enumerate(employees, 2):
        mgr_name = emp_map.get(e.manager_id, "") if e.manager_id else ""
        user_name = user_map.get(e.user_id, "") if e.user_id else ""
        cc_ids = e.cc_manager_ids if isinstance(e.cc_manager_ids, list) else []

        gross = float(e.basic_salary or 0)
        ctc_val = 0.0
        if gross > 0:
            comps = _resolve_components(db, e)
            if comps:
                has_esi = bool(
                    getattr(e, "esi_number", None)
                    and str(e.esi_number).strip()
                    and str(e.esi_number).strip() not in ("-", "None")
                )
                res_list, _ = _calculate_components(
                    gross, comps, pro_rata_ratio=1.0, nominal_ctc=gross, has_esi_number=has_esi
                )
                total_earnings = sum(r["amount"] for r in res_list if r.get("component_type") == "earning")
                total_contrib = sum(r["amount"] for r in res_list if r.get("component_type") == "employer_contribution")
                ctc_val = round(total_earnings + total_contrib, 2)
            else:
                ctc_val = round(gross, 2)

        row_data = [
            e.id,
            e.employee_id or "",
            e.name or "",
            e.email or "",
            e.phone or "",
            e.designation or "",
            e.department_id or "",
            e.department.name if e.department else "",
            e.branch_id or "",
            e.branch.name if e.branch else "",
            e.manager_id or "",
            mgr_name,
            getattr(e, "manager_l2_id", "") or "",
            ", ".join(map(str, cc_ids)) if cc_ids else "",
            e.shift_id or "",
            e.shift.name if e.shift else "",
            str(e.date_of_joining) if e.date_of_joining else "",
            str(e.date_of_leaving) if e.date_of_leaving else "",
            gross,
            ctc_val,
            e.salary_category or "regular",
            e.salary_template_id or "",
            e.biometric_id or "",
            e.uan or "",
            e.esi_number or "",
            "Yes" if e.enable_mobile_punch else "No",
            float(e.advance_opening_balance or 0),
            "Active" if e.is_active else "Inactive",
            e.user_id or "",
            user_name,
            str(e.created_at) if e.created_at else ""
        ]

        for col_idx, val in enumerate(row_data, 1):
            ws.cell(row=row_idx, column=col_idx, value=val)

    # Auto-fit column widths
    for col in ws.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = openpyxl.utils.get_column_letter(col[0].column)
        ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    filename = f"employees_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

@router.get("/import/template")
def get_import_template(current_user: User = Depends(get_current_user)):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Employee Import Template"
    
    headers = [
        "employee_id", "name", "email", "phone", "designation", 
        "department_id", "branch_id", "shift_id", "date_of_joining", 
        "basic_salary", "biometric_id"
    ]
    
    # Style headers
    from openpyxl.styles import Font, PatternFill
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="4F46E5") # Primary accent color
    
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        
    # Add a sample row
    sample_row = [
        "EMP001", "John Doe", "john@example.com", "9876543210", "Manager",
        "", "", "", "2024-01-01", "50000", "101"
    ]
    for col_idx, val in enumerate(sample_row, 1):
        ws.cell(row=2, column=col_idx, value=val)

    # Add instructions in second sheet or comments
    ws.column_dimensions['A'].width = 15
    ws.column_dimensions['B'].width = 20
    ws.column_dimensions['C'].width = 25
    ws.column_dimensions['D'].width = 15
    ws.column_dimensions['E'].width = 20
    ws.column_dimensions['I'].width = 15
    
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    
    return StreamingResponse(
        buf, 
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=employee_import_template.xlsx"}
    )

@router.post("/import/excel")
async def import_employees_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user)
):
    try:
        contents = await file.read()
        wb = openpyxl.load_workbook(io.BytesIO(contents), data_only=True)
        ws = wb.active
        
        imported = 0
        skipped = 0
        errors = []
        
        def safe_int(val):
            if val is None or str(val).strip() == "": return None
            try: return int(float(val)) # handles "1.0" or 1
            except: return None

        def safe_float(val):
            if val is None or str(val).strip() == "": return 0.0
            try: return float(val)
            except: return 0.0

        def safe_date(val):
            if isinstance(val, (date, datetime)): return val
            if val is None or str(val).strip() == "": return None
            try:
                # Try common formats
                for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
                    try: return datetime.strptime(str(val).strip(), fmt).date()
                    except: continue
                return None
            except: return None

        for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
            # Row mapping: 0:id, 1:name, 2:email, 3:phone, 4:designation, 5:dept_id, 6:branch_id, 7:shift_id, 8:doj, 9:salary, 10:biometric_id
            if not row[0] or str(row[0]).strip() == "": 
                continue # Skip if no employee ID
            
            emp_id = str(row[0]).strip()
            name = str(row[1]).strip() if row[1] else None
            
            if not name:
                errors.append(f"Row {row_idx}: Name is missing")
                continue

            # Check if exists
            if db.query(HREmployee).filter(HREmployee.employee_id == emp_id).first():
                skipped += 1
                continue
                
            try:
                emp = HREmployee(
                    employee_id=emp_id,
                    name=name,
                    email=str(row[2]).strip() if row[2] else None,
                    phone=str(row[3]).strip() if row[3] else None,
                    designation=str(row[4]).strip() if row[4] else None,
                    department_id=safe_int(row[5]),
                    branch_id=safe_int(row[6]),
                    shift_id=safe_int(row[7]),
                    date_of_joining=safe_date(row[8]),
                    basic_salary=safe_float(row[9]),
                    biometric_id=str(row[10]).strip() if row[10] else None,
                    is_active=True
                )
                db.add(emp)
                db.flush() # Check for integrity errors (FK etc) immediately
                imported += 1
            except Exception as e:
                db.rollback()
                errors.append(f"Row {row_idx} ({emp_id}): {str(e)}")
                
        db.commit()
        if imported > 0:
            try:
                sync_all_employees_to_webhook(db, batch=True)
            except Exception as sync_err:
                pass
        return {"imported": imported, "skipped": skipped, "errors": errors}
    except Exception as e:
        raise HTTPException(400, f"Critical failure: {str(e)}")


