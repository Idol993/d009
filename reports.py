import os
import json
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from io import BytesIO

import pandas as pd
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib import rcParams
from sqlalchemy.orm import Session
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    Image as RLImage, PageBreak
)
from reportlab.lib.enums import TA_CENTER, TA_LEFT

from config import REPORT_DIR, DEPARTMENTS, TRADE_TYPES
from models import (
    ReleaseRequest, RollbackRecord, MonitorRecord,
    WeeklyReport, ReleaseStatus, get_session
)
from audit_log import audit_logger

rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'Arial Unicode MS']
rcParams['axes.unicode_minus'] = False


class ReportGenerator:
    def __init__(self):
        pass

    def _get_week_date_range(self, reference_date: Optional[datetime] = None) -> Tuple[datetime, datetime]:
        if reference_date is None:
            reference_date = datetime.now()

        start = reference_date - timedelta(days=reference_date.weekday())
        start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=6, hours=23, minutes=59, seconds=59)

        return start, end

    def generate_weekly_statistics(self, operator: str,
                                   reference_date: Optional[datetime] = None) -> WeeklyReport:
        db: Session = get_session()
        try:
            week_start, week_end = self._get_week_date_range(reference_date)

            existing = db.query(WeeklyReport).filter(
                WeeklyReport.week_start == week_start,
                WeeklyReport.week_end == week_end
            ).first()

            if existing:
                return existing

            releases = db.query(ReleaseRequest).filter(
                ReleaseRequest.created_at >= week_start,
                ReleaseRequest.created_at <= week_end
            ).all()

            total_releases = len(releases)
            successful_releases = len([
                r for r in releases
                if r.status in [ReleaseStatus.COMPLETED.value, ReleaseStatus.RELEASED.value]
            ])
            release_success_rate = (successful_releases / total_releases * 100) if total_releases > 0 else 0.0

            rollbacks = db.query(RollbackRecord).filter(
                RollbackRecord.rollback_start_time >= week_start,
                RollbackRecord.rollback_start_time <= week_end
            ).all()
            rollback_count = len(rollbacks)

            monitor_records = db.query(MonitorRecord).filter(
                MonitorRecord.monitor_time >= week_start,
                MonitorRecord.monitor_time <= week_end
            ).all()

            avg_market_latency = (
                np.mean([m.market_data_latency_ms for m in monitor_records])
                if monitor_records else 0.0
            )
            avg_order_failure_rate = (
                np.mean([m.order_failure_rate for m in monitor_records]) * 100
                if monitor_records else 0.0
            )
            avg_trade_abnormal_rate = (
                np.mean([m.trade_abnormal_rate for m in monitor_records]) * 100
                if monitor_records else 0.0
            )

            weekly_report = WeeklyReport(
                week_start=week_start,
                week_end=week_end,
                total_releases=total_releases,
                successful_releases=successful_releases,
                release_success_rate=round(release_success_rate, 2),
                rollback_count=rollback_count,
                avg_market_latency=round(avg_market_latency, 2),
                avg_order_failure_rate=round(avg_order_failure_rate, 4),
                avg_trade_abnormal_rate=round(avg_trade_abnormal_rate, 4)
            )

            db.add(weekly_report)
            db.flush()

            pdf_path = self._generate_weekly_pdf(weekly_report, releases, rollbacks, monitor_records)
            excel_path = self._generate_weekly_excel(weekly_report, releases, rollbacks, monitor_records)

            weekly_report.pdf_report_path = pdf_path
            weekly_report.excel_report_path = excel_path
            db.commit()
            db.refresh(weekly_report)

            audit_logger.log(
                'weekly_report_generate',
                operator,
                {
                    'week_start': week_start.isoformat(),
                    'week_end': week_end.isoformat(),
                    'total_releases': total_releases,
                    'successful_releases': successful_releases,
                    'rollback_count': rollback_count,
                    'pdf_path': pdf_path,
                    'excel_path': excel_path
                }
            )

            return weekly_report

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'weekly_report_error',
                operator,
                {'error': str(e)}
            )
            raise
        finally:
            db.close()

    def _generate_weekly_pdf(self, report: WeeklyReport,
                             releases: List[ReleaseRequest],
                             rollbacks: List[RollbackRecord],
                             monitor_records: List[MonitorRecord]) -> str:
        pdf_filename = f"weekly_report_{report.week_start.strftime('%Y%m%d')}_{report.week_end.strftime('%Y%m%d')}.pdf"
        pdf_path = os.path.join(REPORT_DIR, pdf_filename)

        doc = SimpleDocTemplate(pdf_path, pagesize=A4,
                               rightMargin=0.75 * inch, leftMargin=0.75 * inch,
                               topMargin=0.75 * inch, bottomMargin=0.75 * inch)

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=18,
            alignment=TA_CENTER,
            spaceAfter=20
        )
        heading_style = ParagraphStyle(
            'CustomHeading',
            parent=styles['Heading2'],
            fontSize=14,
            spaceAfter=10
        )
        normal_style = ParagraphStyle(
            'Normal',
            parent=styles['Normal'],
            fontSize=10,
            leading=14
        )

        story = []

        story.append(Paragraph("证券交易系统运营周报", title_style))
        story.append(Paragraph(
            f"统计周期: {report.week_start.strftime('%Y-%m-%d')} 至 {report.week_end.strftime('%Y-%m-%d')}",
            ParagraphStyle('CenterText', parent=normal_style, alignment=TA_CENTER)
        ))
        story.append(Spacer(1, 0.3 * inch))

        story.append(Paragraph("一、核心指标概览", heading_style))

        summary_data = [
            ['指标', '数值', '说明'],
            ['发布总数', str(report.total_releases), '本周提交的发布申请数量'],
            ['成功发布数', str(report.successful_releases), '成功完成的发布数量'],
            ['发布成功率', f"{report.release_success_rate:.2f}%", '成功发布/发布总数'],
            ['回滚次数', str(report.rollback_count), '触发自动或手动回滚的次数'],
            ['平均行情延迟', f"{report.avg_market_latency:.2f} ms", '全周行情推送延迟均值'],
            ['平均委托失败率', f"{report.avg_order_failure_rate:.4f}%", '全周委托处理失败率均值'],
            ['平均成交异常率', f"{report.avg_trade_abnormal_rate:.4f}%", '全周成交异常率均值']
        ]

        summary_table = Table(summary_data, colWidths=[1.8 * inch, 1.5 * inch, 3.2 * inch])
        summary_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E88E5')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
            ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#F5F5F5')),
            ('GRID', (0, 0), (-1, -1), 1, colors.grey)
        ]))
        story.append(summary_table)
        story.append(Spacer(1, 0.3 * inch))

        trend_img_path = self._generate_trend_chart(monitor_records, report)
        if trend_img_path and os.path.exists(trend_img_path):
            story.append(Paragraph("二、交易安全趋势图", heading_style))
            story.append(RLImage(trend_img_path, width=6.5 * inch, height=3.5 * inch))
            story.append(Spacer(1, 0.3 * inch))

        story.append(Paragraph("三、发布明细", heading_style))
        if releases:
            release_data = [['ID', '版本', '标题', '风险级别', '状态', '提交时间']]
            for r in releases[:20]:
                release_data.append([
                    str(r.id),
                    r.version,
                    r.title[:20],
                    r.risk_level,
                    r.status,
                    r.submit_time.strftime('%m-%d %H:%M')
                ])
            if len(releases) > 20:
                release_data.append(['...', '', f'... 共 {len(releases)} 条记录', '', '', ''])

            release_table = Table(release_data, colWidths=[0.5 * inch, 1 * inch, 2 * inch, 1.5 * inch, 1 * inch, 1.5 * inch])
            release_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#4CAF50')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey)
            ]))
            story.append(release_table)
        else:
            story.append(Paragraph("本周暂无发布记录", normal_style))

        if rollbacks:
            story.append(PageBreak())
            story.append(Paragraph("四、回滚明细", heading_style))
            rollback_data = [['ID', '发布ID', '触发原因', '影响投资者', '影响交易', '状态', '时间']]
            for rb in rollbacks:
                rollback_data.append([
                    str(rb.id),
                    str(rb.release_id),
                    rb.trigger_reason[:30],
                    f"{rb.affected_investors_count:,}",
                    f"{rb.affected_trades_count:,}",
                    rb.rollback_status,
                    rb.rollback_start_time.strftime('%m-%d %H:%M')
                ])

            rollback_table = Table(rollback_data, colWidths=[0.5 * inch, 0.7 * inch, 2.3 * inch, 1 * inch, 1 * inch, 0.8 * inch, 1.2 * inch])
            rollback_table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#F44336')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 8),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.grey)
            ]))
            story.append(rollback_table)

        doc.build(story)
        return pdf_path

    def _generate_trend_chart(self, monitor_records: List[MonitorRecord],
                              report: WeeklyReport) -> Optional[str]:
        if not monitor_records:
            return None

        try:
            df = pd.DataFrame([{
                'time': m.monitor_time,
                'latency': m.market_data_latency_ms,
                'order_fail': m.order_failure_rate * 100,
                'trade_abnormal': m.trade_abnormal_rate * 100
            } for m in monitor_records])

            df = df.sort_values('time')
            df.set_index('time', inplace=True)

            fig, axes = plt.subplots(3, 1, figsize=(12, 8), sharex=True)

            axes[0].plot(df.index, df['latency'], color='#1E88E5', linewidth=1.5)
            axes[0].set_ylabel('行情延迟 (ms)')
            axes[0].set_title('行情延迟趋势')
            axes[0].axhline(y=500, color='red', linestyle='--', label='阈值 (500ms)')
            axes[0].legend()
            axes[0].grid(True, alpha=0.3)

            axes[1].plot(df.index, df['order_fail'], color='#FF9800', linewidth=1.5)
            axes[1].set_ylabel('委托失败率 (%)')
            axes[1].set_title('委托失败率趋势')
            axes[1].axhline(y=0.5, color='red', linestyle='--', label='阈值 (0.5%)')
            axes[1].legend()
            axes[1].grid(True, alpha=0.3)

            axes[2].plot(df.index, df['trade_abnormal'], color='#4CAF50', linewidth=1.5)
            axes[2].set_ylabel('成交异常率 (%)')
            axes[2].set_title('成交异常率趋势')
            axes[2].axhline(y=0.1, color='red', linestyle='--', label='阈值 (0.1%)')
            axes[2].legend()
            axes[2].grid(True, alpha=0.3)
            axes[2].set_xlabel('时间')

            plt.tight_layout()

            img_filename = f"trend_chart_{report.week_start.strftime('%Y%m%d')}.png"
            img_path = os.path.join(REPORT_DIR, img_filename)
            plt.savefig(img_path, dpi=100, bbox_inches='tight')
            plt.close()

            return img_path

        except Exception as e:
            print(f"生成趋势图失败: {e}")
            return None

    def _generate_weekly_excel(self, report: WeeklyReport,
                               releases: List[ReleaseRequest],
                               rollbacks: List[RollbackRecord],
                               monitor_records: List[MonitorRecord]) -> str:
        excel_filename = f"weekly_operations_{report.week_start.strftime('%Y%m%d')}_{report.week_end.strftime('%Y%m%d')}.xlsx"
        excel_path = os.path.join(REPORT_DIR, excel_filename)

        with pd.ExcelWriter(excel_path, engine='openpyxl') as writer:
            summary_df = pd.DataFrame([{
                '统计周期': f"{report.week_start.strftime('%Y-%m-%d')} 至 {report.week_end.strftime('%Y-%m-%d')}",
                '发布总数': report.total_releases,
                '成功发布数': report.successful_releases,
                '发布成功率(%)': report.release_success_rate,
                '回滚次数': report.rollback_count,
                '平均行情延迟(ms)': report.avg_market_latency,
                '平均委托失败率(%)': report.avg_order_failure_rate,
                '平均成交异常率(%)': report.avg_trade_abnormal_rate,
                '生成时间': datetime.now().isoformat()
            }])
            summary_df.to_excel(writer, sheet_name='核心指标', index=False)

            if releases:
                release_df = pd.DataFrame([{
                    '发布ID': r.id,
                    '申请编号': r.request_id,
                    '版本号': r.version,
                    '标题': r.title,
                    '描述': r.description or '',
                    '风险级别': r.risk_level,
                    '提交人': r.submitter,
                    '提交时间': r.submit_time.isoformat(),
                    '状态': r.status,
                    '涉及营业部': json.dumps(r.departments, ensure_ascii=False),
                    '涉及交易品种': json.dumps(r.trade_types, ensure_ascii=False)
                } for r in releases])
                release_df.to_excel(writer, sheet_name='发布记录', index=False)

            if rollbacks:
                rollback_df = pd.DataFrame([{
                    '回滚ID': r.id,
                    '发布ID': r.release_id,
                    '触发原因': r.trigger_reason,
                    '开始时间': r.rollback_start_time.isoformat(),
                    '结束时间': r.rollback_end_time.isoformat() if r.rollback_end_time else '',
                    '状态': r.rollback_status,
                    '影响投资者数': r.affected_investors_count,
                    '影响交易数': r.affected_trades_count,
                    '根因分析': r.root_cause or '',
                    '恢复版本': r.previous_version,
                    '报告路径': r.rollback_report_path or ''
                } for r in rollbacks])
                rollback_df.to_excel(writer, sheet_name='回滚记录', index=False)

            if monitor_records:
                monitor_df = pd.DataFrame([{
                    '监控时间': m.monitor_time.isoformat(),
                    '发布ID': m.release_id,
                    '行情延迟(ms)': m.market_data_latency_ms,
                    '委托失败率(%)': m.order_failure_rate * 100,
                    '成交异常率(%)': m.trade_abnormal_rate * 100,
                    '资金冻结错误率(%)': m.fund_freeze_error_rate * 100,
                    '是否正常': m.is_normal,
                    '告警信息': json.dumps(m.alerts or [], ensure_ascii=False)
                } for m in monitor_records])
                monitor_df.to_excel(writer, sheet_name='监控记录', index=False)

        return excel_path

    def query_release_history(self,
                              start_time: Optional[datetime] = None,
                              end_time: Optional[datetime] = None,
                              department: Optional[str] = None,
                              trade_type: Optional[str] = None,
                              version: Optional[str] = None,
                              status: Optional[str] = None,
                              limit: int = 1000) -> List[Dict]:
        db: Session = get_session()
        try:
            query = db.query(ReleaseRequest)

            if start_time:
                query = query.filter(ReleaseRequest.created_at >= start_time)
            if end_time:
                query = query.filter(ReleaseRequest.created_at <= end_time)
            if version:
                query = query.filter(ReleaseRequest.version.like(f"%{version}%"))
            if status:
                query = query.filter(ReleaseRequest.status == status)

            releases = query.order_by(ReleaseRequest.created_at.desc()).all()

            filtered = []
            for release in releases:
                if department and department not in (release.departments or []):
                    continue
                if trade_type and trade_type not in (release.trade_types or []):
                    continue
                filtered.append(release)
                if len(filtered) >= limit:
                    break

            return [
                {
                    'id': r.id,
                    'request_id': r.request_id,
                    'version': r.version,
                    'title': r.title,
                    'description': r.description,
                    'risk_level': r.risk_level,
                    'submitter': r.submitter,
                    'submit_time': r.submit_time.isoformat(),
                    'status': r.status,
                    'departments': r.departments,
                    'trade_types': r.trade_types,
                    'created_at': r.created_at.isoformat(),
                    'actual_release_start_time': r.actual_release_start_time.isoformat() if r.actual_release_start_time else None,
                    'actual_release_end_time': r.actual_release_end_time.isoformat() if r.actual_release_end_time else None
                }
                for r in filtered
            ]
        finally:
            db.close()

    def export_releases_to_excel(self, releases: List[Dict], output_path: Optional[str] = None) -> str:
        if not output_path:
            output_path = os.path.join(
                REPORT_DIR,
                f"release_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
            )

        df = pd.DataFrame(releases)
        df.to_excel(output_path, index=False, engine='openpyxl')

        audit_logger.log(
            'release_export',
            'system',
            {
                'record_count': len(releases),
                'output_path': output_path
            }
        )

        return output_path

    def get_weekly_report_history(self, limit: int = 52) -> List[Dict]:
        db: Session = get_session()
        try:
            reports = db.query(WeeklyReport).order_by(
                WeeklyReport.week_start.desc()
            ).limit(limit).all()

            return [
                {
                    'id': r.id,
                    'week_start': r.week_start.isoformat(),
                    'week_end': r.week_end.isoformat(),
                    'total_releases': r.total_releases,
                    'successful_releases': r.successful_releases,
                    'release_success_rate': r.release_success_rate,
                    'rollback_count': r.rollback_count,
                    'avg_market_latency': r.avg_market_latency,
                    'avg_order_failure_rate': r.avg_order_failure_rate,
                    'avg_trade_abnormal_rate': r.avg_trade_abnormal_rate,
                    'pdf_report_path': r.pdf_report_path,
                    'excel_report_path': r.excel_report_path,
                    'created_at': r.created_at.isoformat()
                }
                for r in reports
            ]
        finally:
            db.close()


report_generator = ReportGenerator()
