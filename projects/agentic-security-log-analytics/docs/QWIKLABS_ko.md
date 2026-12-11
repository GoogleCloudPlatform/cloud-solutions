# BigQuery Conversational Analytics 기반 에이전틱 보안 로그 분석 랩

<!-- markdownlint-disable MD033 -->

## 개요

이 실습에서는 **BigQuery Conversational Analytics** 를 사용해 30일간의 과거
보안 텔레메트리를 자연어로 분석하고, **Cloud Logging** 에서 LQL(Logging
Query Language) 기반 실시간 **로그 기반 알림(Log-based Alerts)** 을 생성한
뒤, **Cloud Spanner** 로 구동되는 **Cloud Run** 이커머스 애플리케이션에
실시간 공격을 실행해 탐지 결과를 검증합니다.

현대 SOC(Security Operations Center) 팀은 웹 애플리케이션 로그, HTTP 요청
로그, 데이터베이스 **데이터 액세스 감사 로그(Data Access Audit Logs)** 를
교차 분석해야 합니다. 이 랩은 과거 위협 헌팅과 실시간 탐지 및 알림 검증을
Google Cloud 환경에서 통합하는 아키텍처를 보여줍니다.

| 구성 요소 | Google Cloud 서비스 | 랩 내 역할 |
| :--- | :--- | :--- |
| **쇼핑몰 및 시뮬레이터** | Cloud Run (`asla-web-app`) | UI 1 (`/shop`) 과 UI 2 (`/simulator`) 를 제공하며 `vuln` / `safe` 모드 전환 지원. |
| **운영 데이터베이스** | Cloud Spanner (`thelook-sec-db`) | `users`, `products`, `orders`, `order_items`, `alert_incidents` 저장 및 감사 로그 생성. |
| **과거 보안 로그** | BigQuery (`asla_security_logs`) | 30일간 약 50,000건의 상관 분석 로그와 `unified_security_telemetry` 뷰 제공. |
| **에이전틱 위협 헌팅** | BigQuery Conversational Analytics | 통합 뷰 기반 SOC 데이터 에이전트 (`asla-soc-analyst-*`) 로 자연어 위협 조사 수행. |
| **실시간 탐지 및 알림** | Cloud Logging, Cloud Monitoring, Pub/Sub | 실시간 로그를 `asla_live_logs` 로 라우팅하고 LQL 알림을 `asla-simulator-alerts-pubsub` 로 전송. |

## 학습 목표

이 실습을 완료하면 다음 작업을 수행할 수 있습니다:

- BigQuery Conversational Analytics 에서 자연어 질의로 30일간의 SQL 인젝션
  (SQLi), 계정 탈취(ATO), IDOR 공격 흔적을 탐지합니다.
- Cloud Logging Logs Explorer 에서 Cloud Spanner 데이터 액세스 감사 로그
  (`protoPayload.request.sql`, `protoPayload.status.code`) 를 확인합니다.
- LQL 쿼리로 실시간 로그 기반 알림 정책을 생성하고 Pub/Sub 알림 채널을
  연결합니다.
- Cloud Run 공격 시뮬레이터에서 실시간 공격을 실행하고 Cloud Monitoring 및
  UI 2 (`/simulator`) 에서 알림 인시던트를 검증합니다.
- 취약 모드 (`vuln`) 와 강화 모드 (`safe`) 의 방어 동작 차이를 비교합니다.

## 설정 및 요구 사항

<ql-infobox>
시크릿(Incognito) 브라우저 창에서 Qwiklabs 제어판이 제공하는 임시 학생
자격 증명으로 Google Cloud Console 에 로그인하세요.
</ql-infobox>

<ql-warningbox>
이 실습에서는 개인 Google Cloud 계정을 사용하지 마세요. 개인 계정을 사용하면
비용이 청구될 수 있으며 사전 프로비저닝된 랩 리소스에 접근할 수 없습니다.
</ql-warningbox>

### 사전 프로비저닝 출력 확인

**Start Lab** 을 클릭한 뒤 Qwiklabs **Student Visible Outputs** 패널에서
다음 값을 확인합니다:

