from datetime import date, datetime
import re

TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def timestamp(value):
    if type(value) is not str or not TIMESTAMP.fullmatch(value):
        raise ValueError("invalid timestamp")
    return datetime.fromisoformat(value)


def calendar_date(value):
    if type(value) is not str or not DATE.fullmatch(value):
        raise ValueError("invalid date")
    return date.fromisoformat(value)
