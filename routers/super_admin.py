from datetime import datetime, timedelta, timezone
import os
import secrets
import time
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel
import pyotp
from sqlalchemy import func, or_, text
from sqlalchemy.orm import Session

from core.database import get_db
from core import models
from core.super_admin_security import (
    SESSION_COOKIE_NAME,
    check_rate_limit,
    create_super_admin_session,
    hash_password,
    record_audit_log,
    require_super_admin,
    verify_password,
    verify_totp,
)

EXPECTED_GATEWAY_KEY = os.getenv("SUPER_ADMIN_GATEWAY_KEY", "").strip()


def verify_gateway_key(
    x_admin_gateway_key: str = Header(default="", alias="X-Admin-Gateway-Key")
):
    """
    Requires matching X-Admin-Gateway-Key header when SUPER_ADMIN_GATEWAY_KEY is configured.
    Returns 404 on mismatch so unauthorized probes cannot enumerate admin endpoints.
    """
    if EXPECTED_GATEWAY_KEY:
        if not x_admin_gateway_key or not secrets.compare_digest(
            x_admin_gateway_key, EXPECTED_GATEWAY_KEY
        ):
            raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(
    tags=["Super Admin"],
    dependencies=[Depends(verify_gateway_key)],
)
SERVER_START_TIME = time.time()


class SuperAdminLoginRequest(BaseModel):
    email: str
    password: str
    totp_code: Optional[str] = None


class SuperAdminBootstrapRequest(BaseModel):
    setup_key: str
    name: str
    email: str
    password: str


class CreatePlatformUserRequest(BaseModel):
    name: str
    email: str
    role: str = "admin"  # "admin" (College Admin) | "trainer" | "learner"
    college_id: Optional[int] = None
    college_name: Optional[str] = None
    college_code: Optional[str] = None


class StudentEntryItem(BaseModel):
    name: str
    email: Optional[str] = None
    roll_number: Optional[str] = None
    course_name: Optional[str] = None
    batch: Optional[str] = None
    semester: Optional[str] = None
    phone: Optional[str] = None
    college_id: Optional[int] = None


class BulkStudentUploadRequest(BaseModel):
    college_id: Optional[int] = None
    students: list[StudentEntryItem]


