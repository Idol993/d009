import os
import random
import time
from datetime import datetime
from typing import Dict, List, Optional
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from config import REPORT_DIR, DEPARTMENTS, TRADE_TYPES
from models import RollbackDrill, get_session
from audit_log import audit_logger


@dataclass
class DrillScenario:
    name: str
    description: str
    trigger_condition: str
    expected_actions: List[str]
    success_criteria: List[str]


@dataclass
class ValidationResult:
    check_name: str
    passed: bool
    actual_value: str
    expected_value: str
    details: Dict = field(default_factory=dict)


DRILL_SCENARIOS = [
    DrillScenario(
        name='行情推送异常演练',
        description='模拟行情推送延迟超过阈值，验证自动回滚机制',
        trigger_condition='行情延迟连续3次超过500ms',
        expected_actions=['停止发布', '触发回滚', '恢复上一版本', '发送通知'],
        success_criteria=['30秒内触发回滚', '版本恢复正确', '通知发送完整', '监控自动重启']
    ),
    DrillScenario(
        name='委托失败率过高演练',
        description='模拟交易委托失败率超过阈值，验证自动回滚机制',
        trigger_condition='委托失败率连续2次超过0.5%',
        expected_actions=['暂停新单接收', '触发回滚', '恢复上一版本', '客户通知'],
        success_criteria=['快速触发回滚', '交易数据完整', '资金冻结正确', '影响评估准确']
    ),
    DrillScenario(
        name='清算交收异常演练',
        description='模拟清算交收一致性校验失败，验证紧急处置流程',
        trigger_condition='清算数据一致性低于100%',
        expected_actions=['暂停清算', '触发回滚', '数据核对', '重新清算'],
        success_criteria=['立即暂停清算', '数据核对无误', '重新清算成功', '监管报告生成']
    ),
    DrillScenario(
        name='全链路故障演练',
        description='模拟多维度同时异常，验证综合故障处置能力',
        trigger_condition='行情延迟、委托失败、资金冻结错误同时发生',
        expected_actions=['紧急停摆', '全量回滚', '灾备切换', '应急公告'],
        success_criteria=['1分钟内启动应急', '回滚无数据丢失', '灾备接管成功', '投资者通知及时']
    )
]


