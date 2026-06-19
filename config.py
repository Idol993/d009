import os
from datetime import time
from typing import List, Dict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'data')
LOG_DIR = os.path.join(BASE_DIR, 'logs')
REPORT_DIR = os.path.join(BASE_DIR, 'reports')
BACKUP_DIR = os.path.join(BASE_DIR, 'backups')

for d in [DATA_DIR, LOG_DIR, REPORT_DIR, BACKUP_DIR]:
    os.makedirs(d, exist_ok=True)

DATABASE_URL = f"sqlite:///{os.path.join(DATA_DIR, 'trading_system.db')}"

MARKET_OPEN_TIME = time(9, 30)
MARKET_CLOSE_TIME = time(15, 0)
LUNCH_START = time(11, 30)
LUNCH_END = time(13, 0)

THRESHOLDS = {
    'market_data_real_time_rate': 99.9,
    'order_success_rate': 99.8,
    'settlement_consistency': 100.0,
    'dr_availability': 99.5,
    'market_data_latency_ms': 500,
    'order_failure_rate': 0.5,
    'trade_abnormal_rate': 0.1,
    'fund_freeze_error_rate': 0.05,
}

RISK_LEVELS = {
    'NON_TRADING_HOUR': {
        'name': '非交易时间上线',
        'approval_required': ['交易总监', '运维经理', '合规专员'],
        'gray_strategy': 'batch',
        'description': '非交易时段常规发布'
    },
    'TRADING_HOUR_URGENT': {
        'name': '交易时间紧急修复',
        'approval_required': ['交易总监', '清算总监', '运维总监', '合规总监'],
        'gray_strategy': 'fast',
        'description': '交易时段紧急故障修复'
    },
    'SETTLEMENT_FAILURE': {
        'name': '清算故障处置',
        'approval_required': ['交易总监', '清算总监', '运维总监', '合规总监', '总经理'],
        'gray_strategy': 'immediate',
        'description': '清算交收异常紧急处置'
    }
}

DEPARTMENTS: List[str] = [
    '北京金融街营业部', '上海陆家嘴营业部', '深圳福田营业部',
    '广州天河营业部', '杭州西湖营业部', '南京新街口营业部',
    '成都天府营业部', '武汉江汉营业部', '西安高新营业部',
    '天津滨海营业部', '重庆解放碑营业部', '苏州工业园营业部'
]

TRADE_TYPES: List[str] = ['股票', '债券', '基金', '权证', '期权', '期货']

STAKEHOLDERS: Dict[str, str] = {
    'trading_director': 'trading_director@securities.com',
    'operation_manager': 'operation_manager@securities.com',
    'compliance_officer': 'compliance_officer@securities.com',
    'settlement_director': 'settlement_director@securities.com',
    'customer_service': 'customer_service@securities.com',
    'general_manager': 'general_manager@securities.com'
}

APPROVERS: Dict[str, List[str]] = {
    'trading': ['交易总监', '交易副总监'],
    'settlement': ['清算总监', '清算经理'],
    'operation': ['运维总监', '运维经理'],
    'compliance': ['合规总监', '合规专员']
}

GRAY_STRATEGIES = {
    'batch': {
        'steps': [0.1, 0.25, 0.5, 0.75, 1.0],
        'interval_minutes': 10,
        'description': '五批渐进式发布'
    },
    'fast': {
        'steps': [0.2, 0.5, 1.0],
        'interval_minutes': 5,
        'description': '三批快速发布'
    },
    'immediate': {
        'steps': [1.0],
        'interval_minutes': 0,
        'description': '全量立即发布'
    }
}

MONITOR_INTERVAL_SECONDS = 30

AUDIT_LOG_FILE = os.path.join(LOG_DIR, 'audit_log.json')
AUDIT_LOG_KEY = b'securities_audit_key_2024_001'

ROLLBACK_REPORT_TEMPLATE = os.path.join(BASE_DIR, 'templates', 'rollback_report_template.md')
DRILL_REPORT_TEMPLATE = os.path.join(BASE_DIR, 'templates', 'drill_report_template.md')

WEEKLY_REPORT_SCHEDULE_DAY = 0
WEEKLY_REPORT_SCHEDULE_HOUR = 8
WEEKLY_REPORT_SCHEDULE_MINUTE = 0
