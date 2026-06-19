import os
import sys
import uuid
import json
import time
import signal
import threading
from datetime import datetime
from typing import Optional, List, Dict

import click
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from models import init_db, get_session, ReleaseRequest, ReleaseStatus, AuditLog
from config import (
    DEPARTMENTS, TRADE_TYPES, WEEKLY_REPORT_SCHEDULE_DAY,
    WEEKLY_REPORT_SCHEDULE_HOUR, WEEKLY_REPORT_SCHEDULE_MINUTE
)
from audit_log import audit_logger
from pre_check import pre_checker
from approval import approval_manager
from gray_release import gray_release_manager
from monitor import monitor, MonitorData
from rollback import rollback_manager
from drill import drill_manager
from reports import report_generator


class TradingSystemOrchestrator:
    def __init__(self):
        self.scheduler: Optional[BackgroundScheduler] = None
        self._init_scheduler()
        self._register_monitor_callback()

    def _init_scheduler(self):
        self.scheduler = BackgroundScheduler()

        self.scheduler.add_job(
            self._weekly_report_job,
            CronTrigger(
                day_of_week=WEEKLY_REPORT_SCHEDULE_DAY,
                hour=WEEKLY_REPORT_SCHEDULE_HOUR,
                minute=WEEKLY_REPORT_SCHEDULE_MINUTE
            ),
            id='weekly_report_job',
            replace_existing=True
        )

    def _register_monitor_callback(self):
        def on_monitor_alert(release_id: int, data: MonitorData):
            if not data.is_normal:
                high_alerts = [a for a in data.alerts if a.severity in ['high', 'critical']]
                if high_alerts:
                    click.echo(f"\n⚠️  检测到严重异常，自动触发回滚: release_id={release_id}")
                    try:
                        monitor.stop_monitoring(release_id, 'system')
                        rollback_manager.trigger_rollback(release_id, data, 'system')
                        click.echo(f"✅ 回滚完成: release_id={release_id}")
                    except Exception as e:
                        click.echo(f"❌ 回滚失败: {e}")

        monitor.register_alert_callback(on_monitor_alert)

    def _weekly_report_job(self):
        click.echo(f"\n📊 开始生成周度报表: {datetime.now().isoformat()}")
        try:
            report = report_generator.generate_weekly_statistics('scheduler')
            click.echo(f"✅ 周度报表生成完成:")
            click.echo(f"   - PDF: {report.pdf_report_path}")
            click.echo(f"   - Excel: {report.excel_report_path}")
        except Exception as e:
            click.echo(f"❌ 周度报表生成失败: {e}")

    def start(self):
        if self.scheduler and not self.scheduler.running:
            self.scheduler.start()
            click.echo("🚀 证券交易自动化管理系统已启动")
            click.echo(f"   - 周度报表任务: 每周一 {WEEKLY_REPORT_SCHEDULE_HOUR:02d}:{WEEKLY_REPORT_SCHEDULE_MINUTE:02d} 执行")

    def shutdown(self):
        monitor.stop_all_monitoring()
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown()
        click.echo("\n👋 系统已安全关闭")


orchestrator = TradingSystemOrchestrator()


def signal_handler(signum, frame):
    click.echo(f"\n收到信号 {signum}，正在关闭系统...")
    orchestrator.shutdown()
    sys.exit(0)


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


@click.group()
@click.version_option(version='1.0.0', prog_name='证券交易自动化管理系统')
def cli():
    """证券交易经纪系统 - 行情发布与故障回滚自动化管理平台"""
    init_db()


@cli.command()
@click.option('--daemon', '-d', is_flag=True, help='以守护进程模式运行')
def start(daemon: bool):
    """启动系统调度器"""
    if daemon:
        click.echo("启动守护进程模式...")
        pid = os.fork()
        if pid > 0:
            click.echo(f"守护进程已启动，PID: {pid}")
            sys.exit(0)

    orchestrator.start()
    click.echo("系统运行中，按 Ctrl+C 停止...")
    while True:
        time.sleep(1)


@cli.group()
def release():
    """发布申请管理"""
    pass


@release.command('create')
@click.option('--title', required=True, help='发布标题')
@click.option('--version', required=True, help='版本号')
@click.option('--prev-version', default=None, help='上一版本号')
@click.option('--description', default='', help='发布描述')
@click.option('--risk-level', type=click.Choice(['NON_TRADING_HOUR', 'TRADING_HOUR_URGENT', 'SETTLEMENT_FAILURE']),
              default='NON_TRADING_HOUR', help='风险级别')
@click.option('--departments', '-d', multiple=True, default=None, help='涉及营业部')
@click.option('--trade-types', '-t', multiple=True, default=None, help='涉及交易品种')
@click.option('--submitter', default='admin', help='提交人')
def create_release(title: str, version: str, prev_version: Optional[str], description: str,
                   risk_level: str, departments: List[str], trade_types: List[str],
                   submitter: str):
    """创建发布申请"""
    db = get_session()
    try:
        depts = list(departments) if departments else DEPARTMENTS[:6]
        types = list(trade_types) if trade_types else TRADE_TYPES[:3]

        from config import RISK_LEVELS
        risk_level_name = RISK_LEVELS.get(risk_level, {})['name']

        release = ReleaseRequest(
            request_id=str(uuid.uuid4()).replace('-', '')[:32],
            version=version,
            previous_version=prev_version,
            title=title,
            description=description,
            risk_level=risk_level_name,
            submitter=submitter,
            departments=depts,
            trade_types=types
        )
        db.add(release)
        db.commit()
        db.refresh(release)

        audit_logger.log(
            'release_create',
            submitter,
            {
                'release_id': release.id,
                'request_id': release.request_id,
                'version': version,
                'title': title,
                'risk_level': risk_level_name
            }
        )

        click.echo(f"✅ 发布申请创建成功")
        click.echo(f"   ID: {release.id}")
        click.echo(f"   申请编号: {release.request_id}")
        click.echo(f"   版本: {version}")
        click.echo(f"   标题: {title}")
        click.echo(f"   风险级别: {risk_level_name}")
        click.echo(f"   涉及营业部: {', '.join(depts)}")
        click.echo(f"   涉及交易品种: {', '.join(types)}")

    finally:
        db.close()