@router.post("/auth/bootstrap")
def bootstrap_first_super_admin(
    req: SuperAdminBootstrapRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    expected_key = os.getenv("SUPER_ADMIN_SETUP_KEY", "")
    if not expected_key or not secrets.compare_digest(req.setup_key, expected_key):
        raise HTTPException(status_code=403, detail="Invalid setup key.")

    existing = db.query(models.User).filter(models.User.role == "super_admin").first()
    if existing:
        raise HTTPException(status_code=409, detail="Super Admin already initialized.")

    if len(req.password) < 12:
        raise HTTPException(
            status_code=400, detail="Password must be at least 12 characters."
        )

    normalized_email = req.email.strip().lower()
    user = models.User(
        email=normalized_email,
        name=req.name.strip(),
        role="super_admin",
        college_id=None,
        is_active=True,
    )
    db.add(user)
    db.flush()

    totp_secret = pyotp.random_base32()
    sec = models.SuperAdminSecurity(
        user_id=user.id,
        password_hash=hash_password(req.password),
        totp_secret=totp_secret,
        mfa_enabled=False,
    )
    db.add(sec)
    db.commit()

    provisioning_uri = pyotp.TOTP(totp_secret).provisioning_uri(
        name=normalized_email,
        issuer_name="DocuMind Super Admin",
    )

    record_audit_log(
        db,
        action="SUPER_ADMIN_BOOTSTRAP",
        resource_type="user",
        resource_id=str(user.id),
        actor=user,
        ip_address=request.client.host if request.client else None,
        details="Initial Super Admin provisioned with Argon2id",
    )

    return {
        "status": "success",
        "message": "Super Admin created successfully.",
        "totp_secret": totp_secret,
        "provisioning_uri": provisioning_uri,
    }


@router.post("/auth/login")
def super_admin_login(
    req: SuperAdminLoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    ip = request.client.host if request.client else "unknown"
    check_rate_limit(f"sa_login:{ip}", max_requests=6, window_seconds=60)

    normalized_email = req.email.strip().lower()
    user = (
        db.query(models.User)
        .filter(
            models.User.email == normalized_email,
            models.User.role == "super_admin",
        )
        .first()
    )

    if not user or not user.is_active:
        record_audit_log(
            db,
            action="SUPER_ADMIN_LOGIN_FAILED",
            resource_type="auth",
            status="failed",
            actor_email=normalized_email,
            ip_address=ip,
            details="Unknown or inactive super_admin account",
        )
        raise HTTPException(status_code=401, detail="Invalid credentials.")

    sec = (
        db.query(models.SuperAdminSecurity)
        .filter(models.SuperAdminSecurity.user_id == user.id)
        .first()
    )
    if not sec:
        raise HTTPException(
            status_code=403, detail="Super Admin security profile not configured."
        )

    now = datetime.now(timezone.utc)
    if sec.locked_until and sec.locked_until > now:
        raise HTTPException(
            status_code=423, detail="Account temporarily locked due to failed logins."
        )

    password_ok = verify_password(sec.password_hash, req.password)

    totp_ok = True
    if req.totp_code:
        totp_ok = verify_totp(sec.totp_secret, req.totp_code)

    if not password_ok or not totp_ok:
        sec.failed_attempts += 1
        if sec.failed_attempts >= 5:
            sec.locked_until = now + timedelta(minutes=15)
        db.commit()
        record_audit_log(
            db,
            action="SUPER_ADMIN_LOGIN_FAILED",
            resource_type="auth",
            status="failed",
            actor=user,
            ip_address=ip,
            details=f"Failed login (password_ok={password_ok}, mfa_ok={totp_ok})",
        )
        raise HTTPException(status_code=401, detail="Invalid credentials.")

    sec.failed_attempts = 0
    sec.locked_until = None
    sec.last_login_at = now
    sec.last_login_ip = ip
    db.commit()

    raw_token, csrf_token = create_super_admin_session(db, response, request, user)
    record_audit_log(
        db,
        action="SUPER_ADMIN_LOGIN_SUCCESS",
        resource_type="auth",
        status="success",
        actor=user,
        ip_address=ip,
        details="Authenticated with Argon2id + Gateway Key",
    )

    return {
        "status": "success",
        "session_token": raw_token,
        "csrf_token": csrf_token,
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
        },
    }


@router.get("/auth/me")
def super_admin_me(
    request: Request,
    current_user: models.User = Depends(require_super_admin),
):
    session_row = request.state.sa_session
    return {
        "status": "success",
        "csrf_token": session_row.csrf_token,
        "user": {
            "id": current_user.id,
            "name": current_user.name,
            "email": current_user.email,
            "role": current_user.role,
        },
    }


@router.post("/auth/logout")
def super_admin_logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    session_row = request.state.sa_session
    session_row.revoked_at = datetime.now(timezone.utc)
    db.commit()

    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    record_audit_log(
        db,
        action="SUPER_ADMIN_LOGOUT",
        resource_type="auth",
        actor=current_user,
        ip_address=request.client.host if request.client else None,
    )
    return {"status": "success"}


@router.get("/overview")
def get_command_center_overview(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    db_start = time.perf_counter()
    db_healthy = True
    db_size_bytes: Optional[int] = None
    try:
        db.execute(text("SELECT 1"))
        size_res = db.execute(
            text("SELECT pg_database_size(current_database())")
        ).scalar()
        db_size_bytes = int(size_res) if size_res is not None else None
    except Exception:
        db_healthy = False
    db_latency_ms = round((time.perf_counter() - db_start) * 1000, 2)

    now = datetime.now(timezone.utc)
    seven_days_ago = now - timedelta(days=7)

    total_users = db.query(func.count(models.User.id)).scalar() or 0
    active_users = (
        db.query(func.count(models.User.id))
        .filter(models.User.is_active == True)
        .scalar()
        or 0
    )
    new_users_7d = (
        db.query(func.count(models.User.id))
        .filter(models.User.created_at >= seven_days_ago)
        .scalar()
        or 0
    )

    role_rows = (
        db.query(models.User.role, func.count(models.User.id))
        .group_by(models.User.role)
        .all()
    )
    role_breakdown = {role: count for role, count in role_rows}

    total_colleges = db.query(func.count(models.College.college_id)).scalar() or 0
    active_colleges = (
        db.query(func.count(models.College.college_id))
        .filter(models.College.is_active == True)
        .scalar()
        or 0
    )
    total_students = db.query(func.count(models.Student.student_id)).scalar() or 0
    total_trainers = db.query(func.count(models.Trainer.user_id)).scalar() or 0
    total_courses = db.query(func.count(models.Course.course_id)).scalar() or 0
    total_subjects = db.query(func.count(models.Subject.subject_id)).scalar() or 0

    active_sa_sessions = (
        db.query(func.count(models.SuperAdminSession.id))
        .filter(
            models.SuperAdminSession.revoked_at.is_(None),
            models.SuperAdminSession.expires_at > now,
        )
        .scalar()
        or 0
    )

    security_alerts_24h = (
        db.query(func.count(models.AuditLog.id))
        .filter(
            models.AuditLog.status.in_(["failed", "denied"]),
            models.AuditLog.created_at >= now - timedelta(hours=24),
        )
        .scalar()
        or 0
    )

    recent_users = (
        db.query(models.User).order_by(models.User.created_at.desc()).limit(8).all()
    )

    recent_events = (
        db.query(models.AuditLog)
        .order_by(models.AuditLog.created_at.desc())
        .limit(10)
        .all()
    )

    colleges = (
        db.query(models.College)
        .order_by(models.College.created_at.desc())
        .limit(10)
        .all()
    )

    uptime_seconds = int(time.time() - SERVER_START_TIME)

    return {
        "status": "success",
        "timestamp": now.isoformat(),
        "kpis": {
            "total_users": total_users,
            "active_users": active_users,
            "new_users_7d": new_users_7d,
            "active_admin_sessions": active_sa_sessions,
            "total_colleges": total_colleges,
            "active_colleges": active_colleges,
            "total_students": total_students,
            "total_trainers": total_trainers,
            "total_courses": total_courses,
            "total_subjects": total_subjects,
            "security_alerts_24h": security_alerts_24h,
            "db_size_bytes": db_size_bytes,
        },
        "role_breakdown": role_breakdown,
        "health": {
            "api_status": "healthy",
            "uptime_seconds": uptime_seconds,
            "database_status": "connected" if db_healthy else "degraded",
            "database_latency_ms": db_latency_ms,
            "ai_engine_status": "modular_rag_ready",
        },
        "recent_registrations": [
            {
                "id": u.id,
                "name": u.name,
                "email": u.email,
                "role": u.role,
                "college_id": u.college_id,
                "is_active": u.is_active,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
            for u in recent_users
        ],
        "recent_events": [
            {
                "id": ev.id,
                "action": ev.action,
                "resource_type": ev.resource_type,
                "status": ev.status,
                "actor_email": ev.actor_email,
                "ip_address": ev.ip_address,
                "details": ev.details,
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
            }
            for ev in recent_events
        ],
        "colleges": [
            {
                "college_id": c.college_id,
                "college_code": c.college_code,
                "college_name": c.college_name,
                "is_active": c.is_active,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
            for c in colleges
        ],
    }


@router.get("/colleges")
def list_colleges_for_admin(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    colleges = (
        db.query(models.College).order_by(models.College.college_name.asc()).all()
    )
    return {
        "status": "success",
        "colleges": [
            {
                "college_id": c.college_id,
                "college_code": c.college_code,
                "college_name": c.college_name,
                "is_active": c.is_active,
            }
            for c in colleges
        ],
    }


@router.post("/users/create")
def create_platform_user_or_admin(
    req: CreatePlatformUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    normalized_email = req.email.strip().lower()
    clean_name = req.name.strip()
    role = req.role.strip().lower()

    if not clean_name or "@" not in normalized_email:
        raise HTTPException(
            status_code=400, detail="Valid name and email are required."
        )

    if role not in {"admin", "college_admin", "trainer", "learner"}:
        raise HTTPException(status_code=400, detail="Invalid role specified.")

    db_role = "admin" if role in {"admin", "college_admin"} else role

    existing = (
        db.query(models.User).filter(models.User.email == normalized_email).first()
    )
    if existing:
        raise HTTPException(
            status_code=409, detail="A user with this email already exists."
        )

    resolved_college_id = req.college_id

    if resolved_college_id is None and req.college_name and req.college_name.strip():
        code = (
            req.college_code.strip().upper()
            if req.college_code and req.college_code.strip()
            else "".join(ch for ch in req.college_name.upper() if ch.isalnum())[:8]
        )
        existing_clg = (
            db.query(models.College).filter(models.College.college_code == code).first()
        )
        if existing_clg:
            resolved_college_id = existing_clg.college_id
        else:
            new_clg = models.College(
                college_name=req.college_name.strip(),
                college_code=code,
                is_active=True,
            )
            db.add(new_clg)
            db.flush()
            resolved_college_id = new_clg.college_id

    if db_role == "admin" and resolved_college_id is None:
        raise HTTPException(
            status_code=400,
            detail="College Admin must be assigned to an existing or new College.",
        )

    user = models.User(
        email=normalized_email,
        name=clean_name,
        role=db_role,
        college_id=resolved_college_id,
        is_active=True,
    )
    db.add(user)
    db.flush()

    if db_role == "admin":
        admin_link = models.CollegeAdmin(
            admin_user_id=user.id,
            college_id=resolved_college_id,
            is_active=True,
        )
        db.add(admin_link)
    elif db_role == "trainer":
        trainer_row = models.Trainer(
            user_id=user.id,
            college_id=resolved_college_id,
        )
        db.add(trainer_row)

    db.commit()

    record_audit_log(
        db,
        action="PLATFORM_USER_CREATED",
        resource_type="user",
        resource_id=str(user.id),
        actor=current_user,
        ip_address=request.client.host if request.client else None,
        details=f"Created {db_role} ({normalized_email}) for college_id={resolved_college_id}",
    )

    return {
        "status": "success",
        "message": f"{db_role.upper()} created successfully.",
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "college_id": user.college_id,
            "is_active": user.is_active,
        },
    }


def _resolve_or_create_college_course(
    db: Session,
    college_id: Optional[int],
    course_label: Optional[str],
) -> Optional[int]:
    if not college_id or not course_label or not course_label.strip():
        return None
    if not hasattr(models, "Course"):
        return None

    clean_course = course_label.strip()
    existing_course = (
        db.query(models.Course)
        .filter(
            models.Course.college_id == college_id,
            func.lower(models.Course.course_name) == clean_course.lower(),
        )
        .first()
    )
    if existing_course:
        return existing_course.course_id

    course_kwargs = {
        "college_id": college_id,
        "course_name": clean_course,
    }
    if hasattr(models.Course, "course_code"):
        code = "".join(ch for ch in clean_course.upper() if ch.isalnum())[:10] or "GEN"
        course_kwargs["course_code"] = code
    if hasattr(models.Course, "is_active"):
        course_kwargs["is_active"] = True

    new_course = models.Course(**course_kwargs)
    db.add(new_course)
    db.flush()
    return new_course.course_id


def _upsert_single_student_record(
    db: Session,
    item: StudentEntryItem,
    default_college_id: Optional[int],
) -> tuple[bool, str]:
    clean_name = (item.name or "").strip()
    roll_no = (item.roll_number or "").strip()
    raw_email = (item.email or "").strip().lower()

    if not clean_name:
        return False, "Missing student name"

    if not raw_email:
        if not roll_no:
            return (
                False,
                f"Skipped {clean_name}: neither email nor roll_number provided",
            )
        raw_email = f"{roll_no.lower()}@student.documind.com"

    target_college_id = item.college_id or default_college_id
    resolved_course_id = _resolve_or_create_college_course(
        db, target_college_id, item.course_name
    )

    user = db.query(models.User).filter(models.User.email == raw_email).first()
    if not user:
        user = models.User(
            email=raw_email,
            name=clean_name,
            role="learner",
            college_id=target_college_id,
            is_active=True,
        )
        db.add(user)
        db.flush()
    else:
        user.name = clean_name
        if target_college_id:
            user.college_id = target_college_id

    student_row = None
    if getattr(models.Student, "user_id", None) is not None:
        student_row = (
            db.query(models.Student).filter(models.Student.user_id == user.id).first()
        )
    if (
        not student_row
        and roll_no
        and getattr(models.Student, "roll_number", None) is not None
    ):
        student_row = (
            db.query(models.Student)
            .filter(models.Student.roll_number == roll_no)
            .first()
        )

    if not student_row:
        student_kwargs = {}
        if hasattr(models.Student, "user_id"):
            student_kwargs["user_id"] = user.id
        if hasattr(models.Student, "college_id") and target_college_id:
            student_kwargs["college_id"] = target_college_id
        if hasattr(models.Student, "email"):
            student_kwargs["email"] = raw_email
        student_row = models.Student(**student_kwargs)
        db.add(student_row)

    for attr in ("full_name", "student_name", "name"):
        if hasattr(student_row, attr):
            setattr(student_row, attr, clean_name)

    if roll_no:
        for attr in ("roll_number", "enrollment_no", "student_code"):
            if hasattr(student_row, attr):
                setattr(student_row, attr, roll_no)

    if resolved_course_id and hasattr(student_row, "course_id"):
        student_row.course_id = resolved_course_id

    if item.course_name:
        for attr in ("course_name", "course", "program", "branch", "department"):
            if hasattr(student_row, attr):
                setattr(student_row, attr, item.course_name.strip())

    if item.batch:
        for attr in ("batch", "batch_year", "academic_year"):
            if hasattr(student_row, attr):
                setattr(student_row, attr, str(item.batch).strip())

    if item.semester and hasattr(student_row, "semester"):
        setattr(student_row, "semester", str(item.semester).strip())

    if item.phone:
        for attr in ("phone", "mobile"):
            if hasattr(student_row, attr):
                setattr(student_row, attr, str(item.phone).strip())

    if target_college_id and hasattr(student_row, "college_id"):
        student_row.college_id = target_college_id

    return True, raw_email


@router.post("/students/bulk-upload")
def super_admin_bulk_upload_students(
    req: BulkStudentUploadRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    if not req.students:
        raise HTTPException(status_code=400, detail="No student rows provided.")

    created_count = 0
    errors = []

    for idx, item in enumerate(req.students, start=1):
        try:
            ok, info = _upsert_single_student_record(db, item, req.college_id)
            if ok:
                created_count += 1
            else:
                errors.append(f"Row {idx}: {info}")
        except Exception as exc:
            errors.append(f"Row {idx}: {str(exc)}")

    db.commit()

    record_audit_log(
        db,
        action="STUDENTS_BULK_IMPORTED",
        resource_type="student",
        actor=current_user,
        ip_address=request.client.host if request.client else None,
        details=f"Imported {created_count}/{len(req.students)} students (college_id={req.college_id})",
    )

    return {
        "status": "success",
        "imported_count": created_count,
        "total_rows": len(req.students),
        "errors": errors[:20],
    }


@router.get("/users")
def list_platform_users(
    search: str = "",
    role: str = "",
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    has_student_user_id = getattr(models.Student, "user_id", None) is not None
    has_student_college_id = getattr(models.Student, "college_id", None) is not None
    has_student_course_id = getattr(models.Student, "course_id", None) is not None

    if has_student_course_id:
        query = db.query(models.User, models.Student, models.College, models.Course)
    else:
        query = db.query(models.User, models.Student, models.College)

    if has_student_user_id:
        query = query.outerjoin(
            models.Student, models.Student.user_id == models.User.id
        )
    else:
        query = query.outerjoin(
            models.Student, models.Student.email == models.User.email
        )

    college_join_expr = (
        func.coalesce(models.Student.college_id, models.User.college_id)
        if has_student_college_id
        else models.User.college_id
    )
    query = query.outerjoin(
        models.College, models.College.college_id == college_join_expr
    )

    if has_student_course_id:
        query = query.outerjoin(
            models.Course, models.Course.course_id == models.Student.course_id
        )

    if search.strip():
        term = f"%{search.strip()}%"
        filters = [
            models.User.name.ilike(term),
            models.User.email.ilike(term),
            models.College.college_name.ilike(term),
        ]
        if has_student_course_id:
            filters.append(models.Course.course_name.ilike(term))
        for attr_name in (
            "full_name",
            "student_name",
            "name",
            "course",
            "course_name",
            "program",
            "branch",
            "batch",
        ):
            col_attr = getattr(models.Student, attr_name, None)
            if col_attr is not None:
                filters.append(col_attr.ilike(term))
        query = query.filter(or_(*filters))

    if role.strip() and role != "ALL":
        query = query.filter(models.User.role == role.strip())

    rows = query.order_by(models.User.created_at.desc()).limit(min(limit, 100)).all()

    results = []
    for row in rows:
        if has_student_course_id:
            u, st, clg, crs = row
        else:
            u, st, clg = row
            crs = None

        student_name = None
        if st:
            for attr_name in ("full_name", "student_name", "name"):
                val = getattr(st, attr_name, None)
                if val and str(val).strip():
                    student_name = str(val).strip()
                    break

        display_name = student_name if student_name else u.name

        college_name = (
            getattr(clg, "college_name", None) or getattr(clg, "college_code", None)
            if clg
            else None
        )

        course_name = None
        if crs:
            course_name = getattr(crs, "course_name", None) or getattr(
                crs, "course_code", None
            )
        if not course_name and st:
            for attr_name in (
                "course_name",
                "course",
                "program",
                "branch",
                "department",
            ):
                val = getattr(st, attr_name, None)
                if val and str(val).strip():
                    course_name = str(val).strip()
                    break

        batch_label = None
        if st:
            for attr_name in (
                "batch",
                "batch_year",
                "academic_year",
                "semester",
                "year",
            ):
                val = getattr(st, attr_name, None)
                if val is not None and str(val).strip():
                    batch_label = str(val).strip()
                    break

        results.append(
            {
                "id": u.id,
                "name": display_name,
                "email": u.email,
                "role": u.role,
                "college_id": u.college_id,
                "college_name": college_name,
                "course_name": course_name,
                "batch": batch_label,
                "is_active": u.is_active,
                "created_at": u.created_at.isoformat() if u.created_at else None,
            }
        )

    return {
        "status": "success",
        "count": len(results),
        "users": results,
    }


@router.patch("/users/{user_id}/toggle-active")
def toggle_user_active_status(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    if user_id == current_user.id:
        raise HTTPException(
            status_code=400, detail="Cannot deactivate your own Super Admin account."
        )

    target = db.query(models.User).filter(models.User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")

    new_state = not bool(target.is_active)
    target.is_active = new_state

    student_row = (
        db.query(models.Student).filter(models.Student.user_id == target.id).first()
    )
    if student_row and hasattr(student_row, "is_active"):
        student_row.is_active = new_state

    trainer_row = (
        db.query(models.Trainer).filter(models.Trainer.user_id == target.id).first()
    )
    if trainer_row and hasattr(trainer_row, "is_active"):
        trainer_row.is_active = new_state

    if not new_state and hasattr(models, "SuperAdminSession"):
        db.query(models.SuperAdminSession).filter(
            models.SuperAdminSession.user_id == target.id,
            models.SuperAdminSession.revoked_at.is_(None),
        ).update({"revoked_at": datetime.now(timezone.utc)})

    db.commit()

    record_audit_log(
        db,
        action="USER_SUSPENDED" if not new_state else "USER_ACTIVATED",
        resource_type="user",
        resource_id=str(target.id),
        actor=current_user,
        ip_address=request.client.host if request.client else None,
        details=f"Set is_active={new_state} for {target.email} ({target.role})",
    )
    return {"status": "success", "id": target.id, "is_active": new_state}


@router.get("/audit-logs")
def list_audit_logs(
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(require_super_admin),
):
    logs = (
        db.query(models.AuditLog)
        .order_by(models.AuditLog.created_at.desc())
        .limit(min(limit, 100))
        .all()
    )
    return {
        "status": "success",
        "logs": [
            {
                "id": ev.id,
                "action": ev.action,
                "resource_type": ev.resource_type,
                "resource_id": ev.resource_id,
                "status": ev.status,
                "actor_email": ev.actor_email,
                "actor_role": ev.actor_role,
                "ip_address": ev.ip_address,
                "details": ev.details,
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
            }
            for ev in logs
        ],
    }
