# 금융상품 비교 설명 생성 모델

가상의 소비자 질문과 펀드 후보 정보를 입력으로 받아, 금융상품 선택 근거를 담은 한국어 설명을 생성한다. 학습 전 Qwen 모델과 LoRA 미세조정 모델에 같은 입력을 주고 상품 선택과 근거의 정확성을 비교한다.

## 제출 버전 실행

제출 모델은 기존 LoRA로 위험·만기 우선순위를 읽고, 추가 LoRA로 기간·등급 필수 조건을 JSON으로 추출한다. 규칙 검증으로 조건의 일치를 확인한 뒤 DB 후보에 필터를 적용한다. 모델은 조건을 통과한 상품의 비교 문장을 만들며, 문장 검증에 실패하면 DB 근거 문장을 제공한다. 지원 범위는 위험 또는 확정 만기 우선 비교, 그리고 명시된 만기 월수·위험등급의 정확히·이하·이상 조건이다.

가상 카탈로그로 시연할 때는 아래 명령을 사용한다. 제출 ZIP에는 `outputs/experiment_01/{grounded,constrained,catalog_search}/checkpoint/`에 들어갈 LoRA 가중치와 설정이 포함된다. Qwen 기반 모델과 토크나이저는 설정에 고정된 리비전에서 불러온다. 평가 집계는 ZIP 안의 `UrFund_산출결과.json`에서 확인할 수 있다.

```bash
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m src.fund_compare.demo_catalog
uv run --locked python -m src.fund_compare.recommend --db instance/fake_catalog.sqlite3 --product-type 채권형 \
  --question '만기 36개월 이내에서 위험이 낮은 쪽을 보고 싶어요.' \
  --question '만기를 정확히 30개월로 정했어요. 위험은 낮은 쪽을 보고 싶어요.'
URFUND_LOCAL_CATALOG=instance/fake_catalog.sqlite3 URFUND_CATALOG_VERSION=synthetic-v2 \
  uv run --locked flask --app src.fund_compare.web_app:create_app run --host 127.0.0.1 --port 5000
```

시연 데이터를 다른 경로에 만들려면 `demo_catalog --db 경로`를 사용한다. 카탈로그를 만든 뒤에는 아래 Xcode 설정을 따라 연결한다. 가입을 닫은 환경에서는 운영자가 [운영 문서](OPERATIONS.md)에 따라 회원을 발급한다.

### 대화로 펀드 추천 시연

기존 가상 카탈로그에 채권형만 있다면 `uv run --locked python -m src.fund_compare.demo_catalog --extend`로 주식형·재간접·단기금융 가상 상품을 추가한다. 상품 검색에서 `배당주`를 입력하면 가상 배당주 관련 상품 3건을 조회한다.

웹은 로그인 후 **AI 추천**에서 시작한다. iPhone 앱은 **펀드 비교** 탭에서 같은 흐름을 사용한다. 한 번에 3,000자까지 입력할 수 있고, 답변과 후보 수가 대화에 이어서 표시된다. 가상 카탈로그에서 “안정적으로 수익을 얻고 싶어요”라고 시작한 뒤 “2년 정도요”, “채권형”으로 답하면 비교 후보가 9건, 4건, 2건으로 줄어든다. 위험등급과 확정 만기로 후보를 비교하며, 수익률 보장이나 중도 환매 조건을 요청하면 적용 가능한 비교 기준을 다시 묻는다.

### 프롬프트에서 검색 주제 추출

국공채·인덱스·배당주 등 카탈로그에 있는 12개 주제를 검색 대상으로 삼는다. AI Hub 학습 질문에서 주제가 명시된 문장을 자동으로 골라 약한 정답을 붙이고, 카탈로그 용어와 로컬 Qwen의 한국어 표현으로 보강한다. 주제 LoRA는 프롬프트에서 검색 주제와 그 근거 구절을 추출한다. 주제를 추론한 경우 후보 수를 미리 보여주고 사용자가 확인하면 해당 주제의 상품명과 투자전략으로 후보를 좁힌다.

