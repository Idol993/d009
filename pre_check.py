import random
from datetime import datetime
from typing import Dict, List, Tuple
from dataclasses import dataclass

from sqlalchemy.orm import Session

from config import THRESHOLDS
from models import ReleaseRequest, PreCheckItem, ReleaseStatus, get_session
from audit_log import audit_logger


@dataclass
class CheckResult:
    check_type: str
    check_name: str
    check_value: float
    threshold: float
    passed: bool
    details: Dict


class PreConditionChecker:
    def __init__(self):
        self.checks = [
            ('market_data', '行情实时率', self._check_market_data_real_time_rate, THRESHOLDS['market_data_real_time_rate']),
            ('order_success', '交易委托成功率', self._check_order_success_rate, THRESHOLDS['order_success_rate']),
            ('settlement', '清算交收一致性', self._check_settlement_consistency, THRESHOLDS['settlement_consistency']),
            ('dr_availability', '灾备系统可用性', self._check_dr_availability, THRESHOLDS['dr_availability']),
        ]
        self._force_values = None
        self._force_pass_all = False

    def _check_market_data_real_time_rate(self) -> Tuple[float, Dict]:
        value = round(random.uniform(99.5, 100.0), 3)
        details = {
            'total_updates': random.randint(10000, 50000),
            'delayed_updates': random.randint(0, 50),
            'avg_latency_ms': round(random.uniform(50, 200), 2),
            'stocks_covered': random.randint(4500, 5000),
            'check_points': [
                {'exchange': '上交所', 'rate': round(random.uniform(99.8, 100.0), 3)},
                {'exchange': '深交所', 'rate': round(random.uniform(99.8, 100.0), 3)},
                {'exchange': '北交所', 'rate': round(random.uniform(99.7, 100.0), 3)},
            ]
        }
        return value, details

    def _check_order_success_rate(self) -> Tuple[float, Dict]:
        value = round(random.uniform(99.6, 100.0), 3)
        details = {
            'total_orders': random.randint(50000, 200000),
            'failed_orders': random.randint(0, 800),
            'failure_reasons': {
                '网络超时': random.randint(0, 200),
                '系统繁忙': random.randint(0, 100),
                '参数错误': random.randint(0, 50),
                '其他': random.randint(0, 50)
            },
            'peak_orders_per_second': random.randint(500, 2000),
            'avg_response_time_ms': round(random.uniform(10, 50), 2)
        }
        return value, details

    def _check_settlement_consistency(self) -> Tuple[float, Dict]:
        value = round(random.uniform(99.9, 100.0), 3)
        details = {
            'total_trades': random.randint(100000, 500000),
            'inconsistent_trades': random.randint(0, 5),
            'check_dimensions': [
                {'dimension': '成交金额', 'consistent': random.choice([True, True, True, False])},
                {'dimension': '成交数量', 'consistent': random.choice([True, True, True, True])},
                {'dimension': '资金余额', 'consistent': random.choice([True, True, True, True])},
                {'dimension': '证券余额', 'consistent': random.choice([True, True, True, True])},
            ],
            'last_settlement_date': datetime.now().strftime('%Y-%m-%d'),
            'settlement_duration_sec': round(random.uniform(300, 600), 2)
        }
        return value, details

    def _check_dr_availability(self) -> Tuple[float, Dict]:
        value = round(random.uniform(99.0, 100.0), 3)
        details = {
            'primary_site_status': '正常',
            'dr_site_status': random.choice(['正常', '正常', '正常', '警告']),
            'rto_minutes': random.randint(5, 30),
            'rpo_seconds': random.randint(0, 300),
            'data_sync_delay_ms': round(random.uniform(0, 500), 2),
            'last_dr_test_date': '2024-06-01',
            'components': [
                {'name': '行情系统', 'status': '正常', 'availability': round(random.uniform(99.5, 100.0), 3)},
                {'name': '交易系统', 'status': '正常', 'availability': round(random.uniform(99.5, 100.0), 3)},
                {'name': '清算系统', 'status': '正常', 'availability': round(random.uniform(99.5, 100.0), 3)},
                {'name': '数据库', 'status': '正常', 'availability': round(random.uniform(99.5, 100.0), 3)},
            ]
        }
        return value, details

    def set_force_pass_all(self, enable: bool):
        self._force_pass_all = enable

    def set_force_values(self, values: Dict[str, float] = None):
        self._force_values = values

    def run_pre_checks(self, release_id: int, operator: str) -> Tuple[bool, List[CheckResult]]:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            audit_logger.log(
                'pre_check_start',
                operator,
                {'release_id': release_id, 'version': release.version, 'title': release.title}
            )

            results: List[CheckResult] = []
            all_passed = True

            for check_type, check_name, check_func, threshold in self.checks:
                check_value, details = check_func()
                if self._force_pass_all:
                    check_value = threshold + 0.05
                    details['mock_pass_mode'] = True
                if self._force_values and check_type in self._force_values:
                    check_value = self._force_values[check_type]
                    details['mock_custom_value'] = True
                passed = check_value >= threshold
                if not passed:
                    all_passed = False

                result = CheckResult(
                    check_type=check_type,
                    check_name=check_name,
                    check_value=check_value,
                    threshold=threshold,
                    passed=passed,
                    details=details
                )
                results.append(result)

                pre_check_item = PreCheckItem(
                    release_id=release_id,
                    check_type=check_type,
                    check_name=check_name,
                    check_value=check_value,
                    threshold=threshold,
                    passed=passed,
                    details=details
                )
                db.add(pre_check_item)

            if all_passed:
                release.status = ReleaseStatus.PRE_CHECK_PASS.value
            else:
                release.status = ReleaseStatus.PRE_CHECK_FAIL.value

            db.commit()

            audit_logger.log(
                'pre_check_complete',
                operator,
                {
                    'release_id': release_id,
                    'all_passed': all_passed,
                    'results': [
                        {'name': r.check_name, 'value': r.check_value, 'passed': r.passed}
                        for r in results
                    ]
                }
            )

            return all_passed, results

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'pre_check_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def get_check_history(self, release_id: int) -> List[Dict]:
        db: Session = get_session()
        try:
            checks = db.query(PreCheckItem).filter(
                PreCheckItem.release_id == release_id
            ).order_by(PreCheckItem.check_time.desc()).all()

            return [
                {
                    'check_type': c.check_type,
                    'check_name': c.check_name,
                    'check_value': c.check_value,
                    'threshold': c.threshold,
                    'passed': c.passed,
                    'check_time': c.check_time.isoformat(),
                    'details': c.details
                }
                for c in checks
            ]
        finally:
            db.close()


pre_checker = PreConditionChecker()