| 출력 항목 | 값 |
| :--- | :--- |
| **Google Cloud Project ID** | <ql-variable key="project_0.startup_script.gcp_project_id" placeholder="YOUR_PROJECT_ID"></ql-variable> |
| **Google Cloud Region** | <ql-variable key="project_0.startup_script.gcp_region" placeholder="us-central1"></ql-variable> |
| **TheLook Shopping Mall URL (UI 1)** | <ql-variable key="project_0.startup_script.shopping_mall_url" placeholder="https://asla-web-app.../shop"></ql-variable> |
| **Red Team Attack Simulator URL (UI 2)** | <ql-variable key="project_0.startup_script.attack_simulator_url" placeholder="https://asla-web-app.../simulator"></ql-variable> |
| **Conversational Analytics Data Agent ID** | <ql-variable key="project_0.startup_script.data_agent_id" placeholder="asla-soc-analyst-..."></ql-variable> |

## Task 1. BigQuery Conversational Analytics 로 30일간 보안 로그 위협 헌팅

이 작업에서는 사전 적재된 30일 보안 데이터셋을 **BigQuery Studio** 의 자연어
대화 인터페이스로 분석해 3가지 공격 캠페인을 찾아냅니다.

### Step 1.1: SQL 인젝션(SQLi) 공격 조사

1.  Google Cloud Console **탐색 메뉴** 에서 **BigQuery** 를 선택합니다.
1.  왼쪽 메뉴에서 **Agents** > **Agent catalog** > **My agents** (이전
    콘솔 화면에서는 **Studio** > **Conversational Analytics**) 를 열고
    사전 구성된 **SOC Security Log Analyst Agent** (`asla-soc-analyst-*`) 를
    선택한 뒤 **Chat with agent** 를 클릭합니다. 에이전트가 아직 표시되지
    않으면 **New chat** 을 클릭하고
    `asla_security_logs.unified_security_telemetry` 뷰를 직접 선택합니다.
1.  다음 자연어 프롬프트를 입력합니다:

    ```text
    Show me all logs from the last 30 days where spanner_sql_text contains SQL injection patterns like UNION SELECT, OR '1'='1', INFORMATION_SCHEMA, or comment characters (--), or where spanner_status_code is 3 (INVALID_ARGUMENT). List client_ip, user_agent, spanner_sql_text, spanner_status_code, and rows_returned.
    ```

1.  생성된 SQL 과 결과를 검토합니다. 공격자 IP `45.155.205.109`
    (`sqlmap/1.8#stable`) 가 `spanner_status_code = 3` 구문 오류를 유발한 뒤
    `INFORMATION_SCHEMA.TABLES` 를 조회하고 7개 컬럼 `UNION ALL SELECT` 로
    `users` 테이블에서 250행을 추출했는지 확인합니다.

### Step 1.2: 인증 실패 및 계정 탈취(ATO) 조사

1.  동일한 Conversational Analytics 대화창에 다음 프롬프트를 입력합니다:

    ```text
    Find IP addresses and target_user_id accounts in the last 30 days with at least 15 failed logins (AUTH_FAILURE) followed by a successful login (AUTH_SUCCESS) and a sensitive profile change (SENSITIVE_PROFILE_CHANGE). Show client_ip, geo_country, target_user_id, failed_logins, successful_logins, and profile_changes.
    ```

1.  공격자 IP `185.220.101.42` (`NL`) 가 VIP 계정 `target_user_id = 3072` 를
    대상으로 38회 로그인 실패 후 로그인에 성공하고 민감한 프로필 변경을
    수행했는지 확인합니다.

### Step 1.3: 접근 제어 취약점 및 IDOR 조사

1.  수평적 권한 상승(IDOR)을 탐지하기 위해 다음 프롬프트를 입력합니다:

    ```text
    Which authenticated session_user_id accessed orders or PII records belonging to a different resource_owner_id (is_cross_account_access = true) in the past 30 days? Show session_user_id, client_ip, user_agent, total unauthorized requests, distinct victims scraped, and distinct orders scraped.
    ```

1.  인증된 사용자 `session_user_id = 1001` (`198.51.100.77`,
    `python-requests/2.32.0`) 이 42명의 다른 고객을 대상으로 54건의 주문과
    40건의 PII 레코드(총 94건)를 무단 조회했는지 확인합니다.

