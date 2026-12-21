import json
import os
from zipfile import ZipFile

from dotenv import load_dotenv
from sqlalchemy import (JSON, Column, ForeignKey, MetaData, String, Table,
                        create_engine, func, select)

load_dotenv()
url = os.getenv("DATABASE_URL", "sqlite:///twiggy.db")
if url.startswith(("postgres://", "postgresql://", "postgresql+asyncpg://")):
    url = "postgresql+psycopg://" + url.split("://", 1)[1]
engine = create_engine(url, pool_pre_ping=True)
schema = MetaData()
users = Table("users", schema, Column("id", String, primary_key=True),
              Column("email", String, unique=True), Column("password_hash", String),
              Column("profile", JSON, nullable=False))
restaurants = Table("restaurants", schema, Column("id", String, primary_key=True),
                    Column("city", String, index=True), Column("data", JSON))
dishes = Table("dishes", schema, Column("id", String, primary_key=True),
               Column("restaurant_id", ForeignKey("restaurants.id"), index=True),
               Column("data", JSON))


def initialize():
    schema.create_all(engine)
    with engine.begin() as db:
        counts = [db.scalar(select(func.count()).select_from(t)) for t in (restaurants, dishes)]
        if counts == [120, 3000]:
            return
        if counts != [0, 0]:
            raise RuntimeError("Incomplete catalogue. Check database before reseeding.")
        with ZipFile(os.getenv("TWIGGY_ZIP", "1797832421911-twiggy_genie_v1.zip")) as archive:
            for table, key, size in [(restaurants, "city", 120), (dishes, "restaurant_id", 3000)]:
                rows = json.loads(archive.read(f"twiggy_genie_v1/{table.name}.json"))
                if len(rows) != size:
                    raise ValueError(table.name)
                db.execute(table.insert(), [
                    {"id": row["id"], key: row[key], "data": row} for row in rows
                ])