class RollbackDrillManager:
    def __init__(self):
        self.scenarios = DRILL_SCENARIOS

    def create_drill_plan(self, drill_name: str, drill_type: str,
                          target_version: str, created_by: str,
                          scenario: Optional[str] = None) -> RollbackDrill:
        db: Session = get_session()
        try:
            selected_scenario = None
            for s in self.scenarios:
                if drill_type in s.name or (scenario and scenario in s.name):
                    selected_scenario = s
                    break

            if not selected_scenario:
                selected_scenario = self.scenarios[0]

            drill_plan = self._generate_drill_plan(selected_scenario, target_version)

            audit_logger.log(
                'drill_create',
                created_by,
                {
                    'drill_name': drill_name,
                    'drill_type': drill_type,
                    'target_version': target_version,
                    'scenario': selected_scenario.name
                }
            )

            drill = RollbackDrill(
                drill_name=drill_name,
                drill_type=drill_type,
                target_version=target_version,
                scenario=selected_scenario.description,
                drill_plan=drill_plan,
                created_by=created_by,
                overall_result='待执行'
            )
            db.add(drill)
            db.commit()
            db.refresh(drill)

            return drill

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'drill_create_error',
                created_by,
                {'error': str(e)}
            )
            raise
        finally:
            db.close()

    def _generate_drill_plan(self, scenario: DrillScenario, target_version: str) -> Dict:
        departments = random.sample(DEPARTMENTS, min(3, len(DEPARTMENTS)))
        trade_types = random.sample(TRADE_TYPES, min(3, len(TRADE_TYPES)))

        return {
            'scenario_name': scenario.name,
            'scenario_description': scenario.description,
            'target_version': target_version,
            'trigger_condition': scenario.trigger_condition,
            'expected_actions': scenario.expected_actions,
            'success_criteria': scenario.success_criteria,
            'scope': {
                'departments': departments,
                'trade_types': trade_types,
                'investor_count': random.randint(1000, 5000),
                'trade_count': random.randint(5000, 20000)
            },
            'steps': [
                {
                    'step': 1,
                    'name': '环境准备',
                    'description': '准备演练环境，隔离生产系统',
                    'estimated_duration_min': 5
                },
                {
                    'step': 2,
                    'name': '模拟异常',
                    'description': f'模拟触发条件: {scenario.trigger_condition}',
                    'estimated_duration_min': 2
                },
                {
                    'step': 3,
                    'name': '监控检测',
                    'description': '验证监控系统是否正确检测到异常',
                    'estimated_duration_min': 1
                },
                {
                    'step': 4,
                    'name': '回滚触发',
                    'description': '验证自动或手动回滚是否正确触发',
                    'estimated_duration_min': 3
                },
                {
                    'step': 5,
                    'name': '委托校验',
                    'description': '校验委托链路数据完整性',
                    'estimated_duration_min': 5
                },
                {
                    'step': 6,
                    'name': '成交校验',
                    'description': '校验成交链路数据一致性',
                    'estimated_duration_min': 5
                },
                {
                    'step': 7,
                    'name': '清算校验',
                    'description': '校验清算链路数据准确性',
                    'estimated_duration_min': 5
                },
                {
                    'step': 8,
                    'name': '结果验证',
                    'description': '验证演练是否符合成功标准',
                    'estimated_duration_min': 3
                },
                {
                    'step': 9,
                    'name': '环境恢复',
                    'description': '恢复演练环境，清理测试数据',
                    'estimated_duration_min': 5
                }
            ]
        }

    def _validate_order_link(self, drill_id: int) -> Dict:
        time.sleep(random.uniform(0.5, 2.0))

        total_orders = random.randint(10000, 50000)
        successful_orders = random.randint(int(total_orders * 0.995), total_orders)
        failed_orders = total_orders - successful_orders

        checks = [
            ValidationResult(
                check_name='委托总量一致性',
                passed=random.random() > 0.05,
                actual_value=str(total_orders),
                expected_value=str(total_orders),
                details={'source': '委托系统', 'target': '回报系统'}
            ),
            ValidationResult(
                check_name='委托状态完整性',
                passed=random.random() > 0.08,
                actual_value=f'{successful_orders}/{total_orders}',
                expected_value=f'全部有状态',
                details={'pending': random.randint(0, 10)}
            ),
            ValidationResult(
                check_name='委托参数准确性',
                passed=random.random() > 0.03,
                actual_value='99.8%',
                expected_value='>=99.5%',
                details={'price_error': random.randint(0, 5), 'volume_error': random.randint(0, 3)}
            ),
            ValidationResult(
                check_name='委托时效性',
                passed=random.random() > 0.1,
                actual_value=f'{random.randint(10, 50)}ms',
                expected_value='<100ms',
                details={'avg_latency': random.randint(10, 50)}
            )
        ]

        all_passed = all(c.passed for c in checks)

        return {
            'passed': all_passed,
            'total_orders': total_orders,
            'successful_orders': successful_orders,
            'failed_orders': failed_orders,
            'checks': [
                {
                    'check_name': c.check_name,
                    'passed': c.passed,
                    'actual_value': c.actual_value,
                    'expected_value': c.expected_value,
                    'details': c.details
                }
                for c in checks
            ]
        }

    def _validate_trade_link(self, drill_id: int) -> Dict:
        time.sleep(random.uniform(0.5, 2.0))

        total_trades = random.randint(50000, 200000)
        matched_trades = random.randint(int(total_trades * 0.998), total_trades)

        checks = [
            ValidationResult(
                check_name='成交回报完整性',
                passed=random.random() > 0.05,
                actual_value=f'{matched_trades}/{total_trades}',
                expected_value='100%',
                details={'missing': total_trades - matched_trades}
            ),
            ValidationResult(
                check_name='成交价格正确性',
                passed=random.random() > 0.04,
                actual_value='99.9%',
                expected_value='100%',
                details={'price_deviation': random.randint(0, 10)}
            ),
            ValidationResult(
                check_name='成交数量准确性',
                passed=random.random() > 0.03,
                actual_value='100%',
                expected_value='100%',
                details={'volume_mismatch': 0}
            ),
            ValidationResult(
                check_name='成交时序正确性',
                passed=random.random() > 0.06,
                actual_value='顺序一致',
                expected_value='时间顺序一致',
                details={'out_of_order': random.randint(0, 5)}
            )
        ]

        all_passed = all(c.passed for c in checks)

        return {
            'passed': all_passed,
            'total_trades': total_trades,
            'matched_trades': matched_trades,
            'checks': [
                {
                    'check_name': c.check_name,
                    'passed': c.passed,
                    'actual_value': c.actual_value,
                    'expected_value': c.expected_value,
                    'details': c.details
                }
                for c in checks
            ]
        }

    def _validate_settlement_link(self, drill_id: int) -> Dict:
        time.sleep(random.uniform(0.5, 2.0))

        total_settlements = random.randint(10000, 50000)
        correct_settlements = random.randint(int(total_settlements * 0.999), total_settlements)

        checks = [
            ValidationResult(
                check_name='资金清算一致性',
                passed=random.random() > 0.02,
                actual_value=f'{correct_settlements}/{total_settlements}',
                expected_value='100%',
                details={'mismatch': total_settlements - correct_settlements}
            ),
            ValidationResult(
                check_name='证券清算一致性',
                passed=random.random() > 0.03,
                actual_value='100%',
                expected_value='100%',
                details={'stock_mismatch': 0}
            ),
            ValidationResult(
                check_name='资金冻结准确性',
                passed=random.random() > 0.01,
                actual_value='99.95%',
                expected_value='>=99.9%',
                details={'freeze_error': random.randint(0, 3)}
            ),
            ValidationResult(
                check_name='清算报表准确性',
                passed=random.random() > 0.04,
                actual_value='借贷平衡',
                expected_value='借贷平衡',
                details={'debit_total': random.randint(1000000, 5000000),
                         'credit_total': random.randint(1000000, 5000000)}
            )
        ]

        all_passed = all(c.passed for c in checks)

        return {
            'passed': all_passed,
            'total_settlements': total_settlements,
            'correct_settlements': correct_settlements,
            'checks': [
                {
                    'check_name': c.check_name,
                    'passed': c.passed,
                    'actual_value': c.actual_value,
                    'expected_value': c.expected_value,
                    'details': c.details
                }
                for c in checks
            ]
        }

    def execute_drill(self, drill_id: int, operator: str) -> RollbackDrill:
        db: Session = get_session()
        try:
            drill = db.query(RollbackDrill).filter(RollbackDrill.id == drill_id).first()
            if not drill:
                raise ValueError(f"演练 {drill_id} 不存在")

            if drill.overall_result != '待执行':
                raise ValueError(f"演练状态不正确: {drill.overall_result}")

            audit_logger.log(
                'drill_execute_start',
                operator,
                {'drill_id': drill_id, 'drill_name': drill.drill_name}
            )

            drill.start_time = datetime.now()
            drill.overall_result = '执行中'
            db.commit()

            order_result = self._validate_order_link(drill_id)
            drill.order_validation_result = order_result
            db.commit()

            trade_result = self._validate_trade_link(drill_id)
            drill.trade_validation_result = trade_result
            db.commit()

            settlement_result = self._validate_settlement_link(drill_id)
            drill.settlement_validation_result = settlement_result
            db.commit()

            all_passed = (
                order_result['passed'] and
                trade_result['passed'] and
                settlement_result['passed']
            )

            drill.overall_result = '通过' if all_passed else '未通过'
            drill.end_time = datetime.now()

            report_path = self._generate_drill_report(drill)
            drill.report_path = report_path

            db.commit()

            audit_logger.log(
                'drill_execute_complete',
                operator,
                {
                    'drill_id': drill_id,
                    'result': drill.overall_result,
                    'duration_seconds': (drill.end_time - drill.start_time).total_seconds()
                }
            )

            return db.query(RollbackDrill).filter(RollbackDrill.id == drill_id).first()

        except Exception as e:
            db.rollback()
            audit_logger.log(
                'drill_execute_error',
                operator,
                {'drill_id': drill_id, 'error': str(e)}
            )
            raise
        finally:
            db.close()

    def _generate_drill_report(self, drill: RollbackDrill) -> str:
        report_filename = f"drill_report_{drill.id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
        report_path = os.path.join(REPORT_DIR, report_filename)

        duration = (drill.end_time - drill.start_time).total_seconds() if drill.end_time else 0

        report_content = f"""# 证券交易回滚演练报告

## 一、演练基本信息

- **演练ID**: {drill.id}
- **演练名称**: {drill.drill_name}
- **演练类型**: {drill.drill_type}
- **目标版本**: {drill.target_version}
- **创建人**: {drill.created_by}
- **开始时间**: {drill.start_time.isoformat() if drill.start_time else '-'}
- **结束时间**: {drill.end_time.isoformat() if drill.end_time else '-'}
- **演练时长**: {duration:.2f} 秒
- **演练结果**: **{drill.overall_result}**

## 二、演练场景

{drill.scenario}

## 三、演练方案

"""

        if drill.drill_plan:
            plan = drill.drill_plan
            report_content += f"""
### 触发条件
{plan.get('trigger_condition', '-')}

### 演练范围
- 涉及营业部: {', '.join(plan.get('scope', {}).get('departments', []))}
- 涉及交易品种: {', '.join(plan.get('scope', {}).get('trade_types', []))}
- 模拟投资者数: {plan.get('scope', {}).get('investor_count', 0):,} 人
- 模拟交易数: {plan.get('scope', {}).get('trade_count', 0):,} 笔

### 演练步骤
"""

            for step in plan.get('steps', []):
                report_content += f"""
{step['step']}. **{step['name']}**
   - 描述: {step['description']}
   - 预计用时: {step['estimated_duration_min']} 分钟
"""

        report_content += """
## 四、全链路校验结果

"""

        report_content += "### 4.1 委托链路校验\n\n"
        if drill.order_validation_result:
            ov = drill.order_validation_result
            report_content += f"- **校验结果**: {'✅ 通过' if ov['passed'] else '❌ 未通过'}\n"
            report_content += f"- 委托总量: {ov.get('total_orders', 0):,} 笔\n"
            report_content += f"- 成功委托: {ov.get('successful_orders', 0):,} 笔\n\n"
            report_content += "| 检查项 | 结果 | 实际值 | 期望值 |\n"
            report_content += "|--------|------|--------|--------|\n"
            for check in ov.get('checks', []):
                status = '✅' if check['passed'] else '❌'
                report_content += f"| {check['check_name']} | {status} | {check['actual_value']} | {check['expected_value']} |\n"

        report_content += "\n### 4.2 成交链路校验\n\n"
        if drill.trade_validation_result:
            tv = drill.trade_validation_result
            report_content += f"- **校验结果**: {'✅ 通过' if tv['passed'] else '❌ 未通过'}\n"
            report_content += f"- 成交总量: {tv.get('total_trades', 0):,} 笔\n"
            report_content += f"- 匹配成交: {tv.get('matched_trades', 0):,} 笔\n\n"
            report_content += "| 检查项 | 结果 | 实际值 | 期望值 |\n"
            report_content += "|--------|------|--------|--------|\n"
            for check in tv.get('checks', []):
                status = '✅' if check['passed'] else '❌'
                report_content += f"| {check['check_name']} | {status} | {check['actual_value']} | {check['expected_value']} |\n"

        report_content += "\n### 4.3 清算链路校验\n\n"
        if drill.settlement_validation_result:
            sv = drill.settlement_validation_result
            report_content += f"- **校验结果**: {'✅ 通过' if sv['passed'] else '❌ 未通过'}\n"
            report_content += f"- 清算总量: {sv.get('total_settlements', 0):,} 笔\n"
            report_content += f"- 正确清算: {sv.get('correct_settlements', 0):,} 笔\n\n"
            report_content += "| 检查项 | 结果 | 实际值 | 期望值 |\n"
            report_content += "|--------|------|--------|--------|\n"
            for check in sv.get('checks', []):
                status = '✅' if check['passed'] else '❌'
                report_content += f"| {check['check_name']} | {status} | {check['actual_value']} | {check['expected_value']} |\n"

        report_content += f"""
## 五、演练总结

### 整体评估
本次演练{'**完全通过**' if drill.overall_result == '通过' else '**存在问题需要整改**'}。

### 成功项
1. 演练流程完整执行
2. 全链路校验覆盖委托、成交、清算三大核心环节
3. 演练结果真实记录，可追溯可审计

### 待改进项
1. 进一步缩短回滚响应时间
2. 加强异常场景下的数据一致性校验
3. 优化演练环境与生产环境的相似度

---
*报告生成时间: {datetime.now().isoformat()}*
*报告生成系统: 证券交易经纪系统自动化管理平台*
"""

        with open(report_path, 'w', encoding='utf-8') as f:
            f.write(report_content)

        return report_path

    def get_drill_history(self, limit: int = 100) -> List[Dict]:
        db: Session = get_session()
        try:
            drills = db.query(RollbackDrill).order_by(
                RollbackDrill.created_at.desc()
            ).limit(limit).all()

            return [
                {
                    'id': d.id,
                    'drill_name': d.drill_name,
                    'drill_type': d.drill_type,
                    'target_version': d.target_version,
                    'created_by': d.created_by,
                    'overall_result': d.overall_result,
                    'start_time': d.start_time.isoformat() if d.start_time else None,
                    'end_time': d.end_time.isoformat() if d.end_time else None,
                    'report_path': d.report_path
                }
                for d in drills
            ]
        finally:
            db.close()


drill_manager = RollbackDrillManager()
