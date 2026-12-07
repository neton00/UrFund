"""Build a fictional catalog for a demo without distributing AI Hub records."""

import argparse
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, select

from .catalog_db import catalog_product_id, metadata, products

DEMO_FUNDS = (
    ("가상 채권형 펀드 1", "채권형", 3, 18, "시연용 가상 채권 투자전략"),
    ("가상 채권형 펀드 2", "채권형", 4, 24, "시연용 가상 채권 투자전략"),
    ("가상 채권형 펀드 3", "채권형", 5, 36, "시연용 가상 채권 투자전략"),
    ("가상 채권형 펀드 4", "채권형", 6, 48, "시연용 가상 채권 투자전략"),
    ("가상 국내 배당주 인컴 펀드", "주식형", 3, 36, "가상 배당주 포트폴리오"),
    ("가상 배당주 분산 펀드", "주식형", 4, 24, "가상 국내 배당 주식 분산 투자"),
    ("가상 국내 성장주 펀드", "주식형", 2, 48, "가상 성장주 포트폴리오"),
    ("가상 글로벌 배당주 재간접 펀드", "재간접", 4, 36, "가상 배당주 펀드에 재간접 투자"),
    ("가상 단기자금 펀드", "단기금융", 5, 12, "가상 단기 금융상품 운용"),
)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=Path("instance/fake_catalog.sqlite3"))
    cli.add_argument("--extend", action="store_true", help="기존 가상 카탈로그에 빠진 가상 상품만 추가합니다.")
    args = cli.parse_args()
    existing_db = args.db.exists()
    if existing_db and not args.extend:
        cli.error(f"카탈로그 경로에 이미 파일이 있습니다. {args.db}")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{args.db}")
    try:
        if existing_db and not inspect(engine).has_table(products.name):
            cli.error("기존 가상 카탈로그 테이블을 찾지 못했습니다.")
        if not existing_db:
            metadata.create_all(engine)
        with engine.begin() as connection:
            if connection.scalar(select(func.count()).select_from(products).where(products.c.source_dataset_id != 0)):
                cli.error("실제 상품이 포함된 카탈로그에는 가상 데이터를 추가할 수 없습니다.")
            existing = set(connection.scalars(select(products.c.product_id)))
            for name, product_type, risk, term, strategy in DEMO_FUNDS:
                identifier = catalog_product_id(name)
                if identifier in existing:
                    continue
                connection.execute(products.insert(), {
                    "product_id": identifier, "product_name": name, "product_type": product_type,
                    "risk_grade": risk, "risk_grade_label": f"{risk}등급", "maturity_type": f"{term}개월",
                    "protected_type": "시연용 정보 없음", "liquidity_conditions": "시연용 정보 없음",
                    "tax_type": "시연용 정보 없음", "investment_strategy": strategy,
                    "source_dataset_id": 0,
                })
            count = connection.scalar(select(func.count()).select_from(products))
    finally:
        engine.dispose()
    print(f"가상 펀드 {count}건이 준비됐습니다. {args.db}")


if __name__ == "__main__":
    main()
