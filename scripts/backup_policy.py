"""Calendar retention selection, independent of storage and deletion."""
import datetime as dt
from zoneinfo import ZoneInfo

ZONE = ZoneInfo('America/Toronto')


def moment(run):
    return dt.datetime.strptime(run, '%Y%m%dT%H%M%SZ').replace(tzinfo=dt.timezone.utc).astimezone(ZONE)


def select(runs, daily=0, weekly=0, monthly=0, recent=0, protected=()):
    """Keep latest points in distinct populated calendar buckets, minimum two.

    Inputs must already be verified and owned by this automation. Empty periods
    never count toward the target, so an outage cannot expire the last good copy.
    """
    ordered = sorted(set(runs), reverse=True)
    dates = {r: moment(r) for r in ordered}
    keep = set(ordered[:max(2, recent)]) | set(protected)
    for count, bucket in [(daily, lambda d: d.date()),
                          (weekly, lambda d: d.isocalendar()[:2]),
                          (monthly, lambda d: (d.year, d.month))]:
        buckets = set()
        for run in ordered:
            key = bucket(dates[run])
            if key not in buckets:
                if len(buckets) >= count:
                    break
                keep.add(run)
                buckets.add(key)
    return sorted(set(ordered) - keep)
