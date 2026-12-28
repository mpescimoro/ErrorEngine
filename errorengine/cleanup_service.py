"""
Cleanup Service - Periodic cleanup of logs and resolved errors.
Applies the retention configured in config.py.
"""
import logging
from datetime import timedelta

from flask import current_app

from errorengine.models import db, QueryLog, EmailLog, ErrorRecord
from errorengine.utils import get_utc_now

logger = logging.getLogger(__name__)

# What is deleted: its name in the answer and in the log, its records, their date and the setting with its days.
# An error that is not resolved has no date there: it is never deleted
KINDS = (('query_logs_deleted', 'run logs', QueryLog, QueryLog.executed_at, 'LOG_RETENTION_DAYS'),
         ('email_logs_deleted', 'email logs', EmailLog, EmailLog.sent_at, 'EMAIL_LOG_RETENTION_DAYS'),
         ('resolved_errors_deleted', 'resolved errors', ErrorRecord, ErrorRecord.resolved_at,
          'RESOLVED_ERRORS_RETENTION_DAYS'))


class CleanupService:

    def run_full_cleanup(self) -> dict:
        """Deletes what is older than its retention, one kind apart from the others; returns the counts."""
        logger.info("Starting periodic database cleanup")
        return {key: self._delete_older(*kind) for key, *kind in KINDS}

    @staticmethod
    def _delete_older(name: str, model, date, setting: str) -> int:
        """Deletes the records older than the days of the setting; returns how many, 0 when it fails."""
        days = current_app.config[setting]
        try:
            count = model.query.filter(date < get_utc_now() - timedelta(days=days)).delete(synchronize_session=False)
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.error(f"Cleanup of the {name}: {e}")
            return 0
        if count:
            logger.info(f"Cleanup: deleted {count} {name} older than {days} days")
        return count

    def run_manual_cleanup(self) -> dict:
        """
        Deletes every run log, email log and resolved error, whatever the retention, or nothing when one fails.
        The active errors stay. Returns the counts.
        """
        logger.info("Starting full manual cleanup")
        try:
            results = {key: model.query.filter(date.isnot(None)).delete(synchronize_session=False)
                       for key, _, model, date, _ in KINDS}
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            logger.error(f"Manual cleanup error: {e}")
            raise
        logger.info(f"Manual cleanup done: {sum(results.values())} records deleted in total")
        return results

    def get_stats(self) -> dict:
        """How many records there are and how long they are kept, for the Settings page."""
        resolved_errors = ErrorRecord.query.filter(ErrorRecord.resolved_at.isnot(None)).count()
        return {
            'retention_config': {
                'log_retention_days': current_app.config['LOG_RETENTION_DAYS'],
                'email_log_retention_days': current_app.config['EMAIL_LOG_RETENTION_DAYS'],
                'resolved_errors_retention_days': current_app.config['RESOLVED_ERRORS_RETENTION_DAYS']
            },
            'counts': {
                'query_logs': QueryLog.query.count(),
                'email_logs': EmailLog.query.count(),
                'active_errors': ErrorRecord.query.count() - resolved_errors,
                'resolved_errors': resolved_errors
            }
        }


cleanup_service = CleanupService()
