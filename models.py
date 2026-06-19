from datetime import datetime
from enum import Enum
from sqlalchemy import create_engine, Column, Integer, String, Float, DateTime, Text, Boolean, ForeignKey, JSON
from sqlalchemy.orm import declarative_base, relationship, sessionmaker
from sqlalchemy_utils import database_exists, create_database

from config import DATABASE_URL

Base = declarative_base()
engine = create_engine(DATABASE_URL, echo=False)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class ReleaseStatus(str, Enum):
    PENDING = '待审核'
    PRE_CHECK_PASS = '前置检查通过'
    PRE_CHECK_FAIL = '前置检查失败'
    APPROVING = '审批中'
    APPROVED = '审批通过'
    APPROVED_REJECTED = '审批拒绝'
    GRAY_RELEASING = '灰度发布中'
    RELEASE_FAILED = '发布失败待处理'
    RELEASED = '已发布'
    MONITORING = '监控中'
    ROLLBACK_TRIGGERED = '触发回滚'
    ROLLBACK_COMPLETED = '回滚完成'
    ROLLBACK_FAILED = '回滚失败'
    COMPLETED = '已完成'


class RiskLevel(str, Enum):
    NON_TRADING_HOUR = '非交易时间上线'
    TRADING_HOUR_URGENT = '交易时间紧急修复'
    SETTLEMENT_FAILURE = '清算故障处置'


class PreCheckItem(Base):
    __tablename__ = 'pre_check_items'

    id = Column(Integer, primary_key=True)
    release_id = Column(Integer, ForeignKey('release_requests.id'))
    check_type = Column(String(50), nullable=False)
    check_name = Column(String(100), nullable=False)
    check_value = Column(Float, nullable=False)
    threshold = Column(Float, nullable=False)
    passed = Column(Boolean, default=False)
    check_time = Column(DateTime, default=datetime.now)
    details = Column(JSON)

    release = relationship("ReleaseRequest", back_populates="pre_checks")


class ApprovalRecord(Base):
    __tablename__ = 'approval_records'

    id = Column(Integer, primary_key=True)
    release_id = Column(Integer, ForeignKey('release_requests.id'))
    approver_role = Column(String(50), nullable=False)
    approver_name = Column(String(50), nullable=False)
    approval_step = Column(Integer, nullable=False)
    status = Column(String(20), default='待审批')
    comment = Column(Text)
    approval_time = Column(DateTime)
    created_at = Column(DateTime, default=datetime.now)

    release = relationship("ReleaseRequest", back_populates="approvals")


class GrayReleaseStep(Base):
    __tablename__ = 'gray_release_steps'

    id = Column(Integer, primary_key=True)
    release_id = Column(Integer, ForeignKey('release_requests.id'))
    step_number = Column(Integer, nullable=False)
    percentage = Column(Float, nullable=False)
    departments = Column(JSON, nullable=False)
    failed_departments = Column(JSON)
    status = Column(String(20), default='待执行')
    start_time = Column(DateTime)
    end_time = Column(DateTime)
    monitor_result = Column(JSON)

    release = relationship("ReleaseRequest", back_populates="gray_steps")


class MonitorRecord(Base):
    __tablename__ = 'monitor_records'

    id = Column(Integer, primary_key=True)
    release_id = Column(Integer, ForeignKey('release_requests.id'))
    gray_step_id = Column(Integer, ForeignKey('gray_release_steps.id'))
    monitor_time = Column(DateTime, default=datetime.now)
    market_data_latency_ms = Column(Float)
    order_failure_rate = Column(Float)
    trade_abnormal_rate = Column(Float)
    fund_freeze_error_rate = Column(Float)
    alerts = Column(JSON)
    is_normal = Column(Boolean, default=True)

    release = relationship("ReleaseRequest", back_populates="monitor_records")
    gray_step = relationship("GrayReleaseStep")


