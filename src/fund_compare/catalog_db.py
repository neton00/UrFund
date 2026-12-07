"""Catalog persistence for the local app and a compatible MariaDB schema."""

import argparse
import hashlib
import os
import re
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import Column, Index, Integer, MetaData, String, Table, Text, create_engine, func, or_, select

from .common import read_jsonl
from .prepare import normalize
from .security import remote_db_engine
from .theme_search import THEMES

metadata = MetaData()
FUND_TYPES = ("주식형", "채권형", "재간접", "단기금융", "파생형", "퇴직연금")
products = Table(
    "urfund_products", metadata,
    Column("product_id", String(64), primary_key=True),
    Column("product_name", String(255), nullable=False),
    Column("product_type", String(32), nullable=False),
    Column("risk_grade", Integer, nullable=False),
    Column("risk_grade_label", String(32), nullable=False),
    Column("maturity_type", String(64), nullable=False),
    Column("protected_type", String(32), nullable=False),
    Column("liquidity_conditions", String(64), nullable=False),
    Column("tax_type", String(32), nullable=False),
    Column("investment_strategy", Text, nullable=False),
    Column("source_dataset_id", Integer, nullable=False),
    Index("products_type_risk", "product_type", "risk_grade"),
)


def catalog_search_condition(query, *, use_theme_aliases=False):
    query = query.strip()
    if use_theme_aliases and query in THEMES:
        aliases = THEMES[query].terms
    else:
        aliases = ("배당주", "배당 주") if re.fullmatch(r"배당\s*주", query) else (query,)
    return or_(*(
        column.contains(term, autoescape=True)
        for term in aliases
        for column in (products.c.product_name, products.c.investment_strategy)
    ))


def open_catalog(local_path, *, require_tls=False, ca_file=None):
    remote_url = os.getenv("URFUND_CATALOG_URL")
    if remote_url:
        return remote_db_engine(remote_url, require_tls=require_tls, ca_file=ca_file)
    file_uri = quote(Path(local_path).resolve().as_posix(), safe="/:")
    return create_engine(f"sqlite:///file:{file_uri}?mode=ro&uri=true", pool_pre_ping=True)


def read_product_details(engine, product_ids):
    statement = select(
        products.c.product_id, products.c.product_name, products.c.product_type,
        products.c.risk_grade_label, products.c.maturity_type, products.c.investment_strategy,
        products.c.source_dataset_id,
    ).where(products.c.product_id.in_(product_ids))
    with engine.connect() as connection:
        rows = {row["product_id"]: row for row in connection.execute(statement).mappings()}
    return [rows[product_id] for product_id in product_ids if product_id in rows]


def catalog_product_id(name):
    return hashlib.sha256(normalize(name).encode()).hexdigest()


def prepare_records(input_path):
    records = []
    seen = set()
    for source in read_jsonl(input_path):
        identifier = catalog_product_id(source["product_name"])
        if identifier in seen:
            raise ValueError(f"Duplicate normalized product name: {source['product_name']}")
        seen.add(identifier)
        match = re.match(r"^([1-6])등급", source["risk_grade"])
        if not match:
            raise ValueError(f"Invalid risk grade for {source['product_name']}")
        records.append({
            **{key: source[key] for key in (
                "product_name", "product_type", "maturity_type", "protected_type",
                "liquidity_conditions", "tax_type", "investment_strategy",
            )},
            "product_id": identifier,
            "risk_grade": int(match[1]),
            "risk_grade_label": source["risk_grade"],
            "source_dataset_id": 71938,
        })
    if not records:
        raise ValueError("No product records found.")
    return records


def replace_local_catalog(input_path, local_path):
    records = prepare_records(input_path)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{local_path}")
    metadata.create_all(engine)
    try:
        with engine.begin() as connection:
            connection.execute(products.delete().where(products.c.source_dataset_id == 71938))
            connection.execute(products.insert(), records)
            count = connection.scalar(
                select(func.count()).select_from(products).where(products.c.source_dataset_id == 71938)
            )
            if count != len(records):
                raise RuntimeError(f"Expected {len(records)} rows, inserted {count}.")
            return count
    finally:
        engine.dispose()


def main():
    cli = argparse.ArgumentParser(description="Import the prepared AI Hub catalog into the local SQLite database.")
    cli.add_argument("--input", type=Path, default=Path("data/processed/catalog.jsonl"))
    cli.add_argument("--db", type=Path, default=Path("instance/catalog.sqlite3"))
    args = cli.parse_args()
    print(f"{replace_local_catalog(args.input, args.db):,}건 적재 완료 · {args.db}")


if __name__ == "__main__":
    main()
