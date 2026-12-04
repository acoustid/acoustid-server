# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import datetime

SPONSOR_URL = "https://github.com/sponsors/acoustid"


def sponsor_banner_season(today: datetime.date) -> int | None:
    """The year of the December the sponsor banner is running for, or None
    outside of it. It runs from December 6 to January 6, both included."""
    if today.month == 12 and today.day >= 6:
        return today.year
    if today.month == 1 and today.day <= 6:
        return today.year - 1
    return None
