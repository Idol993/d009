import random
import threading
import time
from datetime import datetime
from typing import Dict, List, Callable, Optional
from dataclasses import dataclass

from sqlalchemy.orm import Session

from config import THRESHOLDS, MONITOR_INTERVAL_SECONDS
from models import (
    ReleaseRequest, MonitorRecord, GrayReleaseStep,
    ReleaseStatus, get_session
)
from audit_log import audit_logger


@dataclass
class MonitorAlert:
    metric: str
    value: float
    threshold: float
    severity: str
    message: str


@dataclass
class MonitorData:
    market_data_latency_ms: float
    order_failure_rate: float
    trade_abnormal_rate: float
    fund_freeze_error_rate: float
    alerts: List[MonitorAlert]
    is_normal: bool


class RealTimeMonitor:
    def __init__(self):
        self.monitoring_releases: Dict[int, threading.Thread] = {}
        self.stop_events: Dict[int, threading.Event] = {}
        self.alert_callbacks: List[Callable[[int, MonitorData], None]] = []

    def register_alert_callback(self, callback: Callable[[int, MonitorData], None]):
        self.alert_callbacks.append(callback)

    def _collect_monitor_data(self, release_id: int, gray_step_id: Optional[int]) -> MonitorData:
        time.sleep(random.uniform(0.1, 0.3))

        market_data_latency = round(random.uniform(50, 600), 2)
        order_failure_rate = round(random.uniform(0.01, 1.0), 4)
        trade_abnormal_rate = round(random.uniform(0.001, 0.2), 4)
        fund_freeze_error_rate = round(random.uniform(0.001, 0.1), 4)

        if random.random() < 0.2:
            market_data_latency = round(random.uniform(550, 800), 2)
        if random.random() < 0.15:
            order_failure_rate = round(random.uniform(0.6, 2.0), 4)

        alerts: List[MonitorAlert] = []

        if market_data_latency > THRESHOLDS['market_data_latency_ms']:
            alerts.append(MonitorAlert(
                metric='market_data_latency_ms',
                value=market_data_latency,
                threshold=THRESHOLDS['market_data_latency_ms'],
                severity='high',
                message=f'行情延迟 {market_data_latency}ms 超过阈值 {THRESHOLDS["market_data_latency_ms"]}ms'
            ))

        if order_failure_rate > THRESHOLDS['order_failure_rate']:
            alerts.append(MonitorAlert(
                metric='order_failure_rate',
                value=order_failure_rate,
                threshold=THRESHOLDS['order_failure_rate'],
                severity='high',
                message=f'委托失败率 {order_failure_rate * 100:.2f}% 超过阈值 {THRESHOLDS["order_failure_rate"]}%'
            ))

        if trade_abnormal_rate > THRESHOLDS['trade_abnormal_rate']:
            alerts.append(MonitorAlert(
                metric='trade_abnormal_rate',
                value=trade_abnormal_rate,
                threshold=THRESHOLDS['trade_abnormal_rate'],
                severity='medium',
                message=f'成交异常率 {trade_abnormal_rate * 100:.2f}% 超过阈值 {THRESHOLDS["trade_abnormal_rate"]}%'
            ))

        if fund_freeze_error_rate > THRESHOLDS['fund_freeze_error_rate']:
            alerts.append(MonitorAlert(
                metric='fund_freeze_error_rate',
                value=fund_freeze_error_rate,
                threshold=THRESHOLDS['fund_freeze_error_rate'],
                severity='critical',
                message=f'资金冻结错误率 {fund_freeze_error_rate * 100:.2f}% 超过阈值 {THRESHOLDS["fund_freeze_error_rate"]}%'
            ))

        is_normal = len([a for a in alerts if a.severity in ['high', 'critical']]) == 0

        return MonitorData(
            market_data_latency_ms=market_data_latency,
            order_failure_rate=order_failure_rate,
            trade_abnormal_rate=trade_abnormal_rate,
            fund_freeze_error_rate=fund_freeze_error_rate,
            alerts=alerts,
            is_normal=is_normal
        )

    def _save_monitor_record(self, release_id: int, gray_step_id: Optional[int],
                             data: MonitorData) -> MonitorRecord:
        db: Session = get_session()
        try:
            record = MonitorRecord(
                release_id=release_id,
                gray_step_id=gray_step_id,
                market_data_latency_ms=data.market_data_latency_ms,
                order_failure_rate=data.order_failure_rate,
                trade_abnormal_rate=data.trade_abnormal_rate,
                fund_freeze_error_rate=data.fund_freeze_error_rate,
                alerts=[
                    {
                        'metric': a.metric,
                        'value': a.value,
                        'threshold': a.threshold,
                        'severity': a.severity,
                        'message': a.message
                    }
                    for a in data.alerts
                ],
                is_normal=data.is_normal
            )
            db.add(record)
            db.commit()
            db.refresh(record)
            return record
        finally:
            db.close()

    def _monitor_loop(self, release_id: int, stop_event: threading.Event):
        db = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                return

            current_step = db.query(GrayReleaseStep).filter(
                GrayReleaseStep.release_id == release_id,
                GrayReleaseStep.status == '已完成'
            ).order_by(GrayReleaseStep.step_number.desc()).first()

            gray_step_id = current_step.id if current_step else None
        finally:
            db.close()

        while not stop_event.is_set():
            try:
                data = self._collect_monitor_data(release_id, gray_step_id)
                self._save_monitor_record(release_id, gray_step_id, data)

                if not data.is_normal:
                    audit_logger.log(
                        'monitor_alert',
                        'system',
                        {
                            'release_id': release_id,
                            'gray_step_id': gray_step_id,
                            'alerts': [a.message for a in data.alerts]
                        }
                    )

                    for callback in self.alert_callbacks:
                        try:
                            callback(release_id, data)
                        except Exception as e:
                            print(f"监控回调执行失败: {e}")

            except Exception as e:
                print(f"监控循环异常 (release_id={release_id}): {e}")

            stop_event.wait(MONITOR_INTERVAL_SECONDS)

        audit_logger.log(
            'monitor_stopped',
            'system',
            {'release_id': release_id}
        )

    def start_monitoring(self, release_id: int, operator: str) -> bool:
        if release_id in self.monitoring_releases:
            print(f"发布 {release_id} 已经在监控中")
            return False

        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            if release.status not in [ReleaseStatus.RELEASED.value,
                                       ReleaseStatus.GRAY_RELEASING.value,
                                       ReleaseStatus.MONITORING.value,
                                       ReleaseStatus.ROLLBACK_COMPLETED.value,
                                       ReleaseStatus.RELEASE_FAILED.value]:
                raise ValueError(f"发布申请状态不适合监控: {release.status}")

            release.status = ReleaseStatus.MONITORING.value
            db.commit()

            audit_logger.log(
                'monitor_start',
                operator,
                {
                    'release_id': release_id,
                    'version': release.version,
                    'interval_seconds': MONITOR_INTERVAL_SECONDS
                }
            )

            stop_event = threading.Event()
            self.stop_events[release_id] = stop_event

            thread = threading.Thread(
                target=self._monitor_loop,
                args=(release_id, stop_event),
                daemon=True
            )
            self.monitoring_releases[release_id] = thread
            thread.start()

            return True

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'monitor_start_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def stop_monitoring(self, release_id: int, operator: str) -> bool:
        if release_id not in self.monitoring_releases:
            print(f"发布 {release_id} 不在监控中")
            return False

        stop_event = self.stop_events.get(release_id)
        if stop_event:
            stop_event.set()

        thread = self.monitoring_releases.get(release_id)
        if thread and thread.is_alive():
            thread.join(timeout=5)

        del self.monitoring_releases[release_id]
        if release_id in self.stop_events:
            del self.stop_events[release_id]

        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if release:
                release.status = ReleaseStatus.COMPLETED.value
                db.commit()

            audit_logger.log(
                'monitor_stop',
                operator,
                {'release_id': release_id}
            )

            return True
        except Exception as e:
            db.rollback()
            raise
        finally:
            db.close()

    def get_monitor_history(self, release_id: int, limit: int = 100) -> List[Dict]:
        db: Session = get_session()
        try:
            records = db.query(MonitorRecord).filter(
                MonitorRecord.release_id == release_id
            ).order_by(MonitorRecord.monitor_time.desc()).limit(limit).all()

            return [
                {
                    'monitor_time': r.monitor_time.isoformat(),
                    'market_data_latency_ms': r.market_data_latency_ms,
                    'order_failure_rate': r.order_failure_rate,
                    'trade_abnormal_rate': r.trade_abnormal_rate,
                    'fund_freeze_error_rate': r.fund_freeze_error_rate,
                    'alerts': r.alerts,
                    'is_normal': r.is_normal
                }
                for r in records
            ]
        finally:
            db.close()

    def get_current_status(self, release_id: int) -> Optional[Dict]:
        db: Session = get_session()
        try:
            latest = db.query(MonitorRecord).filter(
                MonitorRecord.release_id == release_id
            ).order_by(MonitorRecord.monitor_time.desc()).first()

            if not latest:
                return None

            return {
                'monitoring': release_id in self.monitoring_releases,
                'latest_data': {
                    'monitor_time': latest.monitor_time.isoformat(),
                    'market_data_latency_ms': latest.market_data_latency_ms,
                    'order_failure_rate': latest.order_failure_rate,
                    'trade_abnormal_rate': latest.trade_abnormal_rate,
                    'fund_freeze_error_rate': latest.fund_freeze_error_rate,
                    'alerts': latest.alerts,
                    'is_normal': latest.is_normal
                }
            }
        finally:
            db.close()

    def stop_all_monitoring(self):
        for release_id in list(self.monitoring_releases.keys()):
            self.stop_monitoring(release_id, 'system')


monitor = RealTimeMonitor()