```bash
uv run --locked python -m src.fund_compare.theme_experiment --prepare --local-paraphrases
uv run --locked python -m src.fund_compare.train --epochs 2 \
  --train-file data/processed/theme_train.jsonl --dev-file data/processed/theme_dev.jsonl \
  --output outputs/experiment_01/catalog_search
uv run --locked python -m src.fund_compare.theme_experiment
```

서버는 `catalog_search/checkpoint`가 있으면 같은 Qwen에 검색 주제 LoRA를 추가로 불러온다. 자료에서 확인할 수 있는 위험등급과 만기가 비교 기준이며, 추론된 주제가 맞는지는 별도 평가에서 확인한다. 동의한 범위의 데이터만 로컬 학습에 사용한다.

승인된 AI Hub 데이터를 사용할 때는 아래의 전처리·조건 변경·DB 근거 학습 절차를 먼저 수행한다. 마지막 모델은 다음 명령으로 재현한다.

```bash
uv run --locked python -m src.fund_compare.catalog_db
uv run --locked python -m src.fund_compare.constrained_experiment --prepare
uv run --locked python -m src.fund_compare.train --epochs 2 \
  --train-file data/processed/contrast/constrained_train.jsonl \
  --dev-file data/processed/contrast/constrained_dev.jsonl --output outputs/experiment_01/constrained
uv run --locked python -m src.fund_compare.constrained_experiment
```

마지막 평가에는 저장소에 포함된 `tests/fixtures/prior_intent_cases.json`을 사용한다. 이 파일은 직접 작성한 질문과 판정으로 구성되어 있으며 카탈로그 상품이나 회원 레코드를 포함하지 않는다. 결과는 `outputs/experiment_01/constrained/evaluation/metrics.json`에 저장한다. 평가 범위는 비교 실험에 사용한 카탈로그와 질문으로 한정된다.

## 환경과 데이터

