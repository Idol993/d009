import uuid
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass

from sqlalchemy.orm import Session

from config import RISK_LEVELS, APPROVERS
from models import ReleaseRequest, ApprovalRecord, ReleaseStatus, get_session
from audit_log import audit_logger


@dataclass
class ApprovalStep:
    step_number: int
    role: str
    approver: str
    status: str
    required: bool


class ApprovalManager:
    def __init__(self):
        self.role_to_category = {
            '交易总监': 'trading',
            '交易副总监': 'trading',
            '清算总监': 'settlement',
            '清算经理': 'settlement',
            '运维总监': 'operation',
            '运维经理': 'operation',
            '合规总监': 'compliance',
            '合规专员': 'compliance',
            '总经理': 'compliance'
        }

    def determine_risk_level(self, release: ReleaseRequest) -> str:
        name_to_key = {
            RISK_LEVELS['NON_TRADING_HOUR']['name']: 'NON_TRADING_HOUR',
            RISK_LEVELS['TRADING_HOUR_URGENT']['name']: 'TRADING_HOUR_URGENT',
            RISK_LEVELS['SETTLEMENT_FAILURE']['name']: 'SETTLEMENT_FAILURE',
        }

        if release.risk_level in name_to_key:
            return name_to_key[release.risk_level]

        if release.risk_level in ['NON_TRADING_HOUR', 'TRADING_HOUR_URGENT', 'SETTLEMENT_FAILURE']:
            return release.risk_level

        from datetime import time
        submit_time = release.submit_time.time()
        is_trading_hours = (time(9, 30) <= submit_time <= time(11, 30)) or \
                           (time(13, 0) <= submit_time <= time(15, 0))

        if '清算' in release.title or '结算' in release.title:
            return 'SETTLEMENT_FAILURE'
        elif is_trading_hours:
            return 'TRADING_HOUR_URGENT'
        else:
            return 'NON_TRADING_HOUR'

    def _assign_approver(self, role: str) -> str:
        category = self.role_to_category.get(role, 'compliance')
        approvers = APPROVERS.get(category, [role])
        import random
        return random.choice(approvers)

    def create_approval_flow(self, release_id: int, operator: str) -> Tuple[str, List[ApprovalStep]]:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            if release.status not in [ReleaseStatus.PRE_CHECK_PASS.value, ReleaseStatus.PENDING.value]:
                raise ValueError(f"发布申请状态不允许创建审批流程: {release.status}")

            risk_level_key = self.determine_risk_level(release)
            risk_config = RISK_LEVELS.get(risk_level_key, RISK_LEVELS['NON_TRADING_HOUR'])

            audit_logger.log(
                'approval_flow_create',
                operator,
                {
                    'release_id': release_id,
                    'risk_level': risk_config['name'],
                    'required_approvals': risk_config['approval_required']
                }
            )

            release.risk_level = risk_config['name']
            release.status = ReleaseStatus.APPROVING.value

            approval_steps: List[ApprovalStep] = []
            for idx, role in enumerate(risk_config['approval_required']):
                approver_name = self._assign_approver(role)
                step = ApprovalStep(
                    step_number=idx + 1,
                    role=role,
                    approver=approver_name,
                    status='待审批',
                    required=True
                )
                approval_steps.append(step)

                approval_record = ApprovalRecord(
                    release_id=release_id,
                    approver_role=role,
                    approver_name=approver_name,
                    approval_step=idx + 1,
                    status='待审批'
                )
                db.add(approval_record)

            db.commit()

            return risk_config['name'], approval_steps

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'approval_flow_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def approve(self, release_id: int, approver_name: str, approved: bool,
                comment: str, operator: str) -> Tuple[bool, Optional[str]]:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            if release.status != ReleaseStatus.APPROVING.value:
                raise ValueError(f"发布申请当前不处于审批状态: {release.status}")

            approvals = db.query(ApprovalRecord).filter(
                ApprovalRecord.release_id == release_id
            ).order_by(ApprovalRecord.approval_step).all()

            pending_approval = None
            for approval in approvals:
                if approval.status == '待审批':
                    pending_approval = approval
                    break

            if not pending_approval:
                release.status = ReleaseStatus.APPROVED.value
                db.commit()
                return True, None

            if pending_approval.approver_name != approver_name:
                raise ValueError(f"当前审批人应为 {pending_approval.approver_name}，不是 {approver_name}")

            pending_approval.status = '已通过' if approved else '已拒绝'
            pending_approval.comment = comment
            pending_approval.approval_time = datetime.now()

            audit_logger.log(
                'approval_step',
                operator,
                {
                    'release_id': release_id,
                    'approver': approver_name,
                    'approved': approved,
                    'comment': comment,
                    'step': pending_approval.approval_step
                }
            )

            if not approved:
                release.status = ReleaseStatus.APPROVED_REJECTED.value
                db.commit()
                return False, '审批已拒绝'

            all_approved = all(a.status == '已通过' for a in approvals)
            if all_approved:
                release.status = ReleaseStatus.APPROVED.value
                db.commit()
                return True, '所有审批已通过'

            db.commit()
            return True, None

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'approval_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def get_approval_status(self, release_id: int) -> Dict:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            approvals = db.query(ApprovalRecord).filter(
                ApprovalRecord.release_id == release_id
            ).order_by(ApprovalRecord.approval_step).all()

            return {
                'release_id': release_id,
                'title': release.title,
                'version': release.version,
                'risk_level': release.risk_level,
                'status': release.status,
                'approvals': [
                    {
                        'step': a.approval_step,
                        'role': a.approver_role,
                        'approver': a.approver_name,
                        'status': a.status,
                        'comment': a.comment,
                        'approval_time': a.approval_time.isoformat() if a.approval_time else None
                    }
                    for a in approvals
                ]
            }
        finally:
            db.close()

    def auto_complete_all_approvals(self, release_id: int, operator: str) -> bool:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            approvals = db.query(ApprovalRecord).filter(
                ApprovalRecord.release_id == release_id
            ).order_by(ApprovalRecord.approval_step).all()

            for approval in approvals:
                if approval.status == '待审批':
                    approval.status = '已通过'
                    approval.comment = '系统自动审批通过'
                    approval.approval_time = datetime.now()

            release.status = ReleaseStatus.APPROVED.value

            audit_logger.log(
                'approval_auto_complete',
                operator,
                {'release_id': release_id, 'auto_approved_count': len(approvals)}
            )

            db.commit()
            return True
        except Exception as e:
            db.rollback()
            audit_logger.log(
                'approval_auto_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()


approval_manager = ApprovalManager()