@release.command('list')
@click.option('--status', default=None, help='按状态筛选')
@click.option('--limit', default=20, help='显示数量')
def list_releases(status: Optional[str], limit: int):
    """查看发布申请列表"""
    db = get_session()
    try:
        query = db.query(ReleaseRequest)
        if status:
            query = query.filter(ReleaseRequest.status == status)

        releases = query.order_by(ReleaseRequest.created_at.desc()).limit(limit).all()

        click.echo(f"{'ID':<5} {'版本':<12} {'状态':<14} {'风险级别':<14} {'提交人':<10} {'提交时间'}")
        click.echo("-" * 80)
        for r in releases:
            click.echo(f"{r.id:<5} {r.version:<12} {r.status:<14} {r.risk_level:<14} {r.submitter:<10} {r.submit_time.strftime('%Y-%m-%d %H:%M')}")

    finally:
        db.close()


@release.command('precheck')
@click.argument('release_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def run_precheck(release_id: int, operator: str):
    """执行前置条件检查"""
    click.echo(f"🔍 开始执行前置检查: release_id={release_id}")

    all_passed, results = pre_checker.run_pre_checks(release_id, operator)

    click.echo(f"\n📋 检查结果:")
    click.echo("-" * 60)
    for result in results:
        status = "✅ 通过" if result.passed else "❌ 失败"
        click.echo(f"{status} {result.check_name}: {result.check_value} (阈值: {result.threshold})")

    click.echo("-" * 60)
    if all_passed:
        click.echo("✅ 所有前置检查通过，可以进入审批流程")
    else:
        click.echo("❌ 存在未通过的检查项，请修复后重试")


@release.command('approve-flow')
@click.argument('release_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def create_approval_flow(release_id: int, operator: str):
    """创建审批流程"""
    click.echo(f"📝 创建审批流程: release_id={release_id}")

    risk_level, steps = approval_manager.create_approval_flow(release_id, operator)

    click.echo(f"\n✅ 审批流程已创建")
    click.echo(f"   风险级别: {risk_level}")
    click.echo(f"\n📋 审批步骤:")
    for step in steps:
        click.echo(f"   {step.step_number}. [{step.status}] {step.role} - {step.approver}")


@release.command('approve')
@click.argument('release_id', type=int)
@click.option('--approver', required=True, help='审批人')
@click.option('--approved/--rejected', default=True, help='通过/拒绝')
@click.option('--comment', default='', help='审批意见')
@click.option('--operator', default='admin', help='操作人')
def approve(release_id: int, approver: str, approved: bool, comment: str, operator: str):
    """执行审批"""
    action = "通过" if approved else "拒绝"
    click.echo(f"✅ 执行审批: release_id={release_id}, 审批人={approver}, 动作={action}")

    success, message = approval_manager.approve(release_id, approver, approved, comment, operator)

    if success:
        click.echo(f"✅ 审批成功")
        if message:
            click.echo(f"   {message}")
    else:
        click.echo(f"❌ 审批失败: {message}")


@release.command('auto-approve')
@click.argument('release_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def auto_approve(release_id: int, operator: str):
    """自动完成所有审批（演示用）"""
    click.echo(f"⚡ 自动完成所有审批: release_id={release_id}")

    approval_manager.auto_complete_all_approvals(release_id, operator)
    click.echo("✅ 所有审批已自动通过")


@release.command('gray-plan')
@click.argument('release_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def create_gray_plan(release_id: int, operator: str):
    """创建灰度发布计划"""
    click.echo(f"🎯 创建灰度发布计划: release_id={release_id}")

    strategy_desc, steps = gray_release_manager.create_gray_release_plan(release_id, operator)

    click.echo(f"\n✅ 灰度发布计划已创建")
    click.echo(f"   策略: {strategy_desc}")
    click.echo(f"\n📋 发布步骤:")
    for step in steps:
        click.echo(f"   第{step.step_number}批: {step.percentage * 100:.0f}% - {', '.join(step.departments)}")
        if step.interval_minutes > 0:
            click.echo(f"      间隔: {step.interval_minutes} 分钟")


@release.command('push-step')
@click.argument('release_id', type=int)
@click.argument('step_number', type=int)
@click.option('--operator', default='admin', help='操作人')
def push_step(release_id: int, step_number: int, operator: str):
    """执行某一步发布"""
    click.echo(f"🚀 执行第{step_number}步发布: release_id={release_id}")

    result = gray_release_manager.execute_step(release_id, step_number, operator)

    if result['success']:
        click.echo(f"✅ 第{step_number}步发布成功")
        click.echo(f"   涉及营业部: {', '.join(result['departments'])}")
    else:
        click.echo(f"❌ 第{step_number}步发布失败")


@release.command('start-monitor')
@click.argument('release_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def start_monitor(release_id: int, operator: str):
    """启动实时监控"""
    click.echo(f"👁️  启动实时监控: release_id={release_id}")

    if monitor.start_monitoring(release_id, operator):
        click.echo("✅ 监控已启动，每30秒采集一次指标")
        click.echo("   超过阈值将自动触发回滚")
    else:
        click.echo("ℹ️  监控已经在运行中")


@release.command('stop-monitor')
@click.argument('release_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def stop_monitor(release_id: int, operator: str):
    """停止实时监控"""
    click.echo(f"⏹️  停止监控: release_id={release_id}")

    if monitor.stop_monitoring(release_id, operator):
        click.echo("✅ 监控已停止")
    else:
        click.echo("ℹ️  监控未在运行")


def _build_release_timeline(release_id: int) -> List[Dict]:
    """构建发布完整时间线（从审计日志和结构化数据整合）"""
    db = get_session()
    timeline = []
    try:
        release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
        if not release:
            return []

        type_icons = {
            'release_create': '📝',
            'pre_check_start': '🔍',
            'pre_check_complete': '✅',
            'approval_flow_created': '📋',
            'approval_complete': '✅',
            'approval_rejected': '❌',
            'gray_release_plan_created': '🎯',
            'gray_release_step_start': '🚀',
            'gray_release_step_complete': '✅',
            'monitor_start': '👁️',
            'monitor_stop': '⏹️',
            'monitor_alert': '⚠️',
            'rollback_trigger': '🔄',
            'rollback_complete': '✅',
            'rollback_monitor_restart': '👁️',
            'gray_release_retry': '🔁',
            'gray_release_skip': '⏭️',
        }

        type_labels = {
            'release_create': '创建申请',
            'pre_check_start': '前置检查开始',
            'pre_check_complete': '前置检查完成',
            'approval_flow_created': '审批流程创建',
            'approval_complete': '审批通过',
            'approval_rejected': '审批拒绝',
            'gray_release_plan_created': '灰度计划创建',
            'gray_release_step_start': '灰度批次开始',
            'gray_release_step_complete': '灰度批次完成',
            'monitor_start': '监控启动',
            'monitor_stop': '监控停止',
            'monitor_alert': '监控告警',
            'rollback_trigger': '触发回滚',
            'rollback_complete': '回滚完成',
            'rollback_monitor_restart': '监控重启（回滚后）',
            'gray_release_retry': '重试失败批次',
            'gray_release_skip': '人工跳过批次',
        }

        all_logs = db.query(AuditLog).order_by(AuditLog.operation_time.asc()).all()
        for log in all_logs:
            details = log.details or {}
            is_related = False
            if isinstance(details, dict) and details.get('release_id') == release_id:
                is_related = True
            elif log.operation_type == 'release_create' and isinstance(details, dict) and details.get('id') == release_id:
                is_related = True

            if not is_related:
                continue

            icon = type_icons.get(log.operation_type, '📌')
            label = type_labels.get(log.operation_type, log.operation_type)
            desc_parts = []

            if log.operation_type == 'release_create':
                desc_parts.append(f"版本 {details.get('version', '')}")
                desc_parts.append(f"提交人 {details.get('submitter', '')}")
            elif log.operation_type == 'pre_check_complete':
                passed = details.get('all_passed', None)
                if passed is True:
                    desc_parts.append('全部通过')
                elif passed is False:
                    desc_parts.append('存在未通过项')
                else:
                    desc_parts.append('已完成')
            elif log.operation_type == 'approval_complete':
                desc_parts.append(f"第{details.get('step_number', '?')}步")
                desc_parts.append(f"{details.get('role', '')} - {details.get('approver', '')}")
                if details.get('comment'):
                    desc_parts.append(f"意见: {details['comment']}")
            elif log.operation_type == 'approval_flow_created':
                desc_parts.append(f"风险级别: {details.get('risk_level', '')}")
                desc_parts.append(f"共 {details.get('total_steps', '')} 步")
            elif log.operation_type == 'gray_release_step_complete':
                step = details.get('step_number', '?')
                success = details.get('success', None)
                release_failed = details.get('release_failed', False)
                desc_parts.append(f"第{step}批")
                if success is True:
                    desc_parts.append('成功')
                elif success is False:
                    desc_parts.append('失败')
                if release_failed:
                    desc_parts.append('发布整体失败')
                if details.get('remaining_steps_cancelled'):
                    desc_parts.append(f"剩余{details['remaining_steps_cancelled']}批取消")
            elif log.operation_type == 'rollback_trigger':
                desc_parts.append(f"原因: {details.get('trigger_reason', '')}")
            elif log.operation_type == 'rollback_complete':
                desc_parts.append(f"恢复版本: {details.get('restored_version', '')}")
                desc_parts.append(f"影响 {details.get('affected_investors', 0)} 名投资者")
            elif log.operation_type == 'monitor_start':
                desc_parts.append(f"由 {details.get('operator', 'system')} 启动")
            elif log.operation_type == 'monitor_stop':
                desc_parts.append(f"由 {details.get('operator', 'system')} 停止")
            elif log.operation_type == 'rollback_monitor_restart':
                desc_parts.append(details.get('message', ''))
            elif log.operation_type == 'gray_release_retry':
                desc_parts.append(f"第{details.get('step_number', '?')}批")
                desc_parts.append(f"操作人: {details.get('operator', '')}")
            elif log.operation_type == 'gray_release_skip':
                desc_parts.append(f"第{details.get('step_number', '?')}批")
                desc_parts.append(f"原因: {details.get('reason', '')}")

            timeline.append({
                'time': log.operation_time,
                'icon': icon,
                'label': label,
                'operator': log.operator,
                'description': ' | '.join([p for p in desc_parts if p]),
                'operation_type': log.operation_type,
                'details': details
            })

        timeline.sort(key=lambda x: x['time'])
    finally:
        db.close()

    return timeline


@release.command('status')
@click.argument('release_id', type=int)
def release_status(release_id: int):
    """查看发布详情"""
    click.echo(f"📊 发布详情: release_id={release_id}")

    approval_status = approval_manager.get_approval_status(release_id)
    click.echo(f"\n📝 审批状态: {approval_status['status']}")
    click.echo(f"   风险级别: {approval_status['risk_level']}")
    db_tmp = get_session()
    try:
        rel = db_tmp.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
        if rel and rel.current_running_version:
            click.echo(f"   当前运行版本: {rel.current_running_version}")
        if rel and rel.previous_version:
            click.echo(f"   上一稳定版本: {rel.previous_version}")
    finally:
        db_tmp.close()
    for a in approval_status['approvals']:
        status_icon = "✅" if a['status'] == '已通过' else ("⏳" if a['status'] == '待审批' else "❌")
        click.echo(f"   {status_icon} 第{a['step']}步: {a['role']} - {a['approver']} ({a['status']})")

    try:
        progress = gray_release_manager.get_release_progress(release_id)
        click.echo(f"\n🚀 发布进度: {progress['current_percentage']:.0f}%")
        click.echo(f"   状态: {progress['status']}")
        if progress.get('failed_steps', 0) > 0:
            click.echo(f"   ⚠️  失败步骤: {progress['failed_steps']} 个批次")
        for s in progress['steps']:
            if s['status'] == '已完成':
                status_icon = "✅"
            elif s['status'] == '失败':
                status_icon = "❌"
            elif s['status'] == '执行中':
                status_icon = "⏳"
            elif s['status'] == '已取消':
                status_icon = "🚫"
            else:
                status_icon = "⬜"
            click.echo(f"   {status_icon} 第{s['step_number']}步: {s['percentage']:.0f}% - {s['status']}")
            if s.get('failed_departments'):
                click.echo(f"      ❌ 失败营业部: {', '.join(s['failed_departments'])}")
    except:
        pass

    monitor_status = monitor.get_current_status(release_id)
    if monitor_status:
        click.echo(f"\n👁️  监控状态: {'运行中' if monitor_status['monitoring'] else '未运行'}")
        data = monitor_status['latest_data']
        click.echo(f"   最新采集时间: {data['monitor_time']}")
        click.echo(f"   行情延迟: {data['market_data_latency_ms']:.2f}ms")
        click.echo(f"   委托失败率: {data['order_failure_rate'] * 100:.4f}%")
        click.echo(f"   成交异常率: {data['trade_abnormal_rate'] * 100:.4f}%")
        if data['alerts']:
            click.echo(f"   ⚠️  告警: {len(data['alerts'])} 条")

    timeline = _build_release_timeline(release_id)
    if timeline:
        click.echo(f"\n🕒 发布时间线（共 {len(timeline)} 个事件，按时间顺序）")
        for i, evt in enumerate(timeline, 1):
            time_str = evt['time'].strftime('%m-%d %H:%M:%S')
            click.echo(f"   {evt['icon']} [{time_str}] {evt['label']}")
            click.echo(f"      操作人: {evt['operator']}")
            if evt['description']:
                click.echo(f"      {evt['description']}")


@release.command('export')
@click.argument('release_id', type=int)
@click.option('--format', 'export_format', type=click.Choice(['json', 'md', 'markdown']),
              default='json', help='导出格式：json 或 markdown')
@click.option('--output', '-o', default=None, help='输出文件路径（默认保存到 reports/ 目录）')
@click.option('--operator', default='admin', help='操作人')
def export_release(release_id: int, export_format: str, output: str, operator: str):
    """导出发布全链路信息（监管追溯用）"""
    click.echo(f"📤 导出发布信息: release_id={release_id}, 格式={export_format}")

    db = get_session()
    try:
        release = db.query(ReleaseRequest).filter(ReleaseRequest.id == release_id).first()
        if not release:
            click.echo(f"❌ 发布申请 {release_id} 不存在")
            return

        from models import ApprovalRecord, GrayReleaseStep, MonitorRecord, RollbackRecord, PreCheckItem

        export_data = {
            'export_info': {
                'export_time': datetime.now().isoformat(),
                'exported_by': operator,
                'release_id': release_id,
                'request_id': release.request_id
            },
            'basic_info': {
                'id': release.id,
                'request_id': release.request_id,
                'version': release.version,
                'previous_version': release.previous_version,
                'current_running_version': release.current_running_version,
                'title': release.title,
                'description': release.description,
                'risk_level': release.risk_level,
                'status': release.status,
                'submitter': release.submitter,
                'submit_time': release.submit_time.isoformat() if release.submit_time else None,
                'plan_release_time': release.plan_release_time.isoformat() if release.plan_release_time else None,
                'actual_release_start_time': release.actual_release_start_time.isoformat() if release.actual_release_start_time else None,
                'actual_release_end_time': release.actual_release_end_time.isoformat() if release.actual_release_end_time else None,
                'departments': release.departments,
                'trade_types': release.trade_types
            }
        }

        pre_checks = db.query(PreCheckItem).filter(PreCheckItem.release_id == release_id).order_by(PreCheckItem.id).all()
        export_data['pre_checks'] = [
            {
                'check_type': p.check_type,
                'check_name': p.check_name,
                'check_value': p.check_value,
                'threshold': p.threshold,
                'passed': p.passed,
                'details': p.details,
                'check_time': p.check_time.isoformat() if p.check_time else None
            }
            for p in pre_checks
        ]

        approvals = db.query(ApprovalRecord).filter(ApprovalRecord.release_id == release_id).order_by(ApprovalRecord.step_number).all()
        export_data['approvals'] = [
            {
                'step_number': a.step_number,
                'role': a.role,
                'approver': a.approver,
                'status': a.status,
                'comment': a.comment,
                'approval_time': a.approval_time.isoformat() if a.approval_time else None
            }
            for a in approvals
        ]

        gray_steps = db.query(GrayReleaseStep).filter(GrayReleaseStep.release_id == release_id).order_by(GrayReleaseStep.step_number).all()
        export_data['gray_release_steps'] = [
            {
                'step_number': g.step_number,
                'percentage': g.percentage,
                'departments': g.departments,
                'failed_departments': g.failed_departments,
                'status': g.status,
                'start_time': g.start_time.isoformat() if g.start_time else None,
                'end_time': g.end_time.isoformat() if g.end_time else None,
                'monitor_result': g.monitor_result
            }
            for g in gray_steps
        ]

        monitor_records = db.query(MonitorRecord).filter(MonitorRecord.release_id == release_id).order_by(MonitorRecord.monitor_time.desc()).limit(100).all()
        monitor_records.reverse()
        export_data['monitor_summary'] = {
            'total_records': len(monitor_records),
            'abnormal_count': sum(1 for m in monitor_records if not m.is_normal),
            'avg_latency_ms': sum(m.market_data_latency_ms for m in monitor_records) / len(monitor_records) if monitor_records else 0,
            'max_latency_ms': max((m.market_data_latency_ms for m in monitor_records), default=0),
            'avg_order_failure_rate': sum(m.order_failure_rate for m in monitor_records) / len(monitor_records) if monitor_records else 0,
            'latest_10_records': [
                {
                    'monitor_time': m.monitor_time.isoformat(),
                    'market_data_latency_ms': m.market_data_latency_ms,
                    'order_failure_rate': m.order_failure_rate,
                    'trade_abnormal_rate': m.trade_abnormal_rate,
                    'fund_freeze_error_rate': m.fund_freeze_error_rate,
                    'is_normal': m.is_normal,
                    'alerts': m.alerts
                }
                for m in monitor_records[-10:]
            ]
        }

        rollbacks = db.query(RollbackRecord).filter(RollbackRecord.release_id == release_id).order_by(RollbackRecord.id.desc()).all()
        export_data['rollback_records'] = [
            {
                'id': r.id,
                'trigger_reason': r.trigger_reason,
                'trigger_alert': r.trigger_alert,
                'rollback_start_time': r.rollback_start_time.isoformat() if r.rollback_start_time else None,
                'rollback_end_time': r.rollback_end_time.isoformat() if r.rollback_end_time else None,
                'rollback_status': r.rollback_status,
                'previous_version': r.previous_version,
                'affected_investors_count': r.affected_investors_count,
                'affected_trades_count': r.affected_trades_count,
                'root_cause': r.root_cause,
                'regulatory_explanation': r.regulatory_explanation,
                'rollback_report_path': r.rollback_report_path,
                'notifications_sent': r.notifications_sent
            }
            for r in rollbacks
        ]

        timeline = _build_release_timeline(release_id)
        export_data['timeline'] = [
            {
                'time': t['time'].isoformat(),
                'label': t['label'],
                'operation_type': t['operation_type'],
                'operator': t['operator'],
                'description': t['description']
            }
            for t in timeline
        ]

        all_audit = db.query(AuditLog).order_by(AuditLog.operation_time).all()
        release_audit = []
        for log in all_audit:
            d = log.details or {}
            if isinstance(d, dict) and d.get('release_id') == release_id:
                release_audit.append({
                    'operation_id': log.operation_id,
                    'operation_type': log.operation_type,
                    'operator': log.operator,
                    'operation_time': log.operation_time.isoformat(),
                    'details': log.details
                })
        export_data['audit_log_summary'] = {
            'total_operations': len(release_audit),
            'records': release_audit
        }

        if export_format == 'json':
            content = json.dumps(export_data, ensure_ascii=False, indent=2)
            if not output:
                output = os.path.join('reports', f"release_export_{release_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
        else:
            md_lines = []
            bi = export_data['basic_info']
            md_lines.append(f"# 发布申请导出报告 - {bi['version']}")
            md_lines.append("")
            md_lines.append(f"**导出时间**: {export_data['export_info']['export_time']}")
            md_lines.append(f"**导出人**: {export_data['export_info']['exported_by']}")
            md_lines.append("")
            md_lines.append("## 1. 基本信息")
            md_lines.append("")
            md_lines.append(f"| 字段 | 值 |")
            md_lines.append(f"|------|-----|")
            md_lines.append(f"| 发布ID | {bi['id']} |")
            md_lines.append(f"| 申请编号 | {bi['request_id']} |")
            md_lines.append(f"| 版本 | {bi['version']} |")
            md_lines.append(f"| 上一版本 | {bi['previous_version'] or '-'} |")
            md_lines.append(f"| 当前运行版本 | {bi['current_running_version'] or '-'} |")
            md_lines.append(f"| 标题 | {bi['title']} |")
            md_lines.append(f"| 风险级别 | {bi['risk_level']} |")
            md_lines.append(f"| 状态 | {bi['status']} |")
            md_lines.append(f"| 提交人 | {bi['submitter']} |")
            md_lines.append(f"| 提交时间 | {bi['submit_time'] or '-'} |")
            md_lines.append(f"| 涉及营业部 | {', '.join(bi['departments'] or [])} |")
            md_lines.append(f"| 涉及品种 | {', '.join(bi['trade_types'] or [])} |")
            md_lines.append("")

            md_lines.append("## 2. 前置检查")
            md_lines.append("")
            if export_data['pre_checks']:
                md_lines.append("| 检查项 | 检查值 | 阈值 | 结果 |")
                md_lines.append("|--------|--------|------|------|")
                for p in export_data['pre_checks']:
                    status = "✅ 通过" if p['passed'] else "❌ 失败"
                    md_lines.append(f"| {p['check_name']} | {p['check_value']} | {p['threshold']} | {status} |")
            else:
                md_lines.append("暂无检查记录")
            md_lines.append("")

            md_lines.append("## 3. 审批记录")
            md_lines.append("")
            if export_data['approvals']:
                md_lines.append("| 步骤 | 角色 | 审批人 | 状态 | 审批时间 | 意见 |")
                md_lines.append("|------|------|--------|------|----------|------|")
                for a in export_data['approvals']:
                    md_lines.append(f"| {a['step_number']} | {a['role']} | {a['approver']} | {a['status']} | {a['approval_time'] or '-'} | {a['comment'] or '-'} |")
            else:
                md_lines.append("暂无审批记录")
            md_lines.append("")

            md_lines.append("## 4. 灰度发布批次")
            md_lines.append("")
            if export_data['gray_release_steps']:
                md_lines.append("| 批次 | 比例 | 状态 | 开始时间 | 结束时间 | 失败营业部 |")
                md_lines.append("|------|------|------|----------|----------|------------|")
                for g in export_data['gray_release_steps']:
                    failed = ', '.join(g.get('failed_departments') or []) if g.get('failed_departments') else '-'
                    md_lines.append(f"| {g['step_number']} | {g['percentage']*100:.0f}% | {g['status']} | {g['start_time'] or '-'} | {g['end_time'] or '-'} | {failed} |")
            else:
                md_lines.append("暂无发布批次")
            md_lines.append("")

            ms = export_data['monitor_summary']
            md_lines.append("## 5. 监控指标摘要")
            md_lines.append("")
            md_lines.append(f"- 监控记录总数: **{ms['total_records']}** 条")
            md_lines.append(f"- 异常记录数: **{ms['abnormal_count']}** 条")
            md_lines.append(f"- 平均行情延迟: **{ms['avg_latency_ms']:.2f}ms**")
            md_lines.append(f"- 最大行情延迟: **{ms['max_latency_ms']:.2f}ms**")
            md_lines.append(f"- 平均委托失败率: **{ms['avg_order_failure_rate']*100:.4f}%**")
            md_lines.append("")

            md_lines.append("## 6. 回滚记录")
            md_lines.append("")
            if export_data['rollback_records']:
                for r in export_data['rollback_records']:
                    md_lines.append(f"### 回滚 #{r['id']}")
                    md_lines.append("")
                    md_lines.append(f"- 触发原因: {r['trigger_reason']}")
                    md_lines.append(f"- 状态: {r['rollback_status']}")
                    md_lines.append(f"- 开始时间: {r['rollback_start_time']}")
                    md_lines.append(f"- 结束时间: {r['rollback_end_time']}")
                    md_lines.append(f"- 恢复版本: {r['previous_version']}")
                    md_lines.append(f"- 影响投资者: {r['affected_investors_count']} 人")
                    md_lines.append(f"- 影响交易: {r['affected_trades_count']} 笔")
                    md_lines.append(f"- 根因分析: {r['root_cause']}")
                    md_lines.append(f"- 监管说明: {r['regulatory_explanation']}")
                    md_lines.append(f"- 回滚报告: `{r['rollback_report_path']}`")
                    md_lines.append("")
            else:
                md_lines.append("暂无回滚记录")
                md_lines.append("")

            md_lines.append("## 7. 发布时间线")
            md_lines.append("")
            if export_data['timeline']:
                for t in export_data['timeline']:
                    md_lines.append(f"- **{t['time']}** - {t['label']} (操作人: {t['operator']})")
                    if t['description']:
                        md_lines.append(f"  - {t['description']}")
            else:
                md_lines.append("暂无时间线记录")
            md_lines.append("")

            als = export_data['audit_log_summary']
            md_lines.append("## 8. 审计日志摘要")
            md_lines.append("")
            md_lines.append(f"共 {als['total_operations']} 条操作记录")
            md_lines.append("")
            md_lines.append("| 操作类型 | 操作人 | 操作时间 |")
            md_lines.append("|----------|--------|----------|")
            for a in als['records']:
                md_lines.append(f"| {a['operation_type']} | {a['operator']} | {a['operation_time']} |")
            md_lines.append("")

            content = "\n".join(md_lines)
            if not output:
                output = os.path.join('reports', f"release_export_{release_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md")

        os.makedirs(os.path.dirname(output) if os.path.dirname(output) else '.', exist_ok=True)
        with open(output, 'w', encoding='utf-8') as f:
            f.write(content)

        audit_logger.log(
            'release_export',
            operator,
            {
                'release_id': release_id,
                'format': export_format,
                'output_path': output
            }
        )

        click.echo(f"\n✅ 导出成功")
        click.echo(f"   文件路径: {output}")
        click.echo(f"   文件大小: {os.path.getsize(output):,} 字节")

    finally:
        db.close()


@release.command('retry-step')
@click.argument('release_id', type=int)
@click.argument('step_number', type=int)
@click.option('--operator', default='admin', help='操作人')
def retry_step(release_id: int, step_number: int, operator: str):
    """重试失败的发布批次"""
    click.echo(f"🔁 重试发布批次: release_id={release_id}, step={step_number}")

    try:
        result = gray_release_manager.retry_failed_step(release_id, step_number, operator)

        if result['success']:
            click.echo(f"\n✅ 第{step_number}步重试成功")
            click.echo(f"   发布整体状态: {result['release_status']}")
        else:
            click.echo(f"\n❌ 第{step_number}步重试仍失败")
            click.echo(f"   发布整体状态: {result['release_status']}")
    except Exception as e:
        click.echo(f"❌ 重试失败: {e}")


@release.command('skip-step')
@click.argument('release_id', type=int)
@click.argument('step_number', type=int)
@click.option('--reason', required=True, help='跳过原因')
@click.option('--operator', default='admin', help='操作人')
def skip_step(release_id: int, step_number: int, reason: str, operator: str):
    """人工跳过失败批次（需填写原因）"""
    click.echo(f"⏭️  人工跳过发布批次: release_id={release_id}, step={step_number}")
    click.echo(f"   原因: {reason}")

    if click.confirm('确定要人工跳过该批次吗？此操作将记录审计日志', abort=True):
        try:
            result = gray_release_manager.skip_failed_step(release_id, step_number, reason, operator)
            click.echo(f"\n✅ 第{step_number}步已人工跳过")
            click.echo(f"   发布整体状态: {result['release_status']}")
        except Exception as e:
            click.echo(f"❌ 跳过操作失败: {e}")


@release.command('rollback')
@click.argument('release_id', type=int)
@click.option('--reason', required=True, help='回滚原因')
@click.option('--operator', default='admin', help='操作人')
def manual_rollback(release_id: int, reason: str, operator: str):
    """手动触发回滚"""
    click.echo(f"⚠️  手动触发回滚: release_id={release_id}")
    click.echo(f"   原因: {reason}")

    if click.confirm('确定要执行回滚吗？此操作不可撤销', abort=True):
        result = rollback_manager.manual_rollback(release_id, reason, operator)
        click.echo(f"\n✅ 回滚完成")
        click.echo(f"   回滚ID: {result.id}")
        click.echo(f"   恢复版本: {result.previous_version}")
        click.echo(f"   影响投资者: {result.affected_investors_count:,} 人")
        click.echo(f"   影响交易: {result.affected_trades_count:,} 笔")
        click.echo(f"   报告路径: {result.rollback_report_path}")


@cli.group()
def drill():
    """回滚演练管理"""
    pass


@drill.command('create')
@click.option('--name', required=True, help='演练名称')
@click.option('--type', 'drill_type', required=True, help='演练类型',
              type=click.Choice(['行情推送异常', '委托失败率过高', '清算交收异常', '全链路故障']))
@click.option('--version', required=True, help='目标版本')
@click.option('--operator', default='admin', help='操作人')
def create_drill(name: str, drill_type: str, version: str, operator: str):
    """创建回滚演练"""
    click.echo(f"🎯 创建回滚演练: {name}")

    drill = drill_manager.create_drill_plan(name, drill_type, version, operator)

    click.echo(f"✅ 演练创建成功")
    click.echo(f"   ID: {drill.id}")
    click.echo(f"   类型: {drill.drill_type}")
    click.echo(f"   目标版本: {drill.target_version}")


@drill.command('execute')
@click.argument('drill_id', type=int)
@click.option('--operator', default='admin', help='操作人')
def execute_drill(drill_id: int, operator: str):
    """执行回滚演练"""
    click.echo(f"🏃 执行演练: drill_id={drill_id}")

    drill = drill_manager.execute_drill(drill_id, operator)

    duration = (drill.end_time - drill.start_time).total_seconds() if drill.end_time else 0

    click.echo(f"\n✅ 演练完成")
    click.echo(f"   结果: {'✅ 通过' if drill.overall_result == '通过' else '❌ 未通过'}")
    click.echo(f"   用时: {duration:.2f} 秒")
    click.echo(f"   报告路径: {drill.report_path}")

    click.echo(f"\n📋 详细结果:")
    if drill.order_validation_result:
        status = "✅" if drill.order_validation_result['passed'] else "❌"
        click.echo(f"   {status} 委托链路校验")
    if drill.trade_validation_result:
        status = "✅" if drill.trade_validation_result['passed'] else "❌"
        click.echo(f"   {status} 成交链路校验")
    if drill.settlement_validation_result:
        status = "✅" if drill.settlement_validation_result['passed'] else "❌"
        click.echo(f"   {status} 清算链路校验")


@drill.command('list')
@click.option('--limit', default=10, help='显示数量')
def list_drills(limit: int):
    """查看演练列表"""
    drills = drill_manager.get_drill_history(limit)

    click.echo(f"{'ID':<5} {'名称':<20} {'类型':<14} {'结果':<10} {'创建人':<10} {'创建时间'}")
    click.echo("-" * 75)
    for d in drills:
        status_icon = "✅" if d['overall_result'] == '通过' else ("⏳" if d['overall_result'] == '待执行' else "❌")
        click.echo(f"{d['id']:<5} {d['drill_name']:<20} {d['drill_type']:<14} {status_icon} {d['overall_result']:<8} {d['created_by']:<10} {d['start_time'][:16] if d['start_time'] else '-'}")


@cli.group()
def report():
    """报表管理"""
    pass


@report.command('weekly')
@click.option('--date', default=None, help='参考日期 (YYYY-MM-DD)')
@click.option('--operator', default='admin', help='操作人')
def generate_weekly(date: Optional[str], operator: str):
    """生成周度报表"""
    ref_date = datetime.strptime(date, '%Y-%m-%d') if date else None
    click.echo(f"📊 生成周度报表...")

    report = report_generator.generate_weekly_statistics(operator, ref_date)

    click.echo(f"✅ 周度报表生成完成")
    click.echo(f"   周期: {report.week_start.strftime('%Y-%m-%d')} 至 {report.week_end.strftime('%Y-%m-%d')}")
    click.echo(f"   发布总数: {report.total_releases}")
    click.echo(f"   发布成功率: {report.release_success_rate:.2f}%")
    click.echo(f"   回滚次数: {report.rollback_count}")
    click.echo(f"   平均行情延迟: {report.avg_market_latency:.2f}ms")
    click.echo(f"\n   PDF报告: {report.pdf_report_path}")
    click.echo(f"   Excel报表: {report.excel_report_path}")


@report.command('list-weekly')
@click.option('--limit', default=10, help='显示数量')
def list_weekly_reports(limit: int):
    """查看周度报表历史"""
    reports = report_generator.get_weekly_report_history(limit)

    click.echo(f"{'ID':<5} {'周期':<25} {'发布数':<8} {'成功率':<10} {'回滚数':<8} {'平均延迟':<12}")
    click.echo("-" * 75)
    for r in reports:
        period = f"{r['week_start'][:10]} ~ {r['week_end'][:10]}"
        click.echo(f"{r['id']:<5} {period:<25} {r['total_releases']:<8} {r['release_success_rate']:>7.2f}%  {r['rollback_count']:<8} {r['avg_market_latency']:>8.2f}ms")


@report.command('query')
@click.option('--start', default=None, help='开始时间 (YYYY-MM-DD)')
@click.option('--end', default=None, help='结束时间 (YYYY-MM-DD)')
@click.option('--department', default=None, help='营业部')
@click.option('--trade-type', default=None, help='交易品种')
@click.option('--version', default=None, help='版本号')
@click.option('--status', default=None, help='状态')
@click.option('--export', is_flag=True, help='导出到Excel')
@click.option('--limit', default=100, help='返回数量')
def query_history(start: Optional[str], end: Optional[str], department: Optional[str],
                  trade_type: Optional[str], version: Optional[str], status: Optional[str],
                  export: bool, limit: int):
    """查询历史发布记录"""
    start_dt = datetime.strptime(start, '%Y-%m-%d') if start else None
    end_dt = datetime.strptime(end, '%Y-%m-%d') if end else None

    click.echo("🔍 查询发布记录...")

    records = report_generator.query_release_history(
        start_time=start_dt,
        end_time=end_dt,
        department=department,
        trade_type=trade_type,
        version=version,
        status=status,
        limit=limit
    )

    click.echo(f"\n✅ 找到 {len(records)} 条记录")

    if records:
        click.echo(f"\n{'ID':<5} {'版本':<12} {'标题':<20} {'风险级别':<14} {'状态':<14} {'提交时间'}")
        click.echo("-" * 80)
        for r in records[:20]:
            click.echo(f"{r['id']:<5} {r['version']:<12} {r['title'][:18]:<20} {r['risk_level']:<14} {r['status']:<14} {r['submit_time'][:16]}")
        if len(records) > 20:
            click.echo(f"... 还有 {len(records) - 20} 条记录")

    if export and records:
        output_path = report_generator.export_releases_to_excel(records)
        click.echo(f"\n📤 已导出到: {output_path}")


@cli.group()
def audit():
    """审计日志管理"""
    pass


@audit.command('verify')
def verify_audit():
    """验证审计日志完整性"""
    click.echo("🔐 验证审计日志完整性...")

    result = audit_logger.verify_integrity()

    click.echo(f"\n✅ 验证完成")
    click.echo(f"   总记录数: {result['total_records']}")
    click.echo(f"   完整性: {'✅ 通过' if result['valid'] else '❌ 失败'}")
    if result.get('chain_break_count') is not None:
        click.echo(f"   链断裂记录: {result['chain_break_count']} 条")
        click.echo(f"   被篡改/签名异常: {result['tampered_count']} 条")
    click.echo(f"   {result['message']}")

    if result['invalid_records']:
        click.echo(f"\n❌ 异常记录明细:")
        for rec in result['invalid_records']:
            click.echo(f"\n   - ID {rec['id']} ({rec.get('operation_type','')}):")
            click.echo(f"     operation_id: {rec['operation_id']}")
            click.echo(f"     错误: {rec['error']}")
            if rec.get('expected') is not None:
                click.echo(f"     期望前序哈希: {rec['expected']}")
                click.echo(f"     实际前序哈希: {rec['actual']}")
            if rec.get('content_expected') is not None:
                click.echo(f"     期望内容哈希: {rec['content_expected'][:16]}...")
                click.echo(f"     实际内容哈希: {rec['content_actual'][:16]}...")
            if rec.get('sig_expected') is not None:
                click.echo(f"     期望签名: {rec['sig_expected'][:16]}...")
                click.echo(f"     实际签名: {rec['sig_actual'][:16]}...")


@audit.command('query')
@click.option('--type', 'op_type', default=None, help='操作类型')
@click.option('--operator', default=None, help='操作人')
@click.option('--limit', default=20, help='显示数量')
def query_audit(op_type: Optional[str], operator: Optional[str], limit: int):
    """查询审计日志"""
    logs = audit_logger.query_logs(
        operation_type=op_type,
        operator=operator,
        limit=limit
    )

    click.echo(f"{'操作ID':<36} {'类型':<20} {'操作人':<10} {'时间':<20}")
    click.echo("-" * 90)
    for log in logs:
        click.echo(f"{log['operation_id']:<36} {log['operation_type']:<20} {log['operator']:<10} {log['operation_time'][:19]}")


@release.command('full-process')
@click.option('--title', default='测试发布', help='发布标题')
@click.option('--version', default=None, help='版本号')
@click.option('--operator', default='admin', help='操作人')
@click.option('--auto-rollback-demo', is_flag=True, help='演示自动回滚')
def full_process_demo(title: str, version: Optional[str], operator: str, auto_rollback_demo: bool):
    """完整流程演示（测试用）"""
    click.echo("=" * 60)
    click.echo("🚀 证券交易自动化管理系统 - 完整流程演示")
    click.echo("=" * 60)

    if not version:
        version = f"v2.0.{int(time.time()) % 1000}"

    click.echo(f"\n📝 1/7 创建发布申请")
    db = get_session()
    try:
        from config import RISK_LEVELS
        release = ReleaseRequest(
            request_id=str(uuid.uuid4()).replace('-', '')[:32],
            version=version,
            previous_version='v1.0.0',
            title=title,
            description='系统功能升级发布',
            risk_level=RISK_LEVELS['NON_TRADING_HOUR']['name'],
            submitter=operator,
            departments=DEPARTMENTS[:6],
            trade_types=TRADE_TYPES[:3]
        )
        db.add(release)
        db.commit()
        db.refresh(release)
        release_id = release.id
        click.echo(f"   ✅ 发布申请已创建，ID: {release_id}, 版本: {version}")
    finally:
        db.close()

    click.echo(f"\n🔍 2/7 前置条件检查")
    all_passed, results = pre_checker.run_pre_checks(release_id, operator)
    for result in results:
        status = "✅" if result.passed else "❌"
        click.echo(f"   {status} {result.check_name}: {result.check_value} >= {result.threshold}")
    if not all_passed:
        click.echo("❌ 前置检查失败，流程终止")
        return

    click.echo(f"\n📝 3/7 创建并通过审批")
    risk_level, steps = approval_manager.create_approval_flow(release_id, operator)
    click.echo(f"   ✅ 风险级别: {risk_level}")
    approval_manager.auto_complete_all_approvals(release_id, operator)
    click.echo(f"   ✅ 所有审批已通过")

    click.echo(f"\n🎯 4/7 创建灰度发布计划")
    strategy_desc, steps = gray_release_manager.create_gray_release_plan(release_id, operator)
    click.echo(f"   ✅ 发布策略: {strategy_desc}")

    click.echo(f"\n🚀 5/7 执行灰度发布")
    for step in steps:
        click.echo(f"   执行第{step.step_number}步 ({step.percentage * 100:.0f}%)...")
        result = gray_release_manager.execute_step(release_id, step.step_number, operator)
        if result['success']:
            click.echo(f"   ✅ 第{step.step_number}步发布成功")
            if step.interval_minutes > 0:
                click.echo(f"   (跳过 {step.interval_minutes} 分钟等待)")
        else:
            click.echo(f"   ❌ 发布失败，终止流程")
            return

    click.echo(f"\n👁️  6/7 启动实时监控")
    monitor.start_monitoring(release_id, operator)
    click.echo(f"   ✅ 监控已启动，每30秒采集指标")

    if auto_rollback_demo:
        click.echo(f"\n⚠️  7/7 演示: 模拟异常触发自动回滚")
        click.echo("   等待监控检测到异常 (模拟)...")
        time.sleep(2)

        from monitor import MonitorAlert, MonitorData
        mock_alert = MonitorAlert(
            metric='market_data_latency_ms',
            value=850.0,
            threshold=500.0,
            severity='high',
            message='行情延迟 850ms 超过阈值 500ms'
        )
        mock_data = MonitorData(
            market_data_latency_ms=850.0,
            order_failure_rate=0.8,
            trade_abnormal_rate=0.05,
            fund_freeze_error_rate=0.01,
            alerts=[mock_alert],
            is_normal=False
        )

        monitor.stop_monitoring(release_id, 'system')
        rollback_record = rollback_manager.trigger_rollback(release_id, mock_data, 'system')

        click.echo(f"\n   ✅ 自动回滚完成!")
        click.echo(f"      恢复版本: {rollback_record.previous_version}")
        click.echo(f"      影响投资者: {rollback_record.affected_investors_count:,} 人")
        click.echo(f"      影响交易: {rollback_record.affected_trades_count:,} 笔")
        click.echo(f"      报告: {rollback_record.rollback_report_path}")
    else:
        click.echo(f"\n⏹️  7/7 停止监控，完成发布")
        monitor.stop_monitoring(release_id, operator)
        click.echo(f"   ✅ 发布完成，版本 {version} 已上线")

    click.echo(f"\n📊 生成周度报表...")
    weekly = report_generator.generate_weekly_statistics(operator)
    click.echo(f"   PDF: {weekly.pdf_report_path}")
    click.echo(f"   Excel: {weekly.excel_report_path}")

    click.echo(f"\n" + "=" * 60)
    click.echo("✅ 演示流程完成")
    click.echo("=" * 60)


if __name__ == '__main__':
    cli()
