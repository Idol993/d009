import sys
import io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8')

import os
import time
import uuid
import json
from datetime import datetime

from models import init_db, get_session, ReleaseRequest, ReleaseStatus, AuditLog, MonitorRecord, GrayReleaseStep
from config import RISK_LEVELS, DEPARTMENTS, TRADE_TYPES
from audit_log import audit_logger
from pre_check import pre_checker
from approval import approval_manager
from gray_release import gray_release_manager
from monitor import monitor, MonitorAlert, MonitorData
from rollback import rollback_manager
from reports import report_generator


TEST_RESULTS = []


def record_test(name, passed, message):
    TEST_RESULTS.append({'name': name, 'passed': passed, 'message': message})
    status = 'PASS' if passed else 'FAIL'
    print(f"[{status}] {name}")
    if not passed:
        print(f"       错误: {message}")


def assert_equal(actual, expected, name):
    if actual == expected:
        record_test(name, True, f"{actual} == {expected}")
        return True
    else:
        record_test(name, False, f"期望 {expected}, 实际 {actual}")
        return False


def assert_true(condition, name, message=""):
    if condition:
        record_test(name, True, "ok")
        return True
    else:
        record_test(name, False, message or "条件不成立")
        return False


def main():
    print("=" * 70)
    print("证券交易自动化管理系统 - 集成测试（修复验证）")
    print("=" * 70)

    init_db()
    print("\n[SETUP] 数据库重新初始化完成\n")

    pre_checker.set_force_pass_all(True)
    gray_release_manager.clear_mock_config()
    gray_release_manager.set_force_all_success(None)
    rollback_manager.set_force_restore_success(True)

    # === 场景1: 风险级别稳定传参 - 交易时间紧急修复 ===
    print("-" * 70)
    print("场景1: 风险级别传参验证（交易时间紧急修复）")
    print("-" * 70)

    db = get_session()
    version = f"v2.1.{int(time.time()) % 10000}"
    try:
        rel1 = ReleaseRequest(
            request_id=str(uuid.uuid4()).replace('-', '')[:32],
            version=version,
            previous_version='v1.0.0',
            title='普通功能更新',
            description='不包含清算关键字',
            risk_level=RISK_LEVELS['TRADING_HOUR_URGENT']['name'],
            submitter='tester',
            departments=DEPARTMENTS[:6],
            trade_types=TRADE_TYPES[:3]
        )
        db.add(rel1)
        db.commit()
        db.refresh(rel1)
        rel1_id = rel1.id
    finally:
        db.close()

    # 前置检查
    ok1, results1 = pre_checker.run_pre_checks(rel1_id, 'tester')
    assert_true(ok1, "1.1 交易时间紧急修复-前置检查通过")

    # 创建审批流程
    risk1, steps1 = approval_manager.create_approval_flow(rel1_id, 'tester')
    assert_equal(risk1, RISK_LEVELS['TRADING_HOUR_URGENT']['name'], "1.2 风险级别稳定为交易时间紧急修复（未被标题覆盖）")
    assert_equal(len(steps1), 4, "1.3 交易时间紧急修复应有4个审批人")
    roles1 = [s.role for s in steps1]
    expected_roles1 = ['交易总监', '清算总监', '运维总监', '合规总监']
    assert_equal(roles1, expected_roles1, "1.4 审批人角色正确（交易/清算/运维/合规）")
    print(f"      审批人: {roles1}")

    # === 场景2: 风险级别 - 清算故障处置（含总经理） ===
    print("\n" + "-" * 70)
    print("场景2: 风险级别传参验证（清算故障处置）")
    print("-" * 70)

    db = get_session()
    try:
        rel2 = ReleaseRequest(
            request_id=str(uuid.uuid4()).replace('-', '')[:32],
            version=f"v2.2.{int(time.time()) % 10000}",
            previous_version='v1.0.0',
            title='普通功能更新',
            description='无特殊关键词',
            risk_level=RISK_LEVELS['SETTLEMENT_FAILURE']['name'],
            submitter='tester',
            departments=DEPARTMENTS[:6],
            trade_types=TRADE_TYPES[:3]
        )
        db.add(rel2)
        db.commit()
        db.refresh(rel2)
        rel2_id = rel2.id
    finally:
        db.close()

    ok2, _ = pre_checker.run_pre_checks(rel2_id, 'tester')
    assert_true(ok2, "2.1 清算故障处置-前置检查通过")

    risk2, steps2 = approval_manager.create_approval_flow(rel2_id, 'tester')
    assert_equal(risk2, RISK_LEVELS['SETTLEMENT_FAILURE']['name'], "2.2 风险级别稳定为清算故障处置")
    assert_equal(len(steps2), 5, "2.3 清算故障处置应有5个审批人（含总经理）")
    roles2 = [s.role for s in steps2]
    expected_roles2 = ['交易总监', '清算总监', '运维总监', '合规总监', '总经理']
    assert_equal(roles2, expected_roles2, "2.4 清算审批人包含总经理")
    print(f"      审批人: {roles2}")

    # === 场景3: 非交易时间上线（3个审批人） ===
    print("\n" + "-" * 70)
    print("场景3: 风险级别传参验证（非交易时间上线）")
    print("-" * 70)

    db = get_session()
    try:
        rel3 = ReleaseRequest(
            request_id=str(uuid.uuid4()).replace('-', '')[:32],
            version=f"v2.3.{int(time.time()) % 10000}",
            previous_version='v1.0.0',
            title='清算结算相关更新',
            description='虽然标题有清算，但创建时选了非交易时间',
            risk_level=RISK_LEVELS['NON_TRADING_HOUR']['name'],
            submitter='tester',
            departments=DEPARTMENTS[:6],
            trade_types=TRADE_TYPES[:3]
        )
        db.add(rel3)
        db.commit()
        db.refresh(rel3)
        rel3_id = rel3.id
    finally:
        db.close()

    ok3, _ = pre_checker.run_pre_checks(rel3_id, 'tester')
    risk3, steps3 = approval_manager.create_approval_flow(rel3_id, 'tester')
    assert_equal(risk3, RISK_LEVELS['NON_TRADING_HOUR']['name'], "3.1 创建时选的非交易时间 不因标题有'清算'被覆盖")
    assert_equal(len(steps3), 3, "3.2 非交易时间上线只有3个审批人")

    # === 场景4: 灰度发布批次失败状态管理 ===
    print("\n" + "-" * 70)
    print("场景4: 灰度发布批次失败状态管理")
    print("-" * 70)

    # 先完成审批
    approval_manager.auto_complete_all_approvals(rel3_id, 'tester')
    # 确保全部成功通过
    gray_release_manager.set_force_all_success(None)
    gray_release_manager.clear_mock_config()
    # 设定第一步成功，第二步失败
    gray_release_manager.set_force_step_result(1, True)
    gray_release_manager.set_force_step_result(2, False)

    strat4, steps4 = gray_release_manager.create_gray_release_plan(rel3_id, 'tester')
    print(f"      发布策略: {strat4}, 共 {len(steps4)} 步")

    # 执行第1步（成功）
    r4_1 = gray_release_manager.execute_step(rel3_id, 1, 'tester')
    assert_true(r4_1['success'], "4.1 第1步发布成功")
    db = get_session()
    try:
        s1 = db.query(GrayReleaseStep).filter_by(release_id=rel3_id, step_number=1).first()
        assert_equal(s1.status, '已完成', "4.2 成功批次状态应为'已完成'")
    finally:
        db.close()

    # 执行第2步（失败）
    r4_2 = gray_release_manager.execute_step(rel3_id, 2, 'tester')
    assert_true(not r4_2.get('success'), "4.3 第2步发布失败（模拟）")
    assert_true(r4_2.get('release_failed'), "4.4 返回值中release_failed=True")

    db = get_session()
    try:
        s2 = db.query(GrayReleaseStep).filter_by(release_id=rel3_id, step_number=2).first()
        assert_equal(s2.status, '失败', "4.5 失败批次状态保持'失败'")
        assert_true(s2.failed_departments is not None and len(s2.failed_departments) > 0,
                    "4.6 失败步骤记录失败的营业部列表")

        # 第3步应该是"已取消"
        total = db.query(GrayReleaseStep).filter_by(release_id=rel3_id).count()
        if total >= 3:
            s3 = db.query(GrayReleaseStep).filter_by(release_id=rel3_id, step_number=3).first()
            if s3:
                assert_equal(s3.status, '已取消', "4.7 后续未执行批次被标记为'已取消'")

        release_obj = db.query(ReleaseRequest).filter_by(id=rel3_id).first()
        assert_equal(release_obj.status, ReleaseStatus.RELEASE_FAILED.value,
                     "4.8 整体发布状态应为'发布失败待处理'")
    finally:
        db.close()

    # === 场景5: 发布成功后回滚 + 自动重启监控 ===
    print("\n" + "-" * 70)
    print("场景5: 回滚后自动恢复上一版本 + 重启监控")
    print("-" * 70)

    gray_release_manager.clear_mock_config()
    gray_release_manager.set_force_all_success(True)

    # 新创建一个发布
    db = get_session()
    ver5 = f"v2.5.{int(time.time()) % 10000}"
    try:
        rel5 = ReleaseRequest(
            request_id=str(uuid.uuid4()).replace('-', '')[:32],
            version=ver5,
            previous_version='v1.0.0_stable',
            title='发布成功后测试回滚',
            description='',
            risk_level=RISK_LEVELS['NON_TRADING_HOUR']['name'],
            submitter='tester',
            departments=DEPARTMENTS[:4],
            trade_types=TRADE_TYPES[:2]
        )
        db.add(rel5)
        db.commit()
        db.refresh(rel5)
        rel5_id = rel5.id
    finally:
        db.close()

    pre_checker.run_pre_checks(rel5_id, 'tester')
    approval_manager.create_approval_flow(rel5_id, 'tester')
    approval_manager.auto_complete_all_approvals(rel5_id, 'tester')
    _, steps5 = gray_release_manager.create_gray_release_plan(rel5_id, 'tester')
    for i in range(1, len(steps5) + 1):
        res = gray_release_manager.execute_step(rel5_id, i, 'tester')
        print(f"      第{i}步: {'成功' if res['success'] else '失败'}")

    # 启动监控（手动调用start_monitoring）
    monitor.start_monitoring(rel5_id, 'tester')
    time.sleep(0.3)
    # 然后模拟异常触发回滚（先停止，避免与auto callback冲突）
    monitor.stop_monitoring(rel5_id, 'test')
    time.sleep(0.2)

    # 生成模拟异常数据
    mock_alert = MonitorAlert(
        metric='market_data_latency_ms', value=900.0, threshold=500.0,
        severity='high', message='行情延迟 900ms 超过阈值 500ms'
    )
    mock_data = MonitorData(
        market_data_latency_ms=900.0, order_failure_rate=0.9,
        trade_abnormal_rate=0.08, fund_freeze_error_rate=0.02,
        alerts=[mock_alert], is_normal=False
    )

    # 触发回滚
    rb = rollback_manager.trigger_rollback(rel5_id, mock_data, 'test')
    assert_equal(rb.rollback_status, '已完成', "5.1 回滚状态为'已完成'")
    assert_equal(rb.previous_version, 'v1.0.0_stable', "5.2 记录恢复的上一稳定版本")

    db = get_session()
    try:
        rel5 = db.query(ReleaseRequest).filter_by(id=rel5_id).first()
        assert_equal(rel5.current_running_version, 'v1.0.0_stable',
                     "5.3 ReleaseRequest.current_running_version记录已恢复版本")
        assert_equal(rel5.status, ReleaseStatus.MONITORING.value,
                     "5.4 回滚完成后发布状态自动变为'监控中'（因已自动重启监控）")
    finally:
        db.close()

    # 监控是否真的在运行
    time.sleep(0.5)
    monitor_status = monitor.get_current_status(rel5_id)
    assert_true(monitor_status is not None and monitor_status.get('monitoring'),
                "5.5 监控已自动重启并处于运行中状态")
    assert_true(monitor_status.get('latest_data') is not None,
                "5.6 监控已有新的数据采集")
    latest_time = monitor_status['latest_data']['monitor_time']
    print(f"      最新监控数据采集时间: {latest_time}")

    # 再等待1次采集间隔（极短间隔模拟采集一些monitor records）
    time.sleep(0.5)
    mon_history = monitor.get_monitor_history(rel5_id, limit=20)
    assert_true(len(mon_history) >= 1, "5.7 数据库中已记录回滚后的监控数据")
    print(f"      回滚后已累计监控记录: {len(mon_history)} 条")

    # 清理该监控
    monitor.stop_monitoring(rel5_id, 'test_cleanup')

    # === 场景6: 审计日志完整性校验（正常 + 被篡改） ===
    print("\n" + "-" * 70)
    print("场景6: 审计日志完整性校验")
    print("-" * 70)

    # 先验证现有日志完整性
    v_result1 = audit_logger.verify_integrity()
    total = v_result1['total_records']
    print(f"      当前审计日志总数: {total} 条")
    assert_true(v_result1['valid'], "6.1 未篡改的日志应通过校验")
    assert_equal(v_result1['chain_break_count'], 0, "6.2 未篡改时链断裂数应为0")
    assert_equal(v_result1['tampered_count'], 0, "6.3 未篡改时被篡改记录数应为0")
    print(f"      {v_result1['message']}")

    # 手动篡改某一条中间记录的details（改一条，测试校验是否只标记该条）
    db = get_session()
    tampered_id = None
    tampered_operation_id = None
    try:
        mid_log = db.query(AuditLog).order_by(AuditLog.id).offset(max(0, total // 2)).limit(1).first()
        assert_true(mid_log is not None, "6.4 存在可用于篡改测试的中间记录")
        if mid_log:
            tampered_id = mid_log.id
            tampered_operation_id = mid_log.operation_id
            print(f"      选中ID={tampered_id}进行篡改测试 operation_type={mid_log.operation_type}")
            # 注意：SQLAlchemy JSON列需要重新赋值整个字段才能检测到变更
            if isinstance(mid_log.details, dict):
                new_details = dict(mid_log.details)
                new_details['_tampered_field'] = 'MALICIOUS_CHANGE_VALUE_XYZ'
                mid_log.details = new_details
            else:
                mid_log.details = {"_tampered": True}
            # 再篡改一个更明显的字段：operation_type，让它完全对不上
            mid_log.operator = '__tampered_operator__'
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(mid_log, 'details')
            flag_modified(mid_log, 'operator')
            db.commit()
            # 关闭，重新打开session确认修改已持久化
            db.close()
            db = get_session()
            verify_log = db.query(AuditLog).filter(AuditLog.id == tampered_id).first()
            actual_details = verify_log.details if verify_log else None
            operator_after = verify_log.operator if verify_log else None
            print(f"      修改后验证: operator={operator_after}, details包含_tampered={isinstance(actual_details, dict) and '_tampered_field' in actual_details}")
    finally:
        db.close()

    # 再次验证
    v_result2 = audit_logger.verify_integrity()
    assert_true(not v_result2['valid'], "6.5 有记录被篡改后，校验应返回失败")
    invalid_ids = [r['id'] for r in v_result2['invalid_records']]
    assert_true(tampered_id in invalid_ids,
                "6.6 被篡改的记录ID出现在异常列表中")
    # 关键：链断裂应该只有这1条及其后续（不！我们修复的verify应该把链断裂和内容篡改区分，链断裂应该只影响被改的那条记录吗？不，内容被篡改后它的current_hash会变，所以下一条的previous_hash引用的是旧值，会导致下一条被标记链断裂）
    # 但我们的修复逻辑是：即使某条有错误，继续用这条记录的存储的current_hash作为下一条的expected，所以后续记录的链关系不会被误判
    # 但是内容篡改会导致改的记录自己的current_hash不正确，而下一条引用的是篡改前的哈希，所以下一条的previous_hash会不匹配
    # 这意味着链断裂会从被篡改的记录的下一条开始
    tampered_records = [r for r in v_result2['invalid_records'] if '篡改' in r['error'] or '签名无效' in r['error']]
    assert_true(len(tampered_records) >= 1,
                f"6.7 被篡改内容被识别出来（识别了{len(tampered_records)}条）")
    print(f"      异常记录 {len(v_result2['invalid_records'])} 条 (链断裂{v_result2['chain_break_count']}条, 内容/签名异常{v_result2['tampered_count']}条)")
    for r in v_result2['invalid_records']:
        print(f"      - ID={r['id']}: {r['error'][:50]}")

    # === 汇总 ===
    print("\n" + "=" * 70)
    passed_count = sum(1 for t in TEST_RESULTS if t['passed'])
    total_count = len(TEST_RESULTS)
    print(f"测试汇总: {passed_count}/{total_count} 通过")
    if passed_count == total_count:
        print("所有测试通过！")
    else:
        print("以下测试未通过:")
        for t in TEST_RESULTS:
            if not t['passed']:
                print(f"  - {t['name']}: {t['message']}")
    print("=" * 70)

    pre_checker.set_force_pass_all(False)
    gray_release_manager.clear_mock_config()

    return passed_count == total_count


if __name__ == '__main__':
    all_ok = main()
    sys.exit(0 if all_ok else 1)
