"""
Additive database models for the HRMS Leave & Attendance Regularization Assistant.
All tables are new; zero existing tables are altered.
"""
from datetime import datetime
from sqlalchemy import (
    Column,
    Integer,
    String,
    Text,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    JSON,
)
from sqlalchemy.orm import relationship
from app.database import Base


class HRLeavePolicyDocument(Base):
    """HR-approved leave & attendance policy document with version & effective date."""
    __tablename__ = "hr_leave_policy_documents"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    version = Column(String(50), nullable=False)
    effective_date = Column(Date, nullable=False)
    is_active = Column(Boolean, default=False, index=True)
    source_filename = Column(String(255), nullable=True)
    raw_content = Column(Text, nullable=False)
    created_by_user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    chunks = relationship(
        "HRLeavePolicyChunk",
        back_populates="policy",
        cascade="all, delete-orphan",
        order_by="HRLeavePolicyChunk.chunk_index",
    )


class HRLeavePolicyChunk(Base):
    """Section-tagged chunks of a policy document for RAG retrieval."""
    __tablename__ = "hr_leave_policy_chunks"

    id = Column(Integer, primary_key=True, index=True)
    policy_id = Column(Integer, ForeignKey("hr_leave_policy_documents.id", ondelete="CASCADE"), index=True)
    section_ref = Column(String(100), nullable=False, default="General")
    heading = Column(String(255), nullable=False, default="")
    content = Column(Text, nullable=False)
    chunk_index = Column(Integer, default=0)

    policy = relationship("HRLeavePolicyDocument", back_populates="chunks")


class HRLeaveAssistantSession(Base):
    """Conversational session (standard chat or 10-day regularization nudge)."""
    __tablename__ = "hr_leave_assistant_sessions"

    id = Column(String(64), primary_key=True, index=True)  # UUID
    employee_id = Column(Integer, ForeignKey("hr_employees.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    session_type = Column(String(30), default="chat")  # "chat" | "regularization_nudge"
    title = Column(String(200), default="Leave Assistant")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    messages = relationship(
        "HRLeaveAssistantMessage",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="HRLeaveAssistantMessage.created_at",
    )


class HRLeaveAssistantMessage(Base):
    """Single message in an assistant conversation."""
    __tablename__ = "hr_leave_assistant_messages"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(64), ForeignKey("hr_leave_assistant_sessions.id", ondelete="CASCADE"), index=True)
    role = Column(String(20), nullable=False)  # "user" | "assistant" | "tool"
    content = Column(Text, nullable=False)
    structured_payload = Column(JSON, nullable=True)  # preview card, citations, regularization card, status card
    created_at = Column(DateTime, default=datetime.utcnow)

    session = relationship("HRLeaveAssistantSession", back_populates="messages")


class HRLeaveAssistantAudit(Base):
    """Full traceability audit log linking preview -> policy version -> confirmation -> HRMS request."""
    __tablename__ = "hr_leave_assistant_audits"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(String(64), nullable=True, index=True)
    employee_id = Column(Integer, ForeignKey("hr_employees.id"), nullable=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    action_type = Column(String(40), nullable=False, index=True)
    # query | preview | confirm | cancel_preview | submit_success | submit_error |
    # regularization_nudge | biometric_flag | month_end_payroll_draft | handoff | rbac_denied
    request_payload = Column(JSON, nullable=True)
    preview_result = Column(JSON, nullable=True)
    policy_version = Column(String(50), nullable=True)
    policy_sections = Column(JSON, nullable=True)
    advice_shown = Column(Text, nullable=True)
    confirmation_status = Column(String(30), nullable=True)  # pending | confirmed | cancelled | failed
    leave_request_id = Column(Integer, ForeignKey("hr_leave_requests.id"), nullable=True)
    onduty_request_id = Column(Integer, ForeignKey("hr_onduty_requests.id"), nullable=True)
    idempotency_key = Column(String(64), unique=True, nullable=True, index=True)
    error_detail = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class HRRegularizationNudge(Base):
    """Tracks 10-day absent regularization nudges per employee per period to avoid duplicate alerts."""
    __tablename__ = "hr_regularization_nudges"

    id = Column(Integer, primary_key=True, index=True)
    employee_id = Column(Integer, ForeignKey("hr_employees.id"), nullable=False, index=True)
    period_key = Column(String(32), nullable=False, index=True)  # e.g. "2026-12-P1"
    absent_dates = Column(JSON, default=list)                    # ["2026-12-03", ...]
    suggested_balances = Column(JSON, default=dict)              # {"CL": 4.0, "SL": 3.0, "PL": 8.0}
    status = Column(String(30), default="pending", index=True)   # pending | resolved | flagged_biometric | expired
    session_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    resolved_at = Column(DateTime, nullable=True)
