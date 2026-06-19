import json
import hashlib
import hmac
import uuid
from datetime import datetime
from typing import Dict, Any, Optional

from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from config import AUDIT_LOG_KEY
from models import AuditLog, get_session


class AuditLogger:
    _instance = None
    _last_hash: Optional[str] = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init()
        return cls._instance

    def _init(self):
        self.cipher = Fernet(Fernet.generate_key())
        self._load_last_hash()

    def _load_last_hash(self):
        db: Session = get_session()
        try:
            last_log = db.query(AuditLog).order_by(AuditLog.id.desc()).first()
            if last_log:
                self._last_hash = last_log.current_hash
        finally:
            db.close()

    def _calculate_hash(self, operation_id: str, operation_type: str, operator: str,
                        operation_time: datetime, details: Dict[str, Any]) -> str:
        hash_content = f"{operation_id}|{operation_type}|{operator}|{operation_time.isoformat()}|{json.dumps(details, sort_keys=True)}"
        if self._last_hash:
            hash_content = f"{self._last_hash}|{hash_content}"
        return hashlib.sha256(hash_content.encode('utf-8')).hexdigest()

    def _sign(self, data: str) -> str:
        return hmac.new(AUDIT_LOG_KEY, data.encode('utf-8'), hashlib.sha256).hexdigest()

    def log(self, operation_type: str, operator: str, details: Dict[str, Any]) -> AuditLog:
        operation_id = str(uuid.uuid4())
        operation_time = datetime.now()

        current_hash = self._calculate_hash(
            operation_id, operation_type, operator, operation_time, details
        )
        signature = self._sign(current_hash)

        db: Session = get_session()
        try:
            audit_log = AuditLog(
                operation_id=operation_id,
                operation_type=operation_type,
                operator=operator,
                operation_time=operation_time,
                details=details,
                previous_hash=self._last_hash,
                current_hash=current_hash,
                signature=signature
            )
            db.add(audit_log)
            db.commit()
            db.refresh(audit_log)

            self._last_hash = current_hash
            self._write_to_json_file(audit_log)

            return audit_log
        except Exception as e:
            db.rollback()
            raise e
        finally:
            db.close()

    def _write_to_json_file(self, audit_log: AuditLog):
        from config import AUDIT_LOG_FILE
        log_entry = {
            'operation_id': audit_log.operation_id,
            'operation_type': audit_log.operation_type,
            'operator': audit_log.operator,
            'operation_time': audit_log.operation_time.isoformat(),
            'details': audit_log.details,
            'previous_hash': audit_log.previous_hash,
            'current_hash': audit_log.current_hash,
            'signature': audit_log.signature
        }

        try:
            with open(AUDIT_LOG_FILE, 'a', encoding='utf-8') as f:
                f.write(json.dumps(log_entry, ensure_ascii=False) + '\n')
        except Exception as e:
            print(f"写入审计日志文件失败: {e}")

    def verify_integrity(self) -> Dict[str, Any]:
        db: Session = get_session()
        try:
            logs = db.query(AuditLog).order_by(AuditLog.id).all()
            if not logs:
                return {'valid': True, 'message': '没有审计日志记录'}

            previous_hash = None
            invalid_records = []

            for idx, log in enumerate(logs):
                if log.previous_hash != previous_hash:
                    invalid_records.append({
                        'id': log.id,
                        'operation_id': log.operation_id,
                        'error': '前序哈希不匹配',
                        'expected': previous_hash,
                        'actual': log.previous_hash
                    })
                    continue

                recalculated_hash = self._calculate_hash(
                    log.operation_id,
                    log.operation_type,
                    log.operator,
                    log.operation_time,
                    log.details
                )

                if recalculated_hash != log.current_hash:
                    invalid_records.append({
                        'id': log.id,
                        'operation_id': log.operation_id,
                        'error': '当前哈希不匹配',
                        'expected': recalculated_hash,
                        'actual': log.current_hash
                    })
                    continue

                expected_signature = self._sign(log.current_hash)
                if expected_signature != log.signature:
                    invalid_records.append({
                        'id': log.id,
                        'operation_id': log.operation_id,
                        'error': '签名验证失败',
                        'expected': expected_signature,
                        'actual': log.signature
                    })
                    continue

                previous_hash = log.current_hash

            return {
                'valid': len(invalid_records) == 0,
                'total_records': len(logs),
                'invalid_records': invalid_records,
                'message': '审计日志完整性验证通过' if len(invalid_records) == 0 else f'发现 {len(invalid_records)} 条异常记录'
            }
        finally:
            db.close()

    def query_logs(self, operation_type: Optional[str] = None,
                   operator: Optional[str] = None,
                   start_time: Optional[datetime] = None,
                   end_time: Optional[datetime] = None,
                   limit: int = 100) -> list:
        db: Session = get_session()
        try:
            query = db.query(AuditLog)

            if operation_type:
                query = query.filter(AuditLog.operation_type == operation_type)
            if operator:
                query = query.filter(AuditLog.operator == operator)
            if start_time:
                query = query.filter(AuditLog.operation_time >= start_time)
            if end_time:
                query = query.filter(AuditLog.operation_time <= end_time)

            logs = query.order_by(AuditLog.operation_time.desc()).limit(limit).all()
            return [{
                'operation_id': log.operation_id,
                'operation_type': log.operation_type,
                'operator': log.operator,
                'operation_time': log.operation_time.isoformat(),
                'details': log.details
            } for log in logs]
        finally:
            db.close()


audit_logger = AuditLogger()
