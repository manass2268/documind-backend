from datetime import datetime, timedelta, timezone
import inspect
import random
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import Session

from core.database import get_db
from core import models
from services.email_service import send_real_otp_email

router = APIRouter(tags=["Authentication"])

generated_otps: dict[str, dict] = {}
OTP_EXPIRY_MINUTES = 10


class AuthSyncRequest(BaseModel):
    firebase_uid: str
    email: EmailStr
    name: str
    role: str = "learner"
    college_id: Optional[int] = None
    college_code: Optional[str] = None


class EmailRequest(BaseModel):
    email: EmailStr


class VerifyRequest(BaseModel):
    email: EmailStr
    otp: str


class AdminStudentItem(BaseModel):
    name: str
    roll_number: str
    email: str
    course_name: str
    batch: str
    college_id: Optional[int] = None


class AdminBulkStudentRequest(BaseModel):
    admin_email: str
    students: list[AdminStudentItem]


class AdminStudentStatusRequest(BaseModel):
    admin_email: str
    is_active: bool


def _resolve_college_id(
    db: Session,
    college_id: Optional[int],
    college_code: Optional[str],
) -> Optional[int]:
    if college_id is not None:
        college = (
            db.query(models.College)
            .filter(
                models.College.college_id == college_id,
                models.College.is_active == True,
            )
            .first()
        )
        if not college:
            raise HTTPException(
                status_code=404, detail="Invalid or inactive college_id."
            )
        return college.college_id

    if college_code:
        college = (
            db.query(models.College)
            .filter(
                models.College.college_code == college_code.strip(),
                models.College.is_active == True,
            )
            .first()
        )
        if not college:
            raise HTTPException(
                status_code=404, detail="Invalid or inactive college_code."
            )
        return college.college_id

    return None


def _verify_college_admin(db: Session, admin_email: str) -> models.User:
    clean_email = (admin_email or "").strip().lower()
    if not clean_email:
        raise HTTPException(status_code=400, detail="admin_email is required.")

    admin_user = db.query(models.User).filter(models.User.email == clean_email).first()
    if (
        not admin_user
        or admin_user.role not in {"admin", "super_admin"}
        or not admin_user.is_active
    ):
        raise HTTPException(status_code=403, detail="Unauthorized college admin.")

    if admin_user.role == "admin":
        if not admin_user.college_id:
            raise HTTPException(
                status_code=403, detail="Admin is not mapped to any college."
            )
        admin_link = (
            db.query(models.CollegeAdmin)
            .filter(
                models.CollegeAdmin.admin_user_id == admin_user.id,
                models.CollegeAdmin.college_id == admin_user.college_id,
                models.CollegeAdmin.is_active == True,
            )
            .first()
        )
        if not admin_link:
            raise HTTPException(
                status_code=403, detail="College admin mapping is inactive."
            )

    return admin_user