<!-- markdownlint-disable MD013 -->
<ql-multiple-choice-probe answerindex="1" optiontitles='["status_code = 0 (OK)", "status_code = 3 (INVALID_ARGUMENT)", "status_code = 7 (PERMISSION_DENIED)", "status_code = 14 (UNAVAILABLE)"]' shuffle stem="SQL 인젝션 따옴표 퍼징으로 Cloud Spanner SQL 구문 오류가 발생했을 때 데이터 액세스 감사 로그에 기록되는 gRPC 상태 코드는 무엇인가요?">
</ql-multiple-choice-probe>
<!-- markdownlint-enable MD013 -->

## Task 2. Cloud Logging 에서 LQL 실시간 로그 기반 알림 생성

과거 공격 패턴을 파악했으므로 **Cloud Logging** 에서 실시간 **로그 기반
알림** 2개를 구성하고 사전 프로비저닝된 Pub/Sub 알림 채널
**`asla-simulator-alerts-pubsub`** 를 연결합니다.

### Step 2.1: 웹 애플리케이션 ATO 및 IDOR 알림 생성

1.  **탐색 메뉴** 에서 **Logging** > **Logs Explorer** 를 선택합니다.
1.  쿼리 편집기에 다음 LQL 쿼리를 붙여넣습니다:

    ```lql
    resource.type="cloud_run_revision"
    resource.labels.service_name="asla-web-app"
    (
      jsonPayload.event_type="CREDENTIAL_STUFFING_DETECTED"
      OR jsonPayload.event_type="SENSITIVE_PROFILE_CHANGE"
      OR (
        jsonPayload.event_type=("ORDER_ACCESS" OR "PII_RECORD_ACCESS")
        AND jsonPayload.is_cross_account_access=true
      )
    )
    ```

1.  Logs Explorer 도구 모음에서 **Create alert** 를 클릭하고 다음 값을
    입력합니다:

    | 항목 | 값 |
    | :--- | :--- |
    | **Alert Policy Name** | `asla-webapp-ato-idor-alert` |
    | **Time between notifications** | `5 min` |
    | **Incident autoclose duration** | `30 min` |
    | **Notification Channels** | `asla-simulator-alerts-pubsub` |

1.  **Save** 를 클릭합니다.

### Step 2.2: Cloud Spanner SQL 인젝션 감사 로그 알림 생성

1.  Logs Explorer 쿼리 창을 비우고 다음 Cloud Spanner **데이터 액세스 감사
    로그** LQL 쿼리를 입력합니다:

    ```lql
    log_id("cloudaudit.googleapis.com/data_access")
    protoPayload.serviceName="spanner.googleapis.com"
    protoPayload.methodName=(
      "google.spanner.v1.Spanner.ExecuteSql"
      OR "google.spanner.v1.Spanner.ExecuteStreamingSql"
    )
    (
      protoPayload.request.sql =~ "(?i)(\\bUNION\\s+(ALL\\s+)?SELECT\\b|\\bOR\\s+['\"]?1['\"]?\\s*=\\s*['\"]?1|\\bINFORMATION_SCHEMA\\b|\\bSPANNER_SYS\\b|--|/\\*)"
      OR protoPayload.status.code = 3
    )
    ```

1.  **Create alert** 를 클릭하고 다음 값을 입력합니다:

    | 항목 | 값 |
    | :--- | :--- |
    | **Alert Policy Name** | `asla-spanner-sqli-audit-alert` |
    | **Time between notifications** | `5 min` |
    | **Incident autoclose duration** | `30 min` |
    | **Notification Channels** | `asla-simulator-alerts-pubsub` |

1.  **Save** 를 클릭합니다.

<!-- markdownlint-disable MD013 -->
<ql-multiple-choice-probe answerindex="2" optiontitles='["roles/viewer", "roles/logging.viewer", "roles/logging.privateLogViewer", "roles/spanner.databaseReader"]' shuffle stem="Logs Explorer 에서 Cloud Spanner 데이터 액세스 감사 로그(cloudaudit.googleapis.com/data_access)를 조회하기 위해 반드시 필요한 IAM 역할은 무엇인가요?">
</ql-multiple-choice-probe>
<!-- markdownlint-enable MD013 -->

## Task 3. 실시간 공격 시뮬레이션 실행 및 알림 검증

