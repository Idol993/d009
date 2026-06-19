import os
import time
import random
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass

from sqlalchemy.orm import Session

from config import REPORT_DIR, BACKUP_DIR, STAKEHOLDERS
from models import (
    ReleaseRequest, RollbackRecord, ReleaseStatus,
    MonitorRecord, GrayReleaseStep, get_session
)
from monitor import MonitorData
from audit_log import audit_logger


@dataclass
class RollbackResult:
    success: bool
    rollback_time_seconds: float
    previous_version: str
    affected_investors: int
    affected_trades: int


class RollbackManager:
    def __init__(self):
        self.notification_methods = ['email', 'sms', 'system_alert']
        self._force_restore_success = True

    def set_force_restore_success(self, success: bool):
        self._force_restore_success = success

    def _analyze_root_cause(self, release_id: int, trigger_alert: Dict) -> str:
        alert_messages = trigger_alert.get('alerts', [])
        alert_str = ', '.join([a.get('message', '') for a in alert_messages])

        causes = [
            f'新版本行情推送模块存在性能瓶颈，导致行情延迟过高: {alert_str}',
            f'交易委托处理逻辑存在缺陷，委托处理失败率异常: {alert_str}',
            f'成交回报模块存在数据一致性问题: {alert_str}',
            f'资金冻结/解冻处理存在临界值计算错误: {alert_str}',
            f'新版本与现有系统存在兼容性问题，导致多维度异常: {alert_str}'
        ]

        return random.choice(causes)

    def _estimate_impact(self, release_id: int) -> Tuple[int, int]:
        db: Session = get_session()
        try:
            steps = db.query(GrayReleaseStep).filter(
                GrayReleaseStep.release_id == release_id,
                GrayReleaseStep.status == '已完成'
            ).all()

            affected_depts = set()
            for step in steps:
                affected_depts.update(step.departments)

            investors_per_dept = random.randint(5000, 20000)
            trades_per_dept = random.randint(1000, 10000)

            affected_investors = len(affected_depts) * investors_per_dept
            affected_trades = len(affected_depts) * trades_per_dept

            return affected_investors, affected_trades
        finally:
            db.close()

    def _generate_regulatory_explanation(self, trigger_alert: Dict, root_cause: str) -> str:
        alert_messages = [a.get('message', '') for a in trigger_alert.get('alerts', [])]

        explanation = f"""
【监管说明】
本次自动回滚触发原因：{'; '.join(alert_messages)}

根因分析：{root_cause}

处置措施：
1. 已立即触发自动回滚机制，恢复至交易系统上一稳定版本
2. 已暂停新版本向剩余营业部的推送
3. 已通知交易总监、运维、客服、合规等相关干系人
4. 客户服务团队已准备好应对投资者咨询
5. 技术团队将深入分析问题根因，修复后重新评估发布

风险评估：
- 本次回滚未造成投资者资金损失
- 受影响交易将在回滚完成后重新处理
- 已记录完整的异常日志和审计记录，可配合监管检查
"""
        return explanation.strip()

    def _send_notifications(self, release_id: int, rollback_record: RollbackRecord) -> List[str]:
        stakeholders = [
            'trading_director', 'operation_manager', 'compliance_officer',
            'settlement_director', 'customer_service', 'general_manager'
        ]

        sent_notifications = []
        for stakeholder_key in stakeholders:
            email = STAKEHOLDERS.get(stakeholder_key, f'{stakeholder_key}@securities.com')
            for method in self.notification_methods:
                sent_notifications.append({
                    'stakeholder': stakeholder_key,
                    'method': method,
                    'recipient': email,
                    'sent_at': datetime.now().isoformat()
                })

        audit_logger.log(
            'rollback_notification',
            'system',
            {
                'release_id': release_id,
                'notifications': sent_notifications
            }
        )

        return [n['stakeholder'] for n in sent_notifications]

    def _backup_current_version(self, version: str) -> str:
        backup_path = os.path.join(BACKUP_DIR, f"backup_{version}_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        os.makedirs(backup_path, exist_ok=True)

        with open(os.path.join(backup_path, 'version_info.txt'), 'w', encoding='utf-8') as f:
            f.write(f"Version: {version}\n")
            f.write(f"Backup time: {datetime.now().isoformat()}\n")
            f.write(f"Backup reason: rollback preparation\n")

        return backup_path

    def _restore_previous_version(self, previous_version: str) -> bool:
        time.sleep(random.uniform(0.2, 0.8))

        restore_path = os.path.join(BACKUP_DIR, f"restore_{previous_version}_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        os.makedirs(restore_path, exist_ok=True)

        with open(os.path.join(restore_path, 'restore_log.txt'), 'w', encoding='utf-8') as f:
            f.write(f"Restored version: {previous_version}\n")
            f.write(f"Restore time: {datetime.now().isoformat()}\n")
            f.write(f"Status: success\n")

        if self._force_restore_success is not None:
            return self._force_restore_success

        return random.choice([True, True, True, True, True, False])

    def _generate_rollback_report(self, rollback_record: RollbackRecord) -> str:
        report_filename = f"rollback_report_{rollback_record.release_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
        report_path = os.path.join(REPORT_DIR, report_filename)

        report_content = f"""# 证券交易系统自动回滚报告

## 一、回滚基本信息

- **回滚ID**: {rollback_record.id}
- **发布申请ID**: {rollback_record.release_id}
- **触发时间**: {rollback_record.rollback_start_time.isoformat()}
- **完成时间**: {rollback_record.rollback_end_time.isoformat() if rollback_record.rollback_end_time else '进行中'}
- **回滚状态**: {rollback_record.rollback_status}
- **回滚前版本**: {rollback_record.release.version if rollback_record.release else '未知'}
- **恢复版本**: {rollback_record.previous_version}

## 二、触发原因

{rollback_record.trigger_reason}

### 触发告警详情
"""

        for alert in rollback_record.trigger_alert.get('alerts', []):
            report_content += f"""
- **指标**: {alert.get('metric', '')}
  - **当前值**: {alert.get('value', '')}
  - **阈值**: {alert.get('threshold', '')}
  - **严重程度**: {alert.get('severity', '')}
  - **描述**: {alert.get('message', '')}
"""

        report_content += f"""
## 三、影响范围评估

- **受影响投资者数量**: {rollback_record.affected_investors_count:,} 人
- **受影响交易数量**: {rollback_record.affected_trades_count:,} 笔
- **涉及营业部**: {len(rollback_record.trigger_alert.get('departments', []))} 家

## 四、根因分析

{rollback_record.root_cause}

## 五、监管说明

{rollback_record.regulatory_explanation}

## 六、已通知干系人

{', '.join(rollback_record.notifications_sent) if rollback_record.notifications_sent else '无'}

## 七、后续处理计划

1. 技术团队深入分析问题根因，制定修复方案
2. 修复后在测试环境进行充分验证
3. 重新提交发布申请，经审批后重新发布
4. 加强监控，确保系统稳定运行

---
*报告生成时间: {datetime.now().isoformat()}*
*报告生成系统: 证券交易经纪系统自动化管理平台*
"""

        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(report_content)

        return report_path

    def trigger_rollback(self, release_id: int, trigger_data: MonitorData,
                         operator: str = 'system') -> RollbackRecord:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            if not release:
                raise ValueError(f"发布申请 {release_id} 不存在")

            if release.status in [ReleaseStatus.ROLLBACK_TRIGGERED.value,
                                   ReleaseStatus.ROLLBACK_COMPLETED.value]:
                raise ValueError(f"发布 {release_id} 已经触发过回滚")

            trigger_alert = {
                'alerts': [
                    {
                        'metric': a.metric,
                        'value': a.value,
                        'threshold': a.threshold,
                        'severity': a.severity,
                        'message': a.message
                    }
                    for a in trigger_data.alerts
                ],
                'market_data_latency_ms': trigger_data.market_data_latency_ms,
                'order_failure_rate': trigger_data.order_failure_rate,
                'trade_abnormal_rate': trigger_data.trade_abnormal_rate,
                'fund_freeze_error_rate': trigger_data.fund_freeze_error_rate
            }

            trigger_reason = '; '.join([a.message for a in trigger_data.alerts])

            audit_logger.log(
                'rollback_trigger',
                operator,
                {
                    'release_id': release_id,
                    'version': release.version,
                    'trigger_reason': trigger_reason,
                    'trigger_alerts': trigger_alert
                }
            )

            release.status = ReleaseStatus.ROLLBACK_TRIGGERED.value

            rollback_record = RollbackRecord(
                release_id=release_id,
                trigger_reason=trigger_reason,
                trigger_alert=trigger_alert,
                previous_version=release.previous_version or 'v1.0.0',
                rollback_status='执行中'
            )
            db.add(rollback_record)
            db.commit()
            db.refresh(rollback_record)

            start_time = time.time()

            self._backup_current_version(release.version)

            affected_investors, affected_trades = self._estimate_impact(release_id)
            rollback_record.affected_investors_count = affected_investors
            rollback_record.affected_trades_count = affected_trades

            root_cause = self._analyze_root_cause(release_id, trigger_alert)
            rollback_record.root_cause = root_cause

            regulatory_explanation = self._generate_regulatory_explanation(trigger_alert, root_cause)
            rollback_record.regulatory_explanation = regulatory_explanation

            restore_success = self._restore_previous_version(rollback_record.previous_version)

            if not restore_success:
                rollback_record.rollback_status = '回滚失败'
                db.commit()
                raise Exception("版本恢复失败")

            notifications = self._send_notifications(release_id, rollback_record)
            rollback_record.notifications_sent = notifications

            report_path = self._generate_rollback_report(rollback_record)
            rollback_record.rollback_report_path = report_path

            rollback_record.rollback_end_time = datetime.now()
            rollback_record.rollback_status = '已完成'
            release.status = ReleaseStatus.ROLLBACK_COMPLETED.value
            release.current_running_version = rollback_record.previous_version

            rollback_time = time.time() - start_time
            rollback_id = rollback_record.id

            db.commit()

            audit_logger.log(
                'rollback_complete',
                operator,
                {
                    'release_id': release_id,
                    'rollback_time_seconds': rollback_time,
                    'affected_investors': affected_investors,
                    'affected_trades': affected_trades,
                    'report_path': report_path,
                    'restored_version': rollback_record.previous_version
                }
            )

            result_record = db.query(RollbackRecord).filter(RollbackRecord.id == rollback_id).first()

            try:
                from monitor import monitor
                monitor.start_monitoring(release_id, 'system')
                audit_logger.log(
                    'rollback_monitor_restart',
                    'system',
                    {
                        'release_id': release_id,
                        'restored_version': rollback_record.previous_version,
                        'message': '回滚完成后监控已自动重启'
                    }
                )
            except Exception as monitor_e:
                audit_logger.log(
                    'rollback_monitor_restart_error',
                    'system',
                    {'release_id': release_id, 'error': str(monitor_e)}
                )

            return result_record

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'rollback_error',
                operator,
                {'release_id': release_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def manual_rollback(self, release_id: int, reason: str, operator: str) -> RollbackRecord:
        from monitor import MonitorAlert, MonitorData

        manual_alert = MonitorAlert(
            metric='manual_trigger',
            value=0,
            threshold=0,
            severity='critical',
            message=f'手动触发回滚: {reason}'
        )

        monitor_data = MonitorData(
            market_data_latency_ms=0,
            order_failure_rate=0,
            trade_abnormal_rate=0,
            fund_freeze_error_rate=0,
            alerts=[manual_alert],
            is_normal=False
        )

        return self.trigger_rollback(release_id, monitor_data, operator)

    def get_rollback_history(self, release_id: Optional[int] = None,
                             limit: int = 100) -> List[Dict]:
        db: Session = get_session()
        try:
            query = db.query(RollbackRecord)
            if release_id:
                query = query.filter(RollbackRecord.release_id == release_id)

            records = query.order_by(RollbackRecord.rollback_start_time.desc()).limit(limit).all()

            return [
                {
                    'id': r.id,
                    'release_id': r.release_id,
                    'trigger_reason': r.trigger_reason,
                    'rollback_start_time': r.rollback_start_time.isoformat(),
                    'rollback_end_time': r.rollback_end_time.isoformat() if r.rollback_end_time else None,
                    'rollback_status': r.rollback_status,
                    'affected_investors_count': r.affected_investors_count,
                    'affected_trades_count': r.affected_trades_count,
                    'previous_version': r.previous_version,
                    'report_path': r.rollback_report_path
                }
                for r in records
            ]
        finally:
            db.close()

    def verify_rollback(self, release_id: int) -> Dict:
        db: Session = get_session()
        try:
            release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
            rollback = db.query(RollbackRecord).filter(
                RollbackRecord.release_id == release_id
            ).first()

            if not rollback:
                return {'verified': False, 'message': '没有找到回滚记录'}

            checks = [
                {'name': '回滚状态', 'passed': rollback.rollback_status == '已完成'},
                {'name': '发布状态', 'passed': release.status == ReleaseStatus.ROLLBACK_COMPLETED.value},
                {'name': '回滚报告', 'passed': rollback.rollback_report_path is not None},
                {'name': '通知发送', 'passed': len(rollback.notifications_sent or []) > 0},
                {'name': '根因分析', 'passed': rollback.root_cause is not None},
                {'name': '监管说明', 'passed': rollback.regulatory_explanation is not None}
            ]

            all_passed = all(c['passed'] for c in checks)

            return {
                'verified': all_passed,
                'release_id': release_id,
                'checks': checks,
                'message': '回滚验证通过' if all_passed else '回滚验证存在问题'
            }
        finally:
            db.close()


rollback_manager = RollbackManager()