- Python 3.11과 uv를 사용한다. Linux 및 Windows의 NVIDIA 학습 환경에는 CUDA 13.0용 PyTorch가 설치된다. CUDA 13 지원 드라이버를 사용한다.
- AI Hub에서 증권 상품 비교 추천형 학습·검증 라벨과 증권 원천 상품 데이터를 받아 `aihub_data/` 아래에 압축을 푼다. [AI Hub 데이터셋](https://aihub.or.kr/aihubdata/data/view.do?aihubDataSe=data&currMenu=115&dataSetSn=71938&topMenu=100)
- 원본 JSON, 전처리 JSONL, 모델 가중치 및 생성 결과는 로컬에 보관한다. 제출이나 공개 범위는 AI Hub 이용 조건에 따른다.
- 첫 모델 실행 시 `Qwen/Qwen2.5-1.5B-Instruct` 가중치를 Hugging Face에서 받는다. [모델 카드](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct)

## 실행 순서

프로젝트 최상위 폴더에서 실행한다.

```bash
uv sync --locked
uv run --locked python -m src.fund_compare.prepare

# 학습, 어댑터 저장 및 불러오기를 소량의 데이터로 점검한다.
uv run --locked python -m src.fund_compare.train --limit 32
uv run --locked python -m src.fund_compare.generate \
  --adapter outputs/experiment_01/smoke/checkpoint

# 전체 학습과 최종 평가
uv run --locked python -m src.fund_compare.train
uv run --locked python -m src.fund_compare.evaluate
```

`configs/experiment.toml`에서 모델, 시드, 경로, 학습 설정을 관리한다. 평가의 `--limit 8`은 실행 점검용이며, 정식 지표에는 전체 평가 분할을 사용한다. `generate --row 3`으로 평가용 예시를 바꿀 수 있다.

## 데이터 준비와 평가

1. 라벨의 `product_names`와 원천 데이터의 `product_name`을 연결한다. Unicode와 공백을 정규화하고, 연결에 실패하거나 같은 이름의 상품 정보가 여러 건이면 이유를 집계한다.
2. 추천 상품과 같은 유형에서 비교 후보 두 개를 추가하고 고정 시드로 순서를 섞는다. 비교 후보는 공개 라벨에서 추천되지 않은 상품으로, 소비자에게 부적합하다는 판단이 담긴 라벨은 아니다.
3. 질문에 나타난 표현을 기준으로 위험등급, 원금보장, 유동성, 만기, 과세 중 근거 속성 최대 두 개를 골라 학습용 목표를 구성한다. 근거 값은 상품 카탈로그에서 가져온다. 자연어 설명은 이 값으로 만든 짧은 기준 문장이다. 비교에 참고할 수 있도록 후보마다 투자전략의 첫 160자를 제공한다.
4. AI Hub 학습 라벨 일부는 개발용으로 쓰고 공개 검증 라벨은 최종 평가에 사용한다. 두 분할의 원천 상품이 동일하므로 평가 범위는 같은 카탈로그 내 새 질문의 성능이다.

평가 파일에는 JSON 형식 준수율, AI Hub 추천 상품 기반 F1, 명시적으로 출력한 근거의 오류율, 기준 근거 속성 재현율을 기록한다. 근거를 전혀 출력하지 않은 모델의 오류율은 `null`로 기록한다. `explanation` 자유 문장의 사실성이나 상품 적합성은 별도로 사례를 검토해야 한다.

현재 카탈로그에서는 원금보장 유형과 유동성 조건이 각각 하나의 값으로만 나타난다. 같은 후보를 두고 질문 조건을 바꾸는 시연에는 서로 다른 위험등급이나 만기 유형을 가진 상품을 고른다.

## 고객 우선순위 비교 실험

```bash
uv run --locked python -m src.fund_compare.contrast
uv run --locked python -m src.fund_compare.train --epochs 1 --output outputs/experiment_01/baseline
uv run --locked python -m src.fund_compare.train --epochs 1 \
  --train-file data/processed/contrast/train.jsonl --output outputs/experiment_01/counterfactual
uv run --locked python -m src.fund_compare.compare_variants
```

두 LoRA 실험은 같은 설정에서 각 1,687건으로 1 epoch씩 학습한다. 조건 변경 버전은 그중 240건을 같은 후보에 위험 우선·만기 우선을 각각 묻는 120쌍으로 교체한다. 별도 평가에는 원래 학습·개발·평가 후보에서 상품명이 겹치지 않는 24쌍을 사용하며, 각 조건에 대해 표현을 바꾼 질문도 추가한다. 상품명이 다른 클래스가 유사 상품일 수 있고 일부 상품이 평가 쌍에서 반복된다.

조건 변경 쌍은 두 질문의 상품 선택과 위험·만기 근거가 모두 맞아야 성공이다. 조건을 구조화해 제공받은 규칙 기준선은 대조 문항 생성 규칙을 재사용하므로, 서비스가 고객 질문을 이해하는 능력은 이 기준선 점수에 포함되지 않는다. 생성 설명의 절충점은 사례를 직접 읽어 확인한다. 결과는 `outputs/experiment_01/comparison/`에 저장한다.

| 파일 | 내용 |
| --- | --- |
| `data/processed/data_summary.json` | 원천 상품 수, 연결 실패 사유, 분할별 예시 수 |
| `data/processed/{train,dev,test}.jsonl` | 준비된 질문, 후보 상품, 학습·평가 목표 |
| `outputs/experiment_01/checkpoint/` | 전체 학습 후 LoRA 어댑터 |
| `outputs/experiment_01/evaluation/metrics.json` | 학습 전후 비교 지표 |
| `outputs/experiment_01/evaluation/*_predictions.jsonl` | 케이스별 입력, 기준, 생성 결과, 채점 근거 |

### 대조 예시 비중 변경 실험

같은 기반 모델, 시드, 학습 1 epoch와 총 1,687행으로 비교한다. LoRA B에 있던 120개 비교 쌍을 반복 샘플링해 대조 예시 비중을 240행에서 844행으로 높인다. 같은 비교 쌍의 위험 우선·만기 우선 문항은 한 묶음으로 샘플링한다. 일반 평가 226문항과, 학습 상품명이 겹치지 않는 대조 평가 24쌍(표현 변경 포함 96문항)을 기존 실험과 동일하게 사용한다.

비중 변경 후 기본 대조 질문 48개에서 모두 상품 하나를 반환했지만, 24쌍 모두 우선조건을 바꿔도 같은 상품을 골랐다. 이 중 23쌍에서 두 번째 후보를 골랐다. 일반 문항의 상품 선택 F1은 LoRA B의 0.688에서 0.592로 하락했다. 결과는 `outputs/experiment_01/balanced/comparison/metrics.json`에 저장한다.

```bash
uv run --locked python -m src.fund_compare.contrast --balanced-only
uv run --locked python -m src.fund_compare.train --epochs 1 \
  --train-file data/processed/contrast/train_balanced.jsonl --output outputs/experiment_01/balanced
uv run --locked python -m src.fund_compare.compare_variants \
  --adapter outputs/experiment_01/balanced/checkpoint --batch-size 16
```

### DB 근거를 사용하는 비교 모델

LoRA에 위험·만기 우선 판별과 한국어 비교 문장 생성을 함께 학습시킨다. 사용자가 지정한 두 상품을 조회하거나 상품 유형에서 위험이 낮은 상품과 만기가 짧은 비교 상품을 찾는다. 코드는 확정 만기를 월로 환산하고 위험등급과 함께 비교해 우선조건에 맞는 상품을 고른다. 모델은 계산된 비교 방향을 받아 한 문장으로 설명한다. 검증을 통과한 생성 문장은 `verified_model`로 표시하며, 검증에 실패했을 때는 확인한 DB 값으로 만든 `catalog_template` 문장을 반환한다. 최장 만기 요청이나 특정 기간·등급 제한이 감지되면 지원하는 두 비교 기준 중 우선조건을 묻는다.

```bash
uv run --locked python -m src.fund_compare.grounded_experiment --prepare
uv run --locked python -m src.fund_compare.train --epochs 2 \
  --train-file data/processed/contrast/grounded_train.jsonl \
  --dev-file data/processed/contrast/grounded_dev.jsonl --output outputs/experiment_01/grounded
uv run --locked python -m src.fund_compare.grounded_experiment
uv run --locked python -m src.fund_compare.recommend --product-type 채권형 \
  --question '만기가 더 길어도 좋으니 손실 위험이 낮은 쪽을 보여 주세요.' \
  --question '조금 더 위험해도 되니 만기가 빠른 상품을 골라 주세요.'
```

위 명령은 기본 `instance/catalog.sqlite3`와 학습된 LoRA를 사용한다. 상품을 직접 지정할 때는 `--product-id ID1 ID2`를 사용한다. 상품 ID와 출처 ID, 위험등급, 만기는 응답의 `candidates`에 담긴다. 출력은 접근이 허용된 환경에서 시연한다.

| 동일한 DB 비교 파이프라인에서 측정한 항목 | 기본 Qwen | DB 근거 LoRA |
| --- | ---: | ---: |
| 상품 선택 일치 | 72/96 | 96/96 |
| 생성한 설명 중 JSON 형식 준수 | 0/72 | 96/96 |
| JSON 형식을 통과한 설명 중 DB 비교 방향 일치 | 산출 불가 | 96/96 |
| 두 기본 질문의 상품과 생성 설명이 모두 맞은 쌍 | 0/24 | 24/24 |
| 별도 우선조건 질의와 범위 점검 사례, 범위 검사 포함 | 26/30 | 30/30 |

대조 평가 96문항은 카탈로그에서 다시 조회한 24쌍과 고유 질문 표현 4개를 조합한다. 별도 질문 18개에서는 LoRA 단독으로 16개를 맞혔고, 범위 검사 후 18개를 맞혔다. 보완 후 경계 사례 12개를 추가 점검했다. 지표의 적용 범위는 확정 만기가 있는 두 상품의 위험·만기 비교다. 평가 집계는 `outputs/experiment_01/grounded/evaluation/metrics.json`, 상품명을 제거한 CLI 시연은 `outputs/experiment_01/grounded/demo.json`에 있다.

## 로컬 앱과 회원관리

```bash
uv sync --locked
uv run --locked python -m src.fund_compare.catalog_db
uv run --locked flask --app src.fund_compare.web_app:create_app create-admin
uv run --locked flask --app src.fund_compare.web_app:create_app run --host 127.0.0.1 --port 5000
```

브라우저에서 `http://127.0.0.1:5000`을 연다. 일반 회원은 회원가입 후 로그인하고, 내 계정에서 표시 이름과 비밀번호를 바꿀 수 있다. 관리자는 회원 목록을 보고 일반 회원을 활성화하거나 비활성화할 수 있다. `create-admin`은 관리자 아이디, 표시 이름, 비밀번호를 대화형으로 입력받는다.

로컬 기본 설정에서 회원 계정과 상품 카탈로그는 각각 `instance/members.sqlite3`, `instance/catalog.sqlite3`에 저장된다. 새 비밀번호는 15~128자로 입력하면 Argon2id 해시로 저장된다. 로그아웃하면 해당 로그인 세션이 서버에서 폐기된다. 배포 시 `URFUND_MEMBERS_URL`과 `URFUND_CATALOG_URL`로 같은 MariaDB에 연결할 수 있다. 회원 테이블 갱신, 운영 TLS와 관리자 패스키 설정은 [운영 문서](OPERATIONS.md)를 따른다.

허용된 MariaDB 상품 스냅샷이 있으면 `URFUND_CATALOG_URL`에 SQLAlchemy 접속 URL을 환경 변수로 설정해 상품 조회와 Python 비교 모델에 사용할 수 있다. 예시 형식은 `mysql+pymysql://USER:PASSWORD@HOST/prog55?charset=utf8mb4`이며, 스키마는 `db/schema.sql`에 있다. 상품 화면은 키워드·유형·위험등급을 기준으로 카탈로그를 조회한다.

## iPhone 앱

Mac에서 `ios/UrFund.xcodeproj`를 Xcode로 연다. iOS 17 이상 시뮬레이터용 Debug 빌드는 기본으로 Mac의 `http://localhost:5000`을 사용한다.

**iPhone 13 Pro에서 실행**

1. USB로 연결하고 iPhone의 잠금을 푼 뒤 Mac을 신뢰한다. iPhone의 **설정 → 개인정보 보호 및 보안 → 개발자 모드**를 켠다.
2. Xcode의 **Signing & Capabilities**에서 Apple 개발 팀을 선택한다. 기본 Bundle Identifier를 해당 팀에 등록할 수 없으면 고유한 값으로 바꾼다.
3. iPhone에서 접속할 수 있는 HTTPS API 주소를 Debug의 `URFUND_API_BASE_URL`에 설정한다. 개인 설정은 Git에 포함되지 않는 `ios/Config/Debug.local.xcconfig`에 아래 형식으로 둘 수 있다. `/$()/`는 Xcode 설정 파일에서 URL의 `//`를 표현하는 방식이다.

   ```xcconfig
   URFUND_API_BASE_URL[sdk=iphoneos*] = https:/$()/api.example.com
   ```

   로컬 개발 CA로 서버 인증서를 발급했다면 같은 파일의 `URFUND_DEVELOPMENT_CA[sdk=iphoneos*]`에 개발 CA의 공개 DER 인증서를 Base64로 인코딩해 설정한다. 실기기용 Debug 빌드는 지정된 HTTPS 서버에만 이 인증서를 사용한다.

4. Xcode에서 `UrFund` Scheme과 연결된 iPhone 13 Pro를 선택하고 `⌘R`을 누른다. 처음 연결할 때 로컬 네트워크 권한을 묻는 화면이 뜨면 허용하고, 필요하면 로그인 화면의 **서버 연결 다시 시도**를 누른다.

Intel Mac에서는 잠금 파일의 macOS용 PyTorch를 설치할 수 없다. 모델을 사용하는 시연은 Ubuntu에서 가상 카탈로그로 Flask를 실행하고, 그 서버의 HTTPS 주소를 iPhone 빌드에 설정한다.

SwiftUI 앱은 Flask의 `/api/session`, `/api/register`, `/api/login`, `/api/logout`, `/api/account`, `/api/funds`, `/api/conversation`, `/api/admin/members`를 사용한다. 펀드 비교 탭에서 이전 답변, 적용한 조건, 후보 수, 생성 설명과 자료 출처를 확인할 수 있다. 회원관리는 웹 화면과 같은 계정 DB에서 처리하며 로그인 세션은 각각 유지한다. iPhone 앱의 실제 빌드와 배포는 Apple 개발 환경에서 검증한다.
