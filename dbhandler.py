import logging
from datetime import datetime

from sqlalchemy import (
    BigInteger, Column, DateTime, Float, Integer, MetaData,
    String, Table, create_engine, delete, insert, select, update,
)
from sqlalchemy.orm import Session


class DbHandler:
    def __init__(self):
        logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
        self.engine = create_engine("sqlite:///labtemperatures.db", future=True)
        self.meta = MetaData()

        self.temperatures = Table(
            "temperatures", self.meta,
            Column("id", Integer, nullable=False),
            Column("temperature", Float, nullable=False),
            Column("unixTimestampSec", BigInteger, nullable=False),
            Column("datetime", DateTime, nullable=False),
        )

        self.users = Table(
            "users", self.meta,
            Column("chatId", String, primary_key=True),
            Column("name", String, nullable=False),
        )

        self.jobs = Table(
            "jobs", self.meta,
            Column("chatId", String, primary_key=True),
            Column("interval", BigInteger, nullable=False),
        )

        self.meta.create_all(self.engine)

    def addTemperatureValues(self, values: list[float]):
        now = datetime.now()
        with Session(self.engine) as session:
            for idx, temp in enumerate(values):
                session.execute(insert(self.temperatures).values(
                    id=idx,
                    temperature=temp,
                    unixTimestampSec=int(now.timestamp()),
                    datetime=now,
                ))
            session.commit()

    def getAllTemperatureValues(self, startTs: int, endTs: int = None) -> dict:
        if endTs is None:
            endTs = int(datetime.now().timestamp())
        result: dict[int, tuple[list, list]] = {}
        with Session(self.engine) as session:
            rows = session.execute(
                select(self.temperatures).where(
                    (self.temperatures.c.unixTimestampSec >= startTs)
                    & (self.temperatures.c.unixTimestampSec <= endTs)
                )
            ).all()
            for row in rows:
                if row.id not in result:
                    result[row.id] = ([], [])
                result[row.id][0].append(row.unixTimestampSec)
                result[row.id][1].append(row.temperature)
        return result

    def upsertJob(self, chatId: str, intervalSeconds: int) -> bool:
        with Session(self.engine) as session:
            existing = session.execute(
                select(self.jobs).where(self.jobs.c.chatId == chatId)
            ).scalar()
            if existing is not None:
                res = session.execute(
                    update(self.jobs).where(self.jobs.c.chatId == chatId)
                    .values(interval=intervalSeconds)
                )
            else:
                res = session.execute(
                    insert(self.jobs).values(chatId=chatId, interval=intervalSeconds)
                )
            session.commit()
        return res.rowcount > 0

    def getAllJobs(self) -> list[tuple[str, int]]:
        with Session(self.engine) as session:
            rows = session.execute(select(self.jobs)).all()
            return [(r.chatId, r.interval) for r in rows]

    def deleteJob(self, chatId: str):
        with Session(self.engine) as session:
            session.execute(delete(self.jobs).where(self.jobs.c.chatId == chatId))
            session.commit()