이 작업에서는 **UI 2 (`/simulator`)** 에서 실시간 공격을 발생시키고 Cloud
Logging, Cloud Monitoring, Pub/Sub 알림 피드에서 탐지 결과를 확인합니다.

1.  **Student Visible Outputs** 에서 **Red Team Attack Simulator URL
    (UI 2)** 를 엽니다.
1.  **Target Mode** 가 `vuln` 으로 설정되어 있는지 확인합니다.
1.  **Run Full Chain** 을 클릭해 SQLi, ATO, IDOR 공격을 순차적으로
    실행합니다 (또는 **SQL Injection Burst** / **Credential Stuffing & ATO**
    / **Broken Access Control & IDOR** 를 개별적으로 실행할 수 있습니다).
1.  **Live Outbound HTTP & Spanner SQL Report** 패널에서 SQLi 구문 오류
    (`HTTP 500`) 및 7개 컬럼 `UNION ALL` 추출 (`HTTP 200`), 25회 로그인 실패 후
    VIP `3072` 프로필 변경, 주문 `90120..90135` 및 PII `2048`/`3072` 열거
    결과를 확인합니다.
1.  **Cloud Logging** > **Logs Explorer** 에서 시간 범위를 **Last 15
    minutes** 로 변경하고 Task 2 의 두 LQL 쿼리가 실시간 로그를 탐지하는지
    확인합니다.
1.  **탐색 메뉴** 에서 **Monitoring** > **Alerting** > **Incidents** 로
    이동해 **`asla-webapp-ato-idor-alert`** 와
    **`asla-spanner-sqli-audit-alert`** 인시던트가 생성되었는지 확인합니다
    (알림 평가에 1~2분 소요될 수 있습니다).
1.  **UI 2 (`/simulator`)** 로 돌아와 **Pull Live Alerts** 를 클릭해 Pub/Sub
    알림이 Cloud Spanner 에 저장되어 화면에 표시되는지 검증합니다.

## Task 4. 강화 모드(Hardened Mode) 방어 검증

1.  **UI 2 (`/simulator`)** 상단 탐색 바의 **Reset Demo Data** 를 클릭해 VIP
    고객 `3072` 정보와 로그인 실패 카운터를 초기 상태로 복구합니다.
1.  **Target Mode: vuln** 버튼을 클릭해 **Target Mode: safe** 로 전환합니다.
1.  **Run Full Chain** 을 다시 실행하고 결과를 확인합니다:
    - **SQLi:** 파라미터 바인딩 (`@q`) 쿼리가 `users` 테이블 행 유출과 구문
      오류 없이 `HTTP 200` 을 반환합니다.
    - **ATO:** IP 당 로그인 속도 제한으로 5회 실패 이후 `HTTP 429` 가 반환되며,
      비인증 프로필 변경은 `HTTP 403` 으로 차단됩니다.
    - **IDOR:** 소유권 검증으로 타인 주문 및 PII 접근 시 `HTTP 403` 이
      반환됩니다.

<!-- markdownlint-disable MD013 -->
<ql-multiple-choice-probe answerindex="0" optiontitles='["Cloud Run 이 아웃바운드로 Pull 하여 Cloud Spanner 에 저장하는 Pub/Sub 알림 채널", "컨테이너 메모리에 저장하는 비인증 직접 웹훅", "Cloud Logging 수동 CSV 내보내기", "VPC Flow Logs 폴링"]' shuffle stem="이 랩에서 공개 Cloud Run 배포 환경과 IAP 보호 Cloud Run 환경 모두에서 동일하게 실시간 알림을 UI 2 (/simulator) 로 전달하기 위해 사용하는 아키텍처는 무엇인가요?">
</ql-multiple-choice-probe>
<!-- markdownlint-enable MD013 -->

## 축하합니다

**BigQuery Conversational Analytics** 로 30일간의 SQLi, ATO, IDOR 공격을
자연어로 분석하고, 애플리케이션 로그와 **Cloud Spanner 데이터 액세스 감사
로그** 대상 실시간 LQL 알림을 구축했으며, **Cloud Monitoring** 과 Pub/Sub
피드로 실시간 탐지 및 **강화 모드** 방어를 검증했습니다.
