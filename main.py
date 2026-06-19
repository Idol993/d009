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

from models import init_db, get_session, ReleaseRequest, ReleaseStatus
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


@release.command('status')
@click.argument('release_id', type=int)
def release_status(release_id: int):
    """查看发布详情"""
    click.echo(f"📊 发布详情: release_id={release_id}")

    approval_status = approval_manager.get_approval_status(release_id)
    click.echo(f"\n📝 审批状态: {approval_status['status']}")
    for a in approval_status['approvals']:
        status_icon = "✅" if a['status'] == '已通过' else ("⏳" if a['status'] == '待审批' else "❌")
        click.echo(f"   {status_icon} 第{a['step']}步: {a['role']} - {a['approver']} ({a['status']})")

    try:
        progress = gray_release_manager.get_release_progress(release_id)
        click.echo(f"\n🚀 发布进度: {progress['current_percentage']:.0f}%")
        click.echo(f"   状态: {progress['status']}")
        for s in progress['steps']:
            status_icon = "✅" if s['status'] == '已完成' else ("⏳" if s['status'] == '执行中' else "⬜")
            click.echo(f"   {status_icon} 第{s['step_number']}步: {s['percentage']:.0f}% - {s['status']}")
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
    click.echo(f"   {result['message']}")

    if result['invalid_records']:
        click.echo(f"\n❌ 异常记录:")
        for rec in result['invalid_records']:
            click.echo(f"   - ID {rec['id']} ({rec['operation_id']}): {rec['error']}")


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
