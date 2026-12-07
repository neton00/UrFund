# UrFund 실행과 운영 점검

이 버전은 확정 만기가 있는 펀드의 위험·만기 비교를 시연한다. 고객에게 실상품 가입을 권유하는 환경의 준법 검토와 데이터 공개 범위는 운영 주체와 확인한다. 기본 실행은 개발용 로컬 서버이고, 제출 시연에는 `src.fund_compare.demo_catalog`로 만든 가상 상품을 사용할 수 있다.

## 서버 설정과 데이터 범위

| 설정 | 용도 |
| --- | --- |
| `URFUND_ENV=production` | 운영 환경에서 공개 회원가입을 닫는다. 서비스는 HTTPS 쿠키와 지속 키를 확인한다. |
| `URFUND_SECRET_KEY`, `URFUND_HTTPS=1` | 운영 WSGI에 보관하는 세션 서명 키와 HTTPS 쿠키 설정이다. 키는 32자 이상 사용한다. |
| `URFUND_LOCAL_CATALOG`, `URFUND_MEMBERS_DB` | SQLite 카탈로그와 회원 DB 경로다. 카탈로그 연결은 읽기 전용이다. |
| `URFUND_CATALOG_URL` | 운영 주체가 발급한 읽기 전용 MariaDB 계정의 접속 URL이다. 로컬 카탈로그 설정보다 우선한다. |
| `URFUND_MEMBERS_URL` | MariaDB 회원 계정의 접속 URL이다. 설정하면 회원 정보, 인증 요청 제한, 로그인 세션, 관리자 패스키를 MariaDB에 저장한다. |
| `URFUND_DB_TLS_CA` | 운영 MariaDB 연결에서 신뢰할 CA 파일 경로다. 기본값은 시스템의 신뢰 저장소다. 운영 TCP 연결은 TLS와 서버 호스트 이름 검증을 사용한다. |
| `URFUND_PASSWORD_BLOCKLIST` | 서비스에서 차단할 비밀번호 목록을 담은 로컬 UTF-8 파일 경로다. 줄마다 한 항목을 쓰며, 기본 목록과 함께 적용한다. |
| `URFUND_ADMIN_PASSKEY_ORIGIN` | 관리자 패스키를 적용할 웹 서비스의 HTTPS origin이다. 예시는 `https://fund.example.org`다. 로컬 개발에서 `http://localhost:5000`으로 시험할 수 있다. |
| `URFUND_CATALOG_VERSION`, `URFUND_CATALOG_AS_OF` | 카탈로그 적재 버전과 상품 정보 기준일이다. 확인된 기준일을 사용한다. |