class RollbackRecord(Base):
    __tablename__ = 'rollback_records'

    id = Column(Integer, primary_key=True)
    release_id = Column(Integer, ForeignKey('release_requests.id'))
    trigger_reason = Column(String(200), nullable=False)
    trigger_alert = Column(JSON)
    rollback_start_time = Column(DateTime, default=datetime.now)
    rollback_end_time = Column(DateTime)
    affected_investors_count = Column(Integer, default=0)
    affected_trades_count = Column(Integer, default=0)
    root_cause = Column(Text)
    regulatory_explanation = Column(Text)
    rollback_status = Column(String(20), default='执行中')
    rollback_report_path = Column(String(200))
    previous_version = Column(String(50))
    notifications_sent = Column(JSON, default=[])
    created_at = Column(DateTime, default=datetime.now)

    release = relationship("ReleaseRequest", back_populates="rollback")


class RollbackDrill(Base):
    __tablename__ = 'rollback_drills'

    id = Column(Integer, primary_key=True)
    drill_name = Column(String(200), nullable=False)
    drill_type = Column(String(50), nullable=False)
    target_version = Column(String(50), nullable=False)
    scenario = Column(Text)
    drill_plan = Column(JSON)
    order_validation_result = Column(JSON)
    trade_validation_result = Column(JSON)
    settlement_validation_result = Column(JSON)
    overall_result = Column(String(20), default='待执行')
    start_time = Column(DateTime)
    end_time = Column(DateTime)
    created_by = Column(String(50), nullable=False)
    created_at = Column(DateTime, default=datetime.now)
    report_path = Column(String(200))


class WeeklyReport(Base):
    __tablename__ = 'weekly_reports'

    id = Column(Integer, primary_key=True)
    report_date = Column(DateTime, default=datetime.now)
    week_start = Column(DateTime, nullable=False)
    week_end = Column(DateTime, nullable=False)
    total_releases = Column(Integer, default=0)
    successful_releases = Column(Integer, default=0)
    release_success_rate = Column(Float, default=0.0)
    rollback_count = Column(Integer, default=0)
    avg_market_latency = Column(Float, default=0.0)
    avg_order_failure_rate = Column(Float, default=0.0)
    avg_trade_abnormal_rate = Column(Float, default=0.0)
    pdf_report_path = Column(String(200))
    excel_report_path = Column(String(200))
    created_at = Column(DateTime, default=datetime.now)


class AuditLog(Base):
    __tablename__ = 'audit_logs'

    id = Column(Integer, primary_key=True)
    operation_id = Column(String(64), unique=True, nullable=False)
    operation_type = Column(String(50), nullable=False)
    operator = Column(String(50), nullable=False)
    operation_time = Column(DateTime, default=datetime.now)
    details = Column(JSON, nullable=False)
    previous_hash = Column(String(64))
    current_hash = Column(String(64), nullable=False)
    signature = Column(String(128), nullable=False)


class ReleaseRequest(Base):
    __tablename__ = 'release_requests'

    id = Column(Integer, primary_key=True)
    request_id = Column(String(32), unique=True, nullable=False)
    version = Column(String(50), nullable=False)
    previous_version = Column(String(50))
    title = Column(String(200), nullable=False)
    description = Column(Text)
    risk_level = Column(String(50), nullable=False)
    submitter = Column(String(50), nullable=False)
    submit_time = Column(DateTime, default=datetime.now)
    departments = Column(JSON, nullable=False)
    trade_types = Column(JSON, nullable=False)
    status = Column(String(30), default=ReleaseStatus.PENDING.value)

    pre_checks = relationship("PreCheckItem", back_populates="release", cascade="all, delete-orphan")
    approvals = relationship("ApprovalRecord", back_populates="release", cascade="all, delete-orphan")
    gray_steps = relationship("GrayReleaseStep", back_populates="release", cascade="all, delete-orphan")
    monitor_records = relationship("MonitorRecord", back_populates="release", cascade="all, delete-orphan")
    rollback = relationship("RollbackRecord", back_populates="release", uselist=False, cascade="all, delete-orphan")

    actual_release_start_time = Column(DateTime)
    actual_release_end_time = Column(DateTime)
    current_running_version = Column(String(50))
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


def init_db():
    if not database_exists(engine.url):
        create_database(engine.url)
    Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_session():
    return SessionLocal()
