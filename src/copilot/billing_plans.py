from enum import StrEnum


class Plan(StrEnum):
    FREE = "free"
    PRO = "pro"


SWIPES_PER_DAY = {Plan.FREE: 10, Plan.PRO: 100}
