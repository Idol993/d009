import random
import time
from datetime import datetime
from typing import Dict, List, Tuple
from dataclasses import dataclass

from sqlalchemy.orm import Session

from config import DEPARTMENTS, GRAY_STRATEGIES, RISK_LEVELS
from models import ReleaseRequest, GrayReleaseStep, ReleaseStatus, get_session
from audit_log import audit_logger


@dataclass
class ReleaseStep:
    step_number: int
    percentage: float
    departments: List[str]
    interval_minutes: int


class GrayReleaseManager:
    def __init__(self):
        self.departments = DEPARTMENTS
        self._force_step_results = {}
        self._force_all_success = None

    def set_force_all_success(self, success: bool = None):
        self._force_all_success = success

    def set_force_step_result(self, step_number: int, success: bool):
        self._force_step_results[step_number] = success

    def clear_mock_config(self):
        self._force_step_results.clear()
        self._force_all_success = None

    def _select_departments_for_step(self, all_departments: List[str],
                                     percentage: float,
                                     already_selected: List[str]) -> List[str]:
        remaining = [d for d in all_departments if d not in already_selected]
        total_count = len(all_departments)
        target_count = max(1, int(total_count * percentage) - len(already_selected))
        target_count = min(target_count, len(remaining))

        if percentage >= 1.0:
            return remaining

        random.shuffle(remaining)
        return remaining[:target_count]

    def create_gray_release_plan(self, release_id: int, operator: str) -> Tuple[str, List[ReleaseStep]]:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            if release.status != ReleaseStatus.APPROVED.value:
                raise ValueError(f"发布申请未通过审批，当前状态: {release.status}")

            risk_level = release.risk_level
            strategy_key = 'batch'

            name_to_key = {
                RISK_LEVELS['NON_TRADING_HOUR']['name']: 'NON_TRADING_HOUR',
                RISK_LEVELS['TRADING_HOUR_URGENT']['name']: 'TRADING_HOUR_URGENT',
                RISK_LEVELS['SETTLEMENT_FAILURE']['name']: 'SETTLEMENT_FAILURE',
            }
            risk_key = name_to_key.get(risk_level, risk_level)
            strategy_key = RISK_LEVELS.get(risk_key, RISK_LEVELS['NON_TRADING_HOUR']).get('gray_strategy', 'batch')

            strategy = GRAY_STRATEGIES[strategy_key]

            audit_logger.log(
                'gray_release_plan_create',
                operator,
                {
                    'release_id': release_id,
                    'strategy': strategy_key,
                    'description': strategy['description'],
                    'steps': strategy['steps'],
                    'interval_minutes': strategy['interval_minutes']
                }
            )

            target_departments = release.departments if release.departments else self.departments
            release_steps: List[ReleaseStep] = []
            already_selected: List[str] = []

            for idx, percentage in enumerate(strategy['steps']):
                depts = self._select_departments_for_step(
                    target_departments, percentage, already_selected
                )
                already_selected.extend(depts)

                step = ReleaseStep(
                    step_number=idx + 1,
                    percentage=percentage,
                    departments=depts,
                    interval_minutes=strategy['interval_minutes']
                )
                release_steps.append(step)

                gray_step = GrayReleaseStep(
                    release_id=release_id,
                    step_number=idx + 1,
                    percentage=percentage,
                    departments=depts,
                    status='待执行'
                )
                db.add(gray_step)

            release.status = ReleaseStatus.GRAY_RELEASING.value
            release.actual_release_start_time = datetime.now()
            db.commit()

            return strategy['description'], release_steps

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'gray_release_plan_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def execute_step(self, release_id: int, step_number: int, operator: str) -> Dict:
        db: Session = get_session()
        try:
            step = db.query(GrayReleaseStep).filter(
                GrayReleaseStep.release_id == release_id,
                GrayReleaseStep.step_number == step_number
            ).first()

            if not step:
                raise ValueError(f"发布步骤不存在: release_id={release_id}, step={step_number}")

            if step.status != '待执行':
                raise ValueError(f"步骤状态不正确: {step.status}")

            audit_logger.log(
                'gray_release_step_start',
                operator,
                {
                    'release_id': release_id,
                    'step_number': step_number,
                    'percentage': step.percentage,
                    'departments': step.departments
                }
            )

            step.status = '执行中'
            step.start_time = datetime.now()
            db.commit()

            push_result = self._push_release_to_departments(
                step.departments, step.percentage, step_number
            )

            step.end_time = datetime.now()
            step.monitor_result = push_result

            if push_result.get('success', False):
                step.status = '已完成'
            else:
                step.status = '失败'
                failed_depts = [
                    d['department'] for d in push_result.get('deployment_logs', [])
                    if d.get('status') != 'success'
                ]
                step.failed_departments = failed_depts if failed_depts else step.departments

            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            total_steps = db.query(GrayReleaseStep).filter(
                GrayReleaseStep.release_id == release_id
            ).count()

            if not push_result.get('success', False):
                release.status = ReleaseStatus.RELEASE_FAILED.value
                remaining_steps = db.query(GrayReleaseStep).filter(
                    GrayReleaseStep.release_id == release_id,
                    GrayReleaseStep.step_number > step_number,
                    GrayReleaseStep.status == '待执行'
                ).all()
                for rs in remaining_steps:
                    rs.status = '已取消'
                db.commit()

                audit_logger.log(
                    'gray_release_step_complete',
                    operator,
                    {
                        'release_id': release_id,
                        'step_number': step_number,
                        'success': False,
                        'release_status': ReleaseStatus.RELEASE_FAILED.value,
                        'remaining_steps_cancelled': len(remaining_steps)
                    }
                )

                return {
                    'step_number': step_number,
                    'percentage': step.percentage,
                    'departments': step.departments,
                    'success': False,
                    'release_failed': True,
                    'details': push_result
                }

            if step_number == total_steps:
                release.status = ReleaseStatus.RELEASED.value
                release.actual_release_end_time = datetime.now()

            db.commit()

            audit_logger.log(
                'gray_release_step_complete',
                operator,
                {
                    'release_id': release_id,
                    'step_number': step_number,
                    'success': push_result.get('success', False)
                }
            )

            return {
                'step_number': step_number,
                'percentage': step.percentage,
                'departments': step.departments,
                'success': push_result.get('success', False),
                'details': push_result
            }

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'gray_release_step_error',
                operator,
                {'release_id': release_id, 'step_number': step_number, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def _push_release_to_departments(self, departments: List[str], percentage: float,
                                     step_number: int = None) -> Dict:
        time.sleep(random.uniform(0.1, 0.5))

        forced = None
        if step_number is not None and step_number in self._force_step_results:
            forced = self._force_step_results[step_number]
        elif self._force_all_success is not None:
            forced = self._force_all_success

        success = forced if forced is not None else random.choice([True, True, True, True, False])
        return {
            'success': success,
            'push_time_seconds': round(random.uniform(10, 60), 2),
            'nodes_updated': len(departments),
            'nodes_total': len(self.departments),
            'percentage': percentage,
            'departments': departments,
            'deployment_logs': [
                {
                    'department': dept,
                    'status': 'success' if success else random.choice(['success', 'failed']),
                    'duration_ms': round(random.uniform(500, 2000), 2)
                }
                for dept in departments
            ]
        }

    def get_release_progress(self, release_id: int) -> Dict:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            steps = db.query(GrayReleaseStep).filter(
                GrayReleaseStep.release_id == release_id
            ).order_by(GrayReleaseStep.step_number).all()

            completed_steps = [s for s in steps if s.status == '已完成']
            failed_steps = [s for s in steps if s.status == '失败']
            current_percentage = max([s.percentage for s in completed_steps]) if completed_steps else 0

            return {
                'release_id': release_id,
                'title': release.title,
                'version': release.version,
                'status': release.status,
                'current_percentage': current_percentage * 100,
                'total_steps': len(steps),
                'completed_steps': len(completed_steps),
                'failed_steps': len(failed_steps),
                'steps': [
                    {
                        'step_number': s.step_number,
                        'percentage': s.percentage * 100,
                        'departments': s.departments,
                        'status': s.status,
                        'failed_departments': s.failed_departments if s.status == '失败' else None,
                        'start_time': s.start_time.isoformat() if s.start_time else None,
                        'end_time': s.end_time.isoformat() if s.end_time else None
                    }
                    for s in steps
                ]
            }
        finally:
            db.close()

    def get_current_step(self, release_id: int) -> GrayReleaseStep:
        db: Session = get_session()
        try:
            step = db.query(GrayReleaseStep).filter(
                GrayReleaseStep.release_id == release_id,
                GrayReleaseStep.status == '待执行'
            ).order_by(GrayReleaseStep.step_number).first()
            return step
        finally:
            db.close()


gray_release_manager = GrayReleaseManager()
