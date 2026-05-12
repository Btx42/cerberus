import logging
from datetime import datetime

from sqlalchemy import (
    BigInteger, Column, DateTime, Float, Integer, MetaData,
    String, Table, create_engine, delete, insert, select, text, update,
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
            Column("role", String, nullable=False, server_default="user"),
        )

        self.jobs = Table(
            "jobs", self.meta,
            Column("chatId", String, primary_key=True),
            Column("interval", BigInteger, nullable=False),
        )

        self.invite_codes = Table(
            "invite_codes", self.meta,
            Column("code", String, primary_key=True),
            Column("created_by", String, nullable=False),
            Column("used", Integer, nullable=False, server_default="0"),
            Column("expires_at", BigInteger, nullable=True),
        )

        self.meta.create_all(self.engine)
        self._migrate()

    def _migrate(self):
        with self.engine.connect() as conn:
            cols = [r[1] for r in conn.execute(text("PRAGMA table_info(users)")).fetchall()]
            if "role" not in cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'"))
                conn.commit()
            ic_cols = [r[1] for r in conn.execute(text("PRAGMA table_info(invite_codes)")).fetchall()]
            if ic_cols and "expires_at" not in ic_cols:
                conn.execute(text("ALTER TABLE invite_codes ADD COLUMN expires_at INTEGER"))
                conn.commit()

    # ---------- temperature ----------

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

    # ---------- jobs ----------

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

    # ---------- users ----------

    def addUser(self, chatId: str, name: str, role: str = "user"):
        with Session(self.engine) as session:
            session.execute(insert(self.users).values(chatId=chatId, name=name, role=role))
            session.commit()

    def getUser(self, chatId: str):
        with Session(self.engine) as session:
            return session.execute(
                select(self.users).where(self.users.c.chatId == chatId)
            ).first()

    def getAllUsers(self):
        with Session(self.engine) as session:
            return session.execute(select(self.users)).all()

    def removeUser(self, chatId: str):
        with Session(self.engine) as session:
            session.execute(delete(self.users).where(self.users.c.chatId == chatId))
            session.commit()

    def isOwner(self, chatId: str) -> bool:
        user = self.getUser(chatId)
        return user is not None and user.role == "owner"

    def getOwner(self):
        with Session(self.engine) as session:
            return session.execute(
                select(self.users).where(self.users.c.role == "owner")
            ).first()

    # ---------- invite codes ----------

    def addInviteCode(self, code: str, created_by: str, expires_at: int | None = None):
        with Session(self.engine) as session:
            session.execute(insert(self.invite_codes).values(
                code=code, created_by=created_by, used=0, expires_at=expires_at
            ))
            session.commit()

    def consumeInviteCode(self, code: str) -> bool:
        now = int(datetime.now().timestamp())
        with Session(self.engine) as session:
            row = session.execute(
                select(self.invite_codes).where(
                    (self.invite_codes.c.code == code) &
                    (self.invite_codes.c.used == 0) &
                    (
                        self.invite_codes.c.expires_at.is_(None) |
                        (self.invite_codes.c.expires_at > now)
                    )
                )
            ).first()
            if row is None:
                return False
            session.execute(
                update(self.invite_codes)
                .where(self.invite_codes.c.code == code)
                .values(used=1)
            )
            session.commit()
            return True
