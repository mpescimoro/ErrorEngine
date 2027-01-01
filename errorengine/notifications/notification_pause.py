"""
The pause of the notifications, for planned work. The checks go on, but nothing is sent: no notifications of the errors
found, no reminders, no alerts about the sources. When the pause ends, what is still open goes out.
"""
from datetime import timedelta

from errorengine.models import db, ErrorRecord, NotificationPause
from errorengine.utils import get_utc_now

# The longest pause: the planned work of a long weekend
MAX_PAUSE_MINUTES = 3 * 24 * 60


def held():
    """The errors held by the pause: still open, and not sent."""
    return ErrorRecord.query.filter(ErrorRecord.resolved_at.is_(None), ErrorRecord.notify_pending.is_(True),
                                    ErrorRecord.held_until.isnot(None))


def paused_until():
    """The end of the pause (UTC), None when the notifications are not paused."""
    pause = db.session.get(NotificationPause, 1)
    return pause.until if pause and pause.until > get_utc_now() else None


def pause_notifications(minutes: int):
    """Pauses the notifications for this many minutes from now, even when they are already paused."""
    pause = db.session.get(NotificationPause, 1) or NotificationPause(id=1)
    pause.until = get_utc_now() + timedelta(minutes=minutes)
    db.session.add(pause)
    # What is already held waits for the new end, even when it comes sooner than the old one
    held().update({ErrorRecord.held_until: pause.until, ErrorRecord.notify_retry_at: pause.until})
    db.session.commit()


def resume_notifications():
    """Ends the pause now: what it held goes out at the next round of the scheduler."""
    now = get_utc_now()
    pause = db.session.get(NotificationPause, 1)
    if pause and pause.until > now:
        pause.until = now
    held().update({ErrorRecord.notify_retry_at: now})
    db.session.commit()