승인된 사용자에게 `uv run --locked flask --app src.fund_compare.web_app:create_app create-member`로 계정을 발급한다. 관리자 계정은 `create-admin`으로 발급한다. 회원 DB와 시크릿은 서버 쪽에 보관한다. DB 원본, SQL 덤프, 원문 예측 로그는 열람 범위와 이용 조건을 확인한 환경에 둔다. 외부 제출에는 가상 데이터와 집계 결과를 사용한다. [AI Hub 데이터 이용 안내](https://aihub.or.kr/aihubnews/faq/list.do)

### 기존 회원을 같은 MariaDB로 옮기기

1. `prog55`처럼 상품을 적재한 데이터베이스에서 `db/members.sql`을 실행한다. 이미 회원 테이블이 있는 환경에도 같은 SQL을 실행해 세션과 패스키 테이블을 추가한다. 회원 접속 계정에는 `urfund_members`의 조회·입력·수정 권한을, `urfund_auth_attempts`, `urfund_auth_sessions`, `urfund_admin_passkeys`에는 조회·입력·수정·삭제 권한을 부여한다. 카탈로그 계정은 `urfund_products` 조회에 사용한다. 운영 TCP 계정은 서버에서도 TLS를 요구하도록 설정한다.
2. 운영 서버에 `URFUND_MEMBERS_URL`과 `URFUND_CATALOG_URL`을 설정한다. 두 접속 URL에서 같은 MariaDB 호스트와 DB 이름을 사용할 수 있다. 이전 SQLite의 회원가입과 계정 변경을 잠시 중단하고 일관된 DB 백업을 만든다.
3. 승인된 배포 환경에서 `uv run --locked flask --app src.fund_compare.web_app:create_app import-members --source instance/members.sqlite3`를 실행한다. 이 명령은 아이디, 표시 이름, 해시, 권한, 활성 상태와 가입일을 유지한다. 동일한 회원은 건너뛰고, 충돌하면 해당 실행의 입력분을 롤백한다.
4. 기존 회원 로그인과 관리자 회원 조회를 확인하고 Flask를 운영한다. 회원 저장소를 바꾸면 기존 앱 로그인 세션과 추천 대화는 새로 시작한다. 원본 백업은 복구에 사용할 수 있다.

### 세션과 비밀번호

서버는 로그인별 세션 식별자의 해시를 저장한다. 로그인 후 최대 30분, 미사용 상태에서는 최대 15분 동안 유효하다. 로그아웃은 해당 세션을 폐기하고 비밀번호 변경과 계정 비활성화는 이전 세션을 무효화한다. 기존 Werkzeug 해시는 로그인에 성공할 때 Argon2id로 갱신한다. IP 제한과 계정별 요청 제한을 함께 적용한다.

### 관리자 패스키

`URFUND_ADMIN_PASSKEY_ORIGIN`을 설정한 Flask 서버에서 다음 명령으로 활성 관리자 한 명의 10분짜리 등록 코드를 발급한다.

```bash
uv run --locked flask --app src.fund_compare.web_app:create_app issue-admin-passkey-code --username ADMIN_ID
```

등록 코드는 승인된 관리자에게 보호된 채널로 전달한다. 관리자는 같은 웹 주소에서 비밀번호로 로그인한 뒤 **회원 관리**에서 코드를 입력하고 패스키를 등록한다. 이후 회원 목록 열람과 상태 변경에는 현재 웹 세션에서 최근 5분 이내에 확인된 패스키가 필요하다. 이 설정을 사용하는 서버의 관리자 작업은 웹에서 한다.

패스키를 분실한 경우 운영자가 관리자 신원을 확인한 뒤 `reset-admin-passkey --username ADMIN_ID`로 패스키와 기존 세션을 폐기하고 새 등록 코드를 발급한다. 최초 등록, 확인, 재설정, 회원 열람과 상태 변경 이벤트는 운영 로그에서 확인할 수 있다.

## 추천 API와 검증 기준

로그인한 사용자는 세션 쿠키와 `X-CSRFToken`을 사용해 `POST /api/recommend`에 JSON을 전송한다. `question`과 `product_type` 또는 `product_ids` 두 개를 보내면 된다. 성공 응답에는 요청 ID, 모델 버전, 카탈로그 버전과 `status`가 포함된다.

웹·iPhone 대화는 `POST /api/conversation`에 3,000자 이내의 `message`와 이전 응답에서 받은 `conversation_token`을 보낸다. 토큰은 현재 로그인 세션에 연결되고 확인된 조건을 담는다. 서버는 서명과 유효기간을 검증한다. 대화 화면은 메시지를 메모리에만 유지한다. 응답의 `followup` 상태에는 확인 질문, 선택 답변, 현재 비교 가능한 후보 수가 포함된다.

| 상태 | 앱 표시 |
| --- | --- |
| `ok` | 비교 후보, 선택 이유, 필수 조건, 설명 출처 |
| `single_match` / `tie` | 조건에 맞는 한 후보 또는 두 후보의 동률 |
| `no_match` | 필수 조건을 충족하는 확정 만기 상품 없음 |
| `needs_clarification` | 지원 범위나 우선조건을 확인하는 질문 |
| HTTP `400` / `401` / `503` | 입력 확인, 로그인 갱신 또는 서비스 재시도 |

공인된 서비스로 이관할 때에는 가상 데이터 회귀 테스트와 승인된 카탈로그의 연결 테스트를 실행한다. 필수 조건을 위반하는 후보가 한 건이라도 나오면 공개 추천을 보류한다. 추천을 보류해야 하는 질문에 상품을 반환하는 비율과 정상 질문을 과도하게 보류하는 비율을 함께 본다. 세션, 보안, 장애 검증과 Apple 기기 연결 검증을 배포 기록에 남긴다.

## 서비스 모니터링과 복구

운영 WSGI는 GPU 한 대당 모델을 올린 작업자 한 개를 기준으로 설정하고 HTTPS 프록시 뒤에 둔다. 앱은 모델을 한 번 불러오고 처리 중인 GPU 요청이 있으면 추가 요청에 `503`과 재시도 시간을 반환한다. 프록시에서 호출량과 요청 크기를 함께 제한한다. SQLite 로그인 제한은 애플리케이션이 관측하는 원격 주소를 사용하므로 프록시를 사용할 때는 신뢰할 프록시 범위와 클라이언트 주소 전달 방식을 배포 설정에서 검증한다.

추천 기록의 요청 ID, 모델 체크포인트 해시, 카탈로그 버전, 상태, 처리 시간을 수집한다. 비교 질문 원문과 회원 ID는 추천 운영 기록에 포함하지 않는다. 검증 실패·보류·503 증가 또는 필수 조건 위반 신고가 있으면 현재 버전의 추천 제공을 중지하고 마지막 검증 버전의 모델·카탈로그로 함께 복원한다. 회원 DB는 쓰기 중에도 일관된 SQLite 백업 절차로 보관하고 복구를 테스트한다.

GitHub Actions에서 Linux와 Apple Silicon용 잠금 의존성을 `uv audit --locked`로 감사한다. Dependabot은 uv와 GitHub Actions 의존성 업데이트를 주기적으로 제안한다.
