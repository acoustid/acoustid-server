import datetime
import random

from . import tables
from .models import Account, Application


def sample_lookup_stats(
    rnd: random.Random,
    application_id: int,
    start: datetime.datetime,
    max_hits: int,
    max_nohits: int,
) -> list[dict]:
    rows = []
    dt = start
    while dt < datetime.datetime.now():
        rows.append(
            {
                "date": dt.date(),
                "hour": dt.hour,
                "application_id": application_id,
                "count_nohits": rnd.randint(0, max_nohits),
                "count_hits": rnd.randint(0, max_hits),
            }
        )
        dt += datetime.timedelta(hours=1)
    return rows


def create_sample_data(session):
    rnd = random.Random(1)

    account_1234 = Account(id=1234, name="user1234", apikey="26ec5efff4a6")
    session.add(account_1234)
    account_1235 = Account(
        id=1235, name="lukz", mbuser="lukz", apikey="2112c535e9e6", is_admin=True
    )
    session.add(account_1235)

    application_1234 = Application(
        account=account_1234, name="Test App", version="1.0", apikey="617f98b2d7cc"
    )
    session.add(application_1234)
    application_1235 = Application(
        account=account_1235, name="Test App 2", version="0.2", apikey="c24d2e31d8db"
    )
    session.add(application_1235)
    session.flush()

    # stats_lookups is in the stats database, which the session's binds
    # route it to.
    rows = sample_lookup_stats(
        rnd, application_1234.id, datetime.datetime(2014, 1, 2), 10000, 1000
    )
    rows += sample_lookup_stats(
        rnd, application_1235.id, datetime.datetime(2015, 2, 3), 1000, 200
    )
    session.execute(tables.stats_lookups.insert(), rows)

    session.commit()
