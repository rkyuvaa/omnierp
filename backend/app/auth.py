from datetime import datetime, timedelta
from jose import JWTError, jwt
import bcrypt as _bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import User
from app.config import settings


oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

def hash_password(password: str) -> str:
    return _bcrypt.hashpw(password[:72].encode(), _bcrypt.gensalt()).decode()

def verify_password(plain: str, hashed: str) -> bool:
    return _bcrypt.checkpw(plain[:72].encode(), hashed.encode())

def create_token(data: dict, expires_delta: timedelta = None) -> str:
    if expires_delta:
        exp = datetime.utcnow() + expires_delta
    else:
        exp = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    return jwt.encode({**data, "exp": exp}, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    cred_exc = HTTPException(status_code=401, detail="Invalid credentials")
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        user_id = payload.get("sub")
        if not user_id:
            raise cred_exc
        if payload.get("mfa_pending"):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="MFA verification pending")
    except JWTError:
        raise cred_exc
    user = db.query(User).filter(User.id == int(user_id)).first()
    if not user or not user.is_active:
        raise cred_exc
        
    # Update last_active_at if older than 60 seconds (or is None)
    try:
        from datetime import datetime
        now = datetime.utcnow()
        if not user.last_active_at or (now - user.last_active_at).total_seconds() > 60:
            user.last_active_at = now
            db.commit()
    except Exception as e:
        db.rollback()
        print(f"Error updating last_active_at: {e}")
        
    return user

