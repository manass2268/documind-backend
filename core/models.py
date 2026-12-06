from sqlalchemy import (
    Column,
    Integer,
    String,
    Boolean,
    DateTime,
    ForeignKey,
    UniqueConstraint,
    PrimaryKeyConstraint,
)
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship

from core.database import Base


# ==================================================
# 0. COLLEGES (Auto-generated college_id by Super Admin)
# ==================================================
class College(Base):
    __tablename__ = "colleges"

    # Auto-generated primary key whenever Super Admin creates a college
    college_id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    college_code = Column(String(50), unique=True, index=True, nullable=True)
    college_name = Column(String(200), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    users = relationship("User", back_populates="college")
    admins = relationship("CollegeAdmin", back_populates="college")
    departments = relationship("Department", back_populates="college")
    courses = relationship("Course", back_populates="college")
    batches = relationship("Batch", back_populates="college")
    sections = relationship("Section", back_populates="college")
    students = relationship("Student", back_populates="college")
    trainers = relationship("Trainer", back_populates="college")
    subjects = relationship("Subject", back_populates="college")
    enrollments = relationship("StudentEnrollment", back_populates="college")
    teaching_assignments = relationship("TeachingAssignment", back_populates="college")


# ==================================================
# 1. USERS
# Central account table (super_admin, admin, trainer, learner)
# ==================================================
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)

    # Locked to a specific college for admin / trainer / learner.
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )

    firebase_uid = Column(String(128), unique=True, index=True, nullable=True)
    email = Column(String(255), unique=True, index=True, nullable=False)
    name = Column(String(150), nullable=False)

    # Roles: "super_admin" | "admin" | "trainer" | "learner"
    role = Column(String(30), nullable=False, default="learner")
    is_active = Column(Boolean, nullable=False, default=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    college = relationship("College", back_populates="users")
    admin_assignments = relationship(
        "CollegeAdmin",
        back_populates="admin_user",
        foreign_keys="CollegeAdmin.admin_user_id",
    )
    student_profile = relationship(
        "Student",
        back_populates="user",
        uselist=False,
        foreign_keys="Student.user_id",
    )
    trainer_profile = relationship(
        "Trainer",
        back_populates="user",
        uselist=False,
        foreign_keys="Trainer.user_id",
    )


# ==================================================
# 1B. COLLEGE ADMINS (Locks an Admin to one College)
# Composite PK: (college_id, admin_user_id)
# ==================================================
class CollegeAdmin(Base):
    __tablename__ = "college_admins"

    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        nullable=False,
    )
    admin_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    assigned_by_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_active = Column(Boolean, nullable=False, default=True)
    assigned_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        PrimaryKeyConstraint("college_id", "admin_user_id", name="pk_college_admin"),
        UniqueConstraint("admin_user_id", name="uq_one_college_per_admin"),
    )

    college = relationship("College", back_populates="admins")
    admin_user = relationship(
        "User",
        back_populates="admin_assignments",
        foreign_keys=[admin_user_id],
    )


# ==================================================
# 2. DEPARTMENTS (Scoped per college)
# ==================================================
class Department(Base):
    __tablename__ = "departments"

    department_id = Column(Integer, primary_key=True, index=True)
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    department_name = Column(String(150), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "college_id",
            "department_name",
            name="uq_college_department_name",
        ),
    )

    college = relationship("College", back_populates="departments")
    courses = relationship("Course", back_populates="department")
    trainers = relationship("Trainer", back_populates="department")


# ==================================================
# 3. COURSES (Scoped per college)
# ==================================================
class Course(Base):
    __tablename__ = "courses"

    course_id = Column(Integer, primary_key=True, index=True)
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    department_id = Column(
        Integer,
        ForeignKey("departments.department_id", ondelete="CASCADE"),
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    course_name = Column(String(100), nullable=False)
    duration_years = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "college_id",
            "course_name",
            name="uq_college_course_name",
        ),
    )

    college = relationship("College", back_populates="courses")
    department = relationship("Department", back_populates="courses")
    batches = relationship("Batch", back_populates="course")