@router.post("/sync")
def sync_user_with_postgres(req: AuthSyncRequest, db: Session = Depends(get_db)):
    normalized_email = req.email.strip().lower()
    user = db.query(models.User).filter(models.User.email == normalized_email).first()

    if not user:
        safe_role = req.role if req.role in {"learner", "trainer"} else "learner"
        resolved_college_id = _resolve_college_id(db, req.college_id, req.college_code)

        user = models.User(
            firebase_uid=req.firebase_uid,
            email=normalized_email,
            name=req.name.strip(),
            role=safe_role,
            college_id=resolved_college_id,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        if not user.is_active:
            raise HTTPException(
                status_code=403,
                detail="ACCOUNT_SUSPENDED: Your account has been suspended by Super Admin. Please contact support.",
            )

        updated = False
        if not user.firebase_uid and req.firebase_uid:
            user.firebase_uid = req.firebase_uid
            updated = True

        if (
            user.role != "super_admin"
            and user.college_id is None
            and (req.college_id is not None or req.college_code)
        ):
            user.college_id = _resolve_college_id(db, req.college_id, req.college_code)
            updated = True

        if updated:
            db.commit()
            db.refresh(user)

    if not user.is_active:
        raise HTTPException(
            status_code=403,
            detail="ACCOUNT_SUSPENDED: Your account has been suspended by Super Admin. Please contact support.",
        )

    if user.role == "admin":
        admin_link = (
            db.query(models.CollegeAdmin)
            .filter(
                models.CollegeAdmin.admin_user_id == user.id,
                models.CollegeAdmin.is_active == True,
            )
            .first()
        )
        if not admin_link or user.college_id != admin_link.college_id:
            raise HTTPException(
                status_code=403,
                detail="Admin account is not assigned to an active college.",
            )

    return {
        "status": "success",
        "message": "User synchronized successfully",
        "data": {
            "id": user.id,
            "firebase_uid": user.firebase_uid,
            "name": user.name,
            "email": user.email,
            "role": user.role,
            "college_id": user.college_id,
            "college_name": user.college.college_name if user.college else None,
        },
    }


@router.get("/admin/students")
def get_admin_students(
    admin_email: str = Query(...),
    db: Session = Depends(get_db),
):
    admin_user = _verify_college_admin(db, admin_email)
    query = db.query(models.User).filter(models.User.role == "learner")
    if admin_user.role == "admin":
        query = query.filter(models.User.college_id == admin_user.college_id)

    users = query.order_by(models.User.id.desc()).all()

    student_profiles = {}
    if hasattr(models, "Student"):
        prof_query = db.query(models.Student)
        if admin_user.role == "admin":
            prof_query = prof_query.filter(
                models.Student.college_id == admin_user.college_id
            )
        for sp in prof_query.all():
            student_profiles[sp.user_id] = sp

    students_out = []
    for u in users:
        sp = student_profiles.get(u.id)
        students_out.append(
            {
                "id": u.id,
                "name": u.name,
                "email": u.email,
                "roll_number": (
                    getattr(sp, "roll_no", None)
                    or getattr(sp, "roll_number", None)
                    or getattr(u, "roll_no", None)
                    or getattr(u, "roll_number", None)
                ),
                "course_name": (
                    getattr(sp, "course_name", None) or getattr(u, "course_name", None)
                ),
                "batch": (getattr(sp, "batch", None) or getattr(u, "batch", None)),
                "college_id": u.college_id,
                "is_active": bool(u.is_active),
            }
        )

    return {
        "college_id": admin_user.college_id,
        "total": len(students_out),
        "students": students_out,
    }


@router.post("/admin/students/bulk-upload")
def bulk_upload_admin_students(
    payload: AdminBulkStudentRequest,
    db: Session = Depends(get_db),
):
    admin_user = _verify_college_admin(db, payload.admin_email)
    created, updated = 0, 0

    for item in payload.students:
        email = item.email.strip().lower()
        clean_name = item.name.strip()
        clean_roll = item.roll_number.strip()
        clean_course = item.course_name.strip()
        clean_batch = item.batch.strip()
        target_college_id = admin_user.college_id or item.college_id

        existing = db.query(models.User).filter(models.User.email == email).first()

        if existing:
            if existing.role in {"admin", "super_admin"}:
                continue
            existing.name = clean_name
            existing.college_id = target_college_id
            existing.is_active = True
            if hasattr(existing, "roll_no"):
                existing.roll_no = clean_roll
            if hasattr(existing, "roll_number"):
                existing.roll_number = clean_roll
            if hasattr(existing, "course_name"):
                existing.course_name = clean_course
            if hasattr(existing, "batch"):
                existing.batch = clean_batch
            user_obj = existing
            updated += 1
        else:
            user_obj = models.User(
                name=clean_name,
                email=email,
                role="learner",
                college_id=target_college_id,
                is_active=True,
            )
            if hasattr(user_obj, "roll_no"):
                user_obj.roll_no = clean_roll
            if hasattr(user_obj, "roll_number"):
                user_obj.roll_number = clean_roll
            if hasattr(user_obj, "course_name"):
                user_obj.course_name = clean_course
            if hasattr(user_obj, "batch"):
                user_obj.batch = clean_batch
            db.add(user_obj)
            db.flush()
            created += 1

        # Upsert into models.Student with exact column `roll_no`
        if hasattr(models, "Student") and target_college_id:
            sp = (
                db.query(models.Student)
                .filter(models.Student.user_id == user_obj.id)
                .first()
            )
            if not sp:
                sp = models.Student(
                    user_id=user_obj.id,
                    college_id=target_college_id,
                    roll_no=clean_roll,
                )
                if hasattr(sp, "managed_by_admin_id"):
                    sp.managed_by_admin_id = admin_user.id
                db.add(sp)
            else:
                if hasattr(sp, "roll_no"):
                    sp.roll_no = clean_roll
            if hasattr(sp, "roll_number"):
                sp.roll_number = clean_roll
            if hasattr(sp, "course_name"):
                sp.course_name = clean_course
            if hasattr(sp, "batch"):
                sp.batch = clean_batch

    db.commit()
    return {
        "status": "success",
        "created": created,
        "updated": updated,
        "college_id": admin_user.college_id,
    }


@router.patch("/admin/students/{user_id}/status")
def toggle_admin_student_status(
    user_id: int,
    payload: AdminStudentStatusRequest,
    db: Session = Depends(get_db),
):
    admin_user = _verify_college_admin(db, payload.admin_email)
    student = (
        db.query(models.User)
        .filter(models.User.id == user_id, models.User.role == "learner")
        .first()
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")

    if admin_user.role == "admin" and student.college_id != admin_user.college_id:
        raise HTTPException(
            status_code=403, detail="Student belongs to another college."
        )

    student.is_active = payload.is_active
    db.commit()
    return {
        "status": "success",
        "id": student.id,
        "is_active": bool(student.is_active),
    }


@router.post("/send-otp")
async def send_otp_endpoint(req: EmailRequest, db: Session = Depends(get_db)):
    normalized_email = req.email.strip().lower()

    existing_user = (
        db.query(models.User).filter(models.User.email == normalized_email).first()
    )
    if existing_user and not existing_user.is_active:
        raise HTTPException(
            status_code=403,
            detail="ACCOUNT_SUSPENDED: Your account has been suspended by Super Admin.",
        )

    otp_code = f"{random.randint(100000, 999999)}"
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=OTP_EXPIRY_MINUTES)

    try:
        result = send_real_otp_email(normalized_email, otp_code)
        if inspect.isawaitable(result):
            await result
    except Exception as exc:
        print(f"OTP email send failed for {normalized_email}: {exc}")
        raise HTTPException(
            status_code=502,
            detail=f"Failed to send OTP email: {str(exc)}",
        )

    generated_otps[normalized_email] = {
        "otp": otp_code,
        "expires_at": expires_at,
    }
    print(f"OTP sent to {normalized_email} (expires {expires_at.isoformat()})")

    return {
        "status": "success",
        "message": "OTP sent successfully to your email!",
    }


@router.post("/verify-otp")
async def verify_otp_endpoint(req: VerifyRequest, db: Session = Depends(get_db)):
    normalized_email = req.email.strip().lower()

    existing_user = (
        db.query(models.User).filter(models.User.email == normalized_email).first()
    )
    if existing_user and not existing_user.is_active:
        raise HTTPException(
            status_code=403,
            detail="ACCOUNT_SUSPENDED: Your account has been suspended by Super Admin.",
        )

    record = generated_otps.get(normalized_email)

    if not record:
        raise HTTPException(
            status_code=400,
            detail="No OTP found for this email. Please request a new one.",
        )

    if datetime.now(timezone.utc) > record["expires_at"]:
        del generated_otps[normalized_email]
        raise HTTPException(
            status_code=400,
            detail="OTP has expired. Please request a new one.",
        )

    if req.otp.strip() == record["otp"]:
        del generated_otps[normalized_email]
        return {"status": "success", "message": "OTP Verified Successfully!"}

    raise HTTPException(status_code=400, detail="Invalid Verification Code.")