def require_admin(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
    if current_user.is_superadmin:
        return current_user
    
    from app.models import Role
    
    # Check global role first
    if current_user.role_id:
        role = db.query(Role).filter(Role.id == current_user.role_id).first()
        if role and role.permissions:
            if role.permissions.get("can_edit") or role.permissions.get("can_delete"):
                return current_user
                
    # Allow module managers who have can_edit or can_delete permissions in their module roles
    allowed = current_user.allowed_modules or {}
    if isinstance(allowed, dict):
        for mod, role_id in allowed.items():
            if not role_id:
                continue
            role = db.query(Role).filter(Role.id == role_id).first()
            if role and role.permissions:
                perms = role.permissions
                if perms.get("can_edit") or perms.get("can_delete"):
                    return current_user
                
    raise HTTPException(status_code=403, detail="Admin required")

def require_hr_admin(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
    if not is_hr_admin(current_user, db):
        raise HTTPException(status_code=403, detail="HR Admin access required")
    return current_user


def is_hr_admin(user: User, db: Session) -> bool:
    if not user:
        return False
    if user.is_superadmin:
        return True
        
    # Check if configured accountant
    from app.models import SystemSetting
    setting = db.query(SystemSetting).filter(SystemSetting.key == "expenses_settings").first()
    if setting and isinstance(setting.value, dict):
        accountant_id = setting.value.get("accountant_id")
        if accountant_id:
            from app.auth import get_current_employee_optional
            emp = get_current_employee_optional(user, db)
            if emp and emp.id == accountant_id:
                return True
                
    allowed = user.allowed_modules or {}
    role_id = None
    if isinstance(allowed, dict):
        role_id = allowed.get("hr") or allowed.get("expenses") or user.role_id
    elif isinstance(allowed, list):
        role_id = user.role_id
    else:
        role_id = user.role_id

    from app.models import Role
    if role_id:
        role = db.query(Role).filter(Role.id == role_id).first()
        if role and role.permissions:
            perms = role.permissions
            if perms.get("can_edit") or perms.get("can_delete"):
                return True
            hr_mod_perm = perms.get("modules", {}).get("hr", {})
            if hr_mod_perm.get("can_edit") or hr_mod_perm.get("can_delete"):
                return True
            if hr_mod_perm.get("enabled") is not False:
                if hr_mod_perm.get("scope") == "all":
                    return True
                if hr_mod_perm.get("scope") == "own":
                    return False
                for m in (hr_mod_perm.get("menus") or {}).values():
                    if isinstance(m, dict) and (m.get("edit") or m.get("delete")):
                        return True

    # Also check user's direct role if role_id differed
    if user.role_id and user.role_id != role_id:
        role = db.query(Role).filter(Role.id == user.role_id).first()
        if role and role.permissions:
            perms = role.permissions
            if perms.get("can_edit") or perms.get("can_delete"):
                return True
            hr_mod_perm = perms.get("modules", {}).get("hr", {})
            if hr_mod_perm.get("can_edit") or hr_mod_perm.get("can_delete"):
                return True
            if hr_mod_perm.get("enabled") is not False:
                if hr_mod_perm.get("scope") == "all":
                    return True
                if hr_mod_perm.get("scope") == "own":
                    return False
                for m in (hr_mod_perm.get("menus") or {}).values():
                    if isinstance(m, dict) and (m.get("edit") or m.get("delete")):
                        return True

    return False

def log_action(db: Session, user, action: str, module: str, record_id: int, ref: str = "", changes: dict = {}):
    from app.models import AuditLog
    log = AuditLog(
        user_id=user.id if user else None,
        user_name=user.name if user else "System",
        action=action, module=module, record_id=record_id,
        record_ref=ref, changes=changes
    )
    db.add(log)
    db.commit()

def next_sequence(db: Session, module: str) -> str:
    from app.models import SequenceConfig
    seq = db.query(SequenceConfig).filter(SequenceConfig.module == module).first()
    if not seq:
        seq = SequenceConfig(module=module, prefix=module[:3].upper(), padding=4, current_number=0)
        db.add(seq)
    seq.current_number += 1
    db.commit()
    year = datetime.now().year
    num = str(seq.current_number).zfill(seq.padding)
    prefix = seq.prefix or ""
    suffix = seq.suffix or ""
    if prefix:
        return f"{prefix}/{year}/{num}{suffix}"
    return f"{year}/{num}{suffix}"


def get_current_employee(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.hr_models import HREmployee
    # 1. Try to find by direct user_id link
    emp = db.query(HREmployee).filter(HREmployee.user_id == current_user.id).first()
    
    # 2. Self-healing fallback: Match by email and auto-link user_id
    if not emp and current_user.email:
        emp = db.query(HREmployee).filter(HREmployee.email == current_user.email).first()
        if emp:
            emp.user_id = current_user.id
            db.commit()
            db.refresh(emp)
            
    if not emp:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current user is not linked to an Employee record"
        )
    return emp


def get_current_employee_optional(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from app.hr_models import HREmployee
    emp = db.query(HREmployee).filter(HREmployee.user_id == current_user.id).first()
    
    # Self-healing fallback: Match by email and auto-link user_id
    if not emp and current_user.email:
        emp = db.query(HREmployee).filter(HREmployee.email == current_user.email).first()
        if emp and not emp.user_id:
            emp.user_id = current_user.id
            db.commit()
            db.refresh(emp)
    return emp


# ── Additive HR Leave Assistant RBAC Context ──────────────────────────────────
from dataclasses import dataclass
from typing import Optional, Set


@dataclass
class HRAccessContext:
    user: User
    employee: Optional[object]
    scope: str          # "own" | "team" | "branch" | "all"
    can_read: bool
    can_create: bool
    is_hr_admin: bool
    can_edit_ai: bool = False  # AI is strictly Read + Create only


def get_hr_access_context(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> HRAccessContext:
    """Resolve user's HR data scope (own/team/branch/all) and Leave Assistant permissions."""
    from app.models import Role
    from app.hr_models import HREmployee

    emp = get_current_employee_optional(current_user, db)
    hr_admin = is_hr_admin(current_user, db)

    if current_user.is_superadmin or hr_admin:
        return HRAccessContext(
            user=current_user,
            employee=emp,
            scope="all",
            can_read=True,
            can_create=True,
            is_hr_admin=True,
            can_edit_ai=False,
        )

    allowed = current_user.allowed_modules or {}
    role_id = allowed.get("hr") if isinstance(allowed, dict) else None
    if not role_id:
        role_id = current_user.role_id

    scope = None
    can_read = True
    can_create = True

    if role_id:
        role = db.query(Role).filter(Role.id == role_id).first()
        if role and isinstance(role.permissions, dict):
            perms = role.permissions
            mod_perm = (perms.get("modules") or {}).get("hr")
            if isinstance(mod_perm, dict):
                if mod_perm.get("enabled") is False:
                    can_read = False
                    can_create = False
                else:
                    scope = mod_perm.get("scope")
                    menus = mod_perm.get("menus") or {}
                    la_menu = menus.get("/hr/leave-assistant")
                    if isinstance(la_menu, dict):
                        can_read = bool(la_menu.get("read", False))
                        can_create = bool(la_menu.get("create", False))
                    else:
                        # Fallback to /hr/requests if role predates /hr/leave-assistant
                        req_menu = menus.get("/hr/requests")
                        if isinstance(req_menu, dict):
                            can_read = bool(req_menu.get("read", True))
                            can_create = bool(req_menu.get("create", True))
            else:
                # Legacy flat permissions fallback
                if perms.get("view_own_records_only"):
                    scope = "own"
                elif perms.get("view_team_records_only"):
                    scope = "team"
                if "can_read" in perms:
                    can_read = bool(perms.get("can_read"))
                if "can_create" in perms:
                    can_create = bool(perms.get("can_create"))

    if not scope:
        if emp and db.query(HREmployee).filter(HREmployee.manager_id == emp.id).first():
            scope = "team"
        else:
            scope = "own"

    if scope not in ("own", "team", "branch", "all"):
        scope = "own"

    return HRAccessContext(
        user=current_user,
        employee=emp,
        scope=scope,
        can_read=can_read,
        can_create=can_create,
        is_hr_admin=False,
        can_edit_ai=False,
    )


def get_allowed_employee_ids(ctx: HRAccessContext, db: Session) -> Optional[Set[int]]:
    """Return allowed HREmployee IDs for the context, or None when scope is 'all'."""
    from app.hr_models import HREmployee

    if ctx.scope == "all" or ctx.is_hr_admin:
        return None
    if not ctx.employee:
        return set()

    emp_id = ctx.employee.id
    if ctx.scope == "own":
        return {emp_id}

    if ctx.scope == "team":
        reports = db.query(HREmployee.id).filter(HREmployee.manager_id == emp_id).all()
        return {emp_id} | {r[0] for r in reports}

    if ctx.scope == "branch":
        branch_id = getattr(ctx.employee, "branch_id", None)
        if not branch_id:
            return {emp_id}
        branch_emps = db.query(HREmployee.id).filter(HREmployee.branch_id == branch_id).all()
        return {emp_id} | {r[0] for r in branch_emps}

    return {emp_id}