# ==================================================
# 4. TRAINERS (Scoped per college)
# ==================================================
class Trainer(Base):
    __tablename__ = "trainers"

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    department_id = Column(
        Integer,
        ForeignKey("departments.department_id", ondelete="RESTRICT"),
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    phone = Column(String(25), nullable=True)
    designation = Column(String(100), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)

    college = relationship("College", back_populates="trainers")
    user = relationship(
        "User", back_populates="trainer_profile", foreign_keys=[user_id]
    )
    department = relationship("Department", back_populates="trainers")
    teaching_assignments = relationship("TeachingAssignment", back_populates="trainer")


# ==================================================
# 5. BATCHES (Scoped per college)
# ==================================================
class Batch(Base):
    __tablename__ = "batches"

    batch_id = Column(Integer, primary_key=True, index=True)
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    course_id = Column(
        Integer,
        ForeignKey("courses.course_id", ondelete="CASCADE"),
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    batch_name = Column(String(100), nullable=False)
    academic_session = Column(String(30), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)

    __table_args__ = (
        UniqueConstraint(
            "college_id",
            "course_id",
            "batch_name",
            "academic_session",
            name="uq_college_course_batch_session",
        ),
    )

    college = relationship("College", back_populates="batches")
    course = relationship("Course", back_populates="batches")
    sections = relationship("Section", back_populates="batch")


# ==================================================
# 6. SECTIONS (Scoped per college)
# ==================================================
class Section(Base):
    __tablename__ = "sections"

    section_id = Column(Integer, primary_key=True, index=True)
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    batch_id = Column(
        Integer,
        ForeignKey("batches.batch_id", ondelete="CASCADE"),
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    section_name = Column(String(30), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)

    __table_args__ = (
        UniqueConstraint(
            "batch_id",
            "section_name",
            name="uq_batch_section",
        ),
    )

    college = relationship("College", back_populates="sections")
    batch = relationship("Batch", back_populates="sections")
    student_enrollments = relationship("StudentEnrollment", back_populates="section")
    teaching_assignments = relationship("TeachingAssignment", back_populates="section")


# ==================================================
# 7. STUDENTS (Scoped per college; roll_no unique per college)
# ==================================================
class Student(Base):
    __tablename__ = "students"

    student_id = Column(Integer, primary_key=True, index=True)
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    roll_no = Column(String(50), index=True, nullable=False)

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    phone_no = Column(String(20), nullable=True)
    father_name = Column(String(150), nullable=True)
    father_phone_no = Column(String(20), nullable=True)
    admission_status = Column(String(30), nullable=False, default="active")

    __table_args__ = (
        UniqueConstraint(
            "college_id",
            "roll_no",
            name="uq_college_student_roll_no",
        ),
    )

    college = relationship("College", back_populates="students")
    user = relationship(
        "User", back_populates="student_profile", foreign_keys=[user_id]
    )
    enrollments = relationship("StudentEnrollment", back_populates="student")


# ==================================================
# 8. STUDENT ENROLLMENTS (Scoped per college)
# Composite PK: student_id + section_id
# ==================================================
class StudentEnrollment(Base):
    __tablename__ = "student_enrollments"

    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    student_id = Column(
        Integer,
        ForeignKey("students.student_id", ondelete="CASCADE"),
        nullable=False,
    )
    section_id = Column(
        Integer,
        ForeignKey("sections.section_id", ondelete="CASCADE"),
        nullable=False,
    )

    enrolled_at = Column(DateTime(timezone=True), server_default=func.now())
    status = Column(String(30), nullable=False, default="active")

    __table_args__ = (
        PrimaryKeyConstraint(
            "student_id",
            "section_id",
            name="pk_student_enrollment",
        ),
    )

    college = relationship("College", back_populates="enrollments")
    student = relationship("Student", back_populates="enrollments")
    section = relationship("Section", back_populates="student_enrollments")


# ==================================================
# 9. SUBJECTS (Scoped per college)
# ==================================================
class Subject(Base):
    __tablename__ = "subjects"

    subject_id = Column(Integer, primary_key=True, index=True)
    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    managed_by_admin_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    subject_name = Column(String(150), nullable=False)
    subject_code = Column(String(50), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "college_id",
            "subject_name",
            name="uq_college_subject_name",
        ),
        UniqueConstraint(
            "college_id",
            "subject_code",
            name="uq_college_subject_code",
        ),
    )

    college = relationship("College", back_populates="subjects")
    teaching_assignments = relationship("TeachingAssignment", back_populates="subject")


# ==================================================
# 10. TEACHING ASSIGNMENTS (Scoped per college)
# Composite PK: trainer_user_id + section_id + subject_id
# ==================================================
class TeachingAssignment(Base):
    __tablename__ = "teaching_assignments"

    college_id = Column(
        Integer,
        ForeignKey("colleges.college_id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    trainer_user_id = Column(
        Integer,
        ForeignKey("trainers.user_id", ondelete="CASCADE"),
        nullable=False,
    )
    section_id = Column(
        Integer,
        ForeignKey("sections.section_id", ondelete="CASCADE"),
        nullable=False,
    )
    subject_id = Column(
        Integer,
        ForeignKey("subjects.subject_id", ondelete="CASCADE"),
        nullable=False,
    )

    assigned_at = Column(DateTime(timezone=True), server_default=func.now())
    is_active = Column(Boolean, nullable=False, default=True)

    __table_args__ = (
        PrimaryKeyConstraint(
            "trainer_user_id",
            "section_id",
            "subject_id",
            name="pk_teaching_assignment",
        ),
    )

    college = relationship("College", back_populates="teaching_assignments")
    trainer = relationship("Trainer", back_populates="teaching_assignments")
    section = relationship("Section", back_populates="teaching_assignments")
    subject = relationship("Subject", back_populates="teaching_assignments")


# ==================================================
# 11. SUPER ADMIN CREDENTIALS & MFA (Separate from normal users)
# ==================================================
class SuperAdminSecurity(Base):
    __tablename__ = "super_admin_security"

    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    password_hash = Column(String(255), nullable=False)  # Argon2id hash
    totp_secret = Column(String(64), nullable=False)
    mfa_enabled = Column(Boolean, nullable=False, default=True)
    failed_attempts = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    last_login_ip = Column(String(64), nullable=True)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user = relationship("User")


# ==================================================
# 12. SUPER ADMIN SESSIONS (HTTP-only Cookie + CSRF + Revocation)
# ==================================================
class SuperAdminSession(Base):
    __tablename__ = "super_admin_sessions"

    id = Column(Integer, primary_key=True, index=True)
    session_token_hash = Column(String(128), unique=True, index=True, nullable=False)
    csrf_token = Column(String(128), nullable=False)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    ip_address = Column(String(64), nullable=True)
    user_agent = Column(String(300), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User")


# ==================================================
# 13. AUDIT & SECURITY LOGS (Immutable trace for privileged actions)
# ==================================================
class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    actor_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_email = Column(String(255), nullable=True)
    actor_role = Column(String(30), nullable=True)
    college_id = Column(
        Integer, ForeignKey("colleges.college_id", ondelete="SET NULL"), nullable=True
    )
    action = Column(String(120), index=True, nullable=False)
    resource_type = Column(String(80), nullable=False)
    resource_id = Column(String(80), nullable=True)
    status = Column(
        String(30), nullable=False, default="success"
    )  # success | denied | failed
    ip_address = Column(String(64), nullable=True)
    details = Column(String(1000), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
