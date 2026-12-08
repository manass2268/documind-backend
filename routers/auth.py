from datetime import datetime, timedelta, timezone
import inspect
import random
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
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
        # Block suspended accounts immediately before updating or returning session data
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


@router.post("/send-otp")
async def send_otp_endpoint(req: EmailRequest, db: Session = Depends(get_db)):
    normalized_email = req.email.strip().lower()

    # Prevent suspended users from requesting login OTPs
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
