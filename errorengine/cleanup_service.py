"""
Deletes old records: run logs, email log and resolved errors. Every night, those older than the days in the settings;
from the Settings page, all of them.
"""
import logging
from datetime import timedelta

from flask import current_app

from errorengine.models import db, QueryLog, EmailLog, ErrorRecord
from errorengine.utils import counted, get_utc_now

logger = logging.getLogger(__name__)

# What is deleted: its name in the answer and in the log, its records, their date, and the setting with the days to
# keep. An error that is not resolved has no such date: it is never deleted
KINDS = (('query_logs_deleted', 'run logs', QueryLog, QueryLog.executed_at, 'LOG_RETENTION_DAYS'),
         ('email_logs_deleted', 'email logs', EmailLog, EmailLog.sent_at, 'EMAIL_LOG_RETENTION_DAYS'),
         ('resolved_errors_deleted', 'resolved errors', ErrorRecord, ErrorRecord.resolved_at,
          'RESOLVED_ERRORS_RETENTION_DAYS'))


class CleanupService:

    def run_full_cleanup(self):
        """Deletes what is older than its retention. A kind that fails does not stop the others."""
        for _, name, model, date, setting in KINDS:
            days = current_app.config[setting]
            old = model.query.filter(date < get_utc_now() - timedelta(days=days))
            try:
                count = old.delete(synchronize_session=False)
                db.session.commit()
                logger.info(f"Cleanup: {count} {name} older than {counted(days, 'day')} deleted")
            except Exception as e:
                db.session.rollback()
                logger.error(f"Cleanup of the {name}: {e}")

    def run_manual_cleanup(self) -> dict:
        """Deletes them all, whatever the retention, or nothing if one kind fails. The active errors stay."""
        results = {key: model.query.filter(date.isnot(None)).delete(synchronize_session=False)
                   for key, _, model, date, _ in KINDS}
        db.session.commit()
        logger.info(f"Manual cleanup: {counted(sum(results.values()), 'record')} deleted")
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
