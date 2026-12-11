/*
 * Copyright 2026 Google LLC
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

const LANG_KEY = 'asla_ui_lang';
const MODE_KEY = 'asla_security_mode';

const LQL_ALERT_1 = [
  'resource.type="cloud_run_revision"',
  'resource.labels.service_name="asla-web-app"',
  '(',
  '  jsonPayload.event_type="CREDENTIAL_STUFFING_DETECTED"',
  '  OR jsonPayload.event_type="SENSITIVE_PROFILE_CHANGE"',
  '  OR (',
  '    jsonPayload.event_type=("ORDER_ACCESS" OR "PII_RECORD_ACCESS")',
  '    AND jsonPayload.is_cross_account_access=true',
  '  )',
  ')',
].join('\n');

const LQL_ALERT_2 = [
  'log_id("cloudaudit.googleapis.com/data_access")',
  'protoPayload.serviceName="spanner.googleapis.com"',
  'protoPayload.methodName=(',
  '  "google.spanner.v1.Spanner.ExecuteSql"',
  '  OR "google.spanner.v1.Spanner.ExecuteStreamingSql"',
  ')',
  '(',
  '  protoPayload.request.sql =~ "(?i)(\\\\bUNION\\\\s+(ALL\\\\s+)?' +
    'SELECT\\\\b|\\\\bOR\\\\s+[\'\\"]?1[\'\\"]?\\\\s*=\\\\s*[\'\\"]?1|' +
    '\\\\bINFORMATION_SCHEMA\\\\b|\\\\bSPANNER_SYS\\\\b|--|/\\\\*)"',
  '  OR protoPayload.status.code = 3',
  ')',
].join('\n');

const I18N = {
  en: {
    headerTitle: 'Red Team Attack Simulator & Telemetry Console',
    headerSubtitle:
      'Trigger SQLi, ATO & IDOR Bursts and Verify Pub/Sub Alert Incidents',
    navShop: 'UI 1: Storefront (/shop)',
    navSim: 'UI 2: Attack Simulator (/simulator)',
    langBtn: '🌐 한국어 (KO)',
    resetBtn: 'Reset Demo Data',
    alertsTitle: 'Live Cloud Monitoring Alert Feed (Pub/Sub + Spanner)',
    alertsSubtitle:
      'Pulls incidents from the Cloud Monitoring Pub/Sub channel and ' +
      'persists them in Cloud Spanner across restarts.',
    pullBtn: 'Pull Live Alerts',
    sqliTitle: 'SQL Injection Burst',
    sqliDesc:
      'Quote fuzzing (status.code=3), boolean tautology, INFORMATION_SCHEMA ' +
      'recon, and 7-column UNION ALL dump.',
    sqliBtn: 'Launch SQLi Burst',
    atoTitle: 'Credential Stuffing & ATO',
    atoDesc:
      '25 rapid failed logins on VIP 3072 triggering ' +
      'CREDENTIAL_STUFFING_DETECTED, compromise, and DML profile update.',
    atoBtn: 'Launch ATO Burst',
    idorTitle: 'Broken Access Control & IDOR',
    idorDesc:
      'Authenticated shopper 1001 enumerates orders 90120..90135 and scrapes ' +
      'PII records for users 2048 and 3072.',
    idorBtn: 'Launch IDOR Burst',
    allTitle: 'Run Full Attack Chain',
    allDesc:
      'Dispatches SQLi, ATO, and IDOR bursts sequentially to populate Logs ' +
      'Explorer and fire both LQL alerts.',
    allBtn: 'Run Full Chain',
    outboundHeading: 'Live Outbound HTTP & Spanner SQL Report',
    telemetryHeading: 'Structured Security Telemetry Stream (stdout)',
    lqlHeading: 'Reference Cloud Logging LQL Rules (Scenario 2)',
    resetBadge: 'Confirm Demo Reset',
    resetConfirmTitle: 'Reset Cloud Spanner demo data and live telemetry?',
    resetDesc:
      'This restores Cloud Spanner tables, clears stored Pub/Sub alert ' +
      'incidents, resets in-memory rate-limit counters, and clears the live ' +
      'telemetry buffer.',
    resetCancel: 'Cancel',
    resetConfirm: 'Yes, Reset Demo Data',
    resetRunning: 'Resetting Demo State...',
  },
  ko: {
    headerTitle: '레드팀 공격 시뮬레이터 및 텔레메트리 콘솔',
    headerSubtitle: 'SQLi·ATO·IDOR 공격을 실행하고 Pub/Sub 알림을 검증합니다',
    navShop: 'UI 1: 쇼핑몰 (/shop)',
    navSim: 'UI 2: 공격 시뮬레이터 (/simulator)',
    langBtn: '🌐 English (EN)',
    resetBtn: '데모 데이터 초기화',
    alertsTitle: '실시간 Cloud Monitoring 알림 피드 (Pub/Sub + Spanner)',
    alertsSubtitle:
      'Cloud Monitoring Pub/Sub 채널에서 알림을 가져와 Spanner에 저장합니다.',
    pullBtn: '실시간 알림 가져오기',
    sqliTitle: 'SQL 인젝션 공격 시뮬레이션',
    sqliDesc:
      '따옴표 퍼징(status.code=3), 불리언 우회, INFORMATION_SCHEMA 정찰 및 ' +
      '7컬럼 UNION ALL 추출을 실행합니다.',
    sqliBtn: 'SQLi 공격 실행',
    atoTitle: '크리덴셜 스터핑 및 계정 탈취(ATO)',
    atoDesc:
      'VIP 3072 대상 25회 실패 로그인으로 CREDENTIAL_STUFFING_DETECTED 를 ' +
      '발생시키고 계정 탈취 후 프로필 DML을 실행합니다.',
    atoBtn: 'ATO 공격 실행',
    idorTitle: '접근 제어 취약점 및 IDOR 열거',
    idorDesc:
      '인증된 사용자 1001 세션으로 주문 90120..90135 및 타인(2048·3072) ' +
      'PII 레코드를 무단 조회합니다.',
    idorBtn: 'IDOR 공격 실행',
    allTitle: '전체 공격 체인 일괄 실행',
    allDesc:
      'SQLi, ATO, IDOR 버스트를 순차 실행해 Logs Explorer 와 두 LQL 알림을 ' +
      '한 번에 검증합니다.',
    allBtn: '전체 체인 실행',
    outboundHeading: '실시간 HTTP 요청 및 Spanner SQL 실행 결과',
    telemetryHeading: '구조화 보안 텔레메트리 스트림 (stdout)',
    lqlHeading: 'Cloud Logging LQL 알림 규칙 참조 (시나리오 2)',
    resetBadge: '데모 초기화 확인',
    resetConfirmTitle: 'Cloud Spanner 데모 데이터와 로그를 초기화할까요?',
    resetDesc:
      'Cloud Spanner 테이블을 복구하고 저장된 Pub/Sub 알림 인시던트, ' +
      '로그인 속도 제한 카운터 및 실시간 로그 버퍼를 초기화합니다.',
    resetCancel: '취소',
    resetConfirm: '예, 초기화합니다',
    resetRunning: '데모 상태 초기화 중...',
  },
};

const state = {
  lang: localStorage.getItem(LANG_KEY) === 'ko' ? 'ko' : 'en',
  mode: localStorage.getItem(MODE_KEY) === 'safe' ? 'safe' : 'vuln',
};

/**
 * Safely parses a fetch Response as JSON or returns a structured fallback.
 * @param {!Response} resp
 * @return {!Promise<!Object>}
 */
async function safeParseJson(resp) {
  const text = await resp.text();
  try {
    return JSON.parse(text);
  } catch {
    return {error: text.slice(0, 240) || `HTTP ${resp.status}`};
  }
}

/** Applies localized UI strings. */
function applyLanguage() {
  const t = I18N[state.lang] || I18N.en;
  const map = {
    'sim-header-title': t.headerTitle,
    'sim-header-subtitle': t.headerSubtitle,
    'nav-shop-link': t.navShop,
    'nav-sim-link': t.navSim,
    'lang-toggle-btn': t.langBtn,
    'reset-demo-btn': t.resetBtn,
    'alerts-banner-title': t.alertsTitle,
    'alerts-banner-subtitle': t.alertsSubtitle,
    'refresh-alerts-btn': t.pullBtn,
    'card-sqli-title': t.sqliTitle,
    'card-sqli-desc': t.sqliDesc,
    'btn-launch-sqli': t.sqliBtn,
    'card-ato-title': t.atoTitle,
    'card-ato-desc': t.atoDesc,
    'btn-launch-ato': t.atoBtn,
    'card-idor-title': t.idorTitle,
    'card-idor-desc': t.idorDesc,
    'btn-launch-idor': t.idorBtn,
    'card-all-title': t.allTitle,
    'card-all-desc': t.allDesc,
    'btn-launch-all': t.allBtn,
    'outbound-heading': t.outboundHeading,
    'telemetry-heading': t.telemetryHeading,
    'lql-heading': t.lqlHeading,
    'reset-confirm-badge': t.resetBadge,
    'reset-confirm-heading': t.resetConfirmTitle,
    'reset-confirm-desc': t.resetDesc,
    'reset-cancel-btn': t.resetCancel,
    'reset-confirm-btn': t.resetConfirm,
    'reset-progress-title': t.resetRunning,
  };
  Object.keys(map).forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.textContent = map[id];
    }
  });
}

/** Updates target mode button appearance. */
function renderModeToggle() {
  const btn = document.getElementById('sim-mode-toggle-btn');
  btn.textContent = `Target Mode: ${state.mode}`;
  btn.className = state.mode === 'vuln' ?
    'px-3 py-1.5 rounded-md bg-red-50 border border-red-200 text-red-800 ' +
    'text-xs font-semibold' :
    'px-3 py-1.5 rounded-md bg-emerald-50 border border-emerald-200 ' +
    'text-emerald-800 text-xs font-semibold';
}

/** Pulls Cloud Monitoring Pub/Sub incidents via /api/alerts/feed. */
async function refreshAlerts() {
  const container = document.getElementById('alerts-feed-list');
  const pullBtn = document.getElementById('refresh-alerts-btn');
  if (pullBtn) {
    pullBtn.disabled = true;
    pullBtn.classList.add('opacity-50', 'cursor-not-allowed');
  }

  try {
    const resp = await fetch('/api/alerts/feed');
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }
    const incidents = data.incidents || [];

    container.innerHTML = '';
    if (incidents.length === 0) {
      container.textContent =
        'No active Cloud Monitoring incidents pulled yet.';
      return;
    }

    incidents.forEach((inc) => {
      const row = document.createElement('div');
      row.className =
        'rounded-lg border border-red-200 bg-red-50 p-2.5 flex flex-wrap ' +
        'items-center justify-between gap-2';
      const title = document.createElement('p');
      title.className = 'font-semibold text-red-900';
      title.textContent =
        `[${String(inc.state || 'open').toUpperCase()}] ${inc.policy_name}`;
      const summary = document.createElement('p');
      summary.className = 'text-red-800 w-full';
      summary.textContent = inc.summary || inc.incident_id;
      row.appendChild(title);
      row.appendChild(summary);
      container.appendChild(row);
    });
  } catch (err) {
    container.innerHTML = '';
    const errRow = document.createElement('div');
    errRow.className =
      'rounded-lg border border-amber-200 bg-amber-50 p-2.5 text-amber-900';
    errRow.textContent =
      `Alert feed refresh failed: ${err.message || 'Network error'}`;
    container.appendChild(errRow);
  } finally {
    if (pullBtn) {
      pullBtn.disabled = false;
      pullBtn.classList.remove('opacity-50', 'cursor-not-allowed');
    }
  }
}

/** Fetches recent structured stdout telemetry from /api/telemetry/recent. */
async function refreshTelemetry() {
  const view = document.getElementById('telemetry-json-view');
  try {
    const resp = await fetch('/api/telemetry/recent?limit=30');
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }
    view.textContent = JSON.stringify(data.logs || [], null, 2);
  } catch (err) {
    view.textContent = JSON.stringify(
        {error: `Telemetry refresh failed: ${err.message || 'Network error'}`},
        null,
        2,
    );
  }
}

/**
 * Renders simulation results into #sim-output-panel.
 * @param {!Object} report
 */
function renderSimulationReport(report) {
  const panel = document.getElementById('sim-output-panel');
  panel.innerHTML = '';
  const groups = report.results || {};
  Object.keys(groups).forEach((groupName) => {
    const header = document.createElement('p');
    header.className =
      'text-xs font-bold uppercase tracking-wider text-slate-500 pt-1';
    header.textContent =
      `${groupName} (${report.dispatch_mode || 'http'}, mode=${report.mode})`;
    panel.appendChild(header);

    (groups[groupName] || []).forEach((step) => {
      const card = document.createElement('div');
      card.className =
        'rounded-lg border border-slate-200 p-2.5 bg-slate-50 space-y-1';
      const top = document.createElement('div');
      top.className = 'flex items-center justify-between gap-2';
      const label = document.createElement('span');
      label.className = 'font-semibold text-slate-800';
      label.textContent = step.label;
      const code = document.createElement('span');
      code.className = step.status_code >= 400 || step.status_code === 0 ?
        'px-1.5 py-0.5 rounded bg-red-100 text-red-800 font-mono' :
        'px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800 font-mono';
      code.textContent = `HTTP ${step.status_code}`;
      top.appendChild(label);
      top.appendChild(code);

      const sql = step.detail && step.detail.sql_executed;
      const rawStepMsg =
        step.error ||
        (typeof step.detail === 'string' ?
          step.detail :
          step.detail && (step.detail.error || step.detail.detail));
      card.appendChild(top);
      if (rawStepMsg) {
        const msg = document.createElement('p');
        msg.className = 'text-[11px] text-red-700 font-medium break-words';
        msg.textContent =
          typeof rawStepMsg === 'string' ?
            rawStepMsg :
            JSON.stringify(rawStepMsg);
        card.appendChild(msg);
      }
      if (sql) {
        const pre = document.createElement('pre');
        pre.className =
          'text-[11px] font-mono text-slate-700 overflow-x-auto bg-white ' +
          'p-1.5 rounded border border-slate-200';
        pre.textContent = sql;
        card.appendChild(pre);
      }
      panel.appendChild(card);
    });
  });
}

/**
 * Displays an error banner inside #sim-output-panel.
 * @param {string} message
 */
function renderSimulationError(message) {
  const panel = document.getElementById('sim-output-panel');
  panel.innerHTML = '';
  const card = document.createElement('div');
  card.className =
    'rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800';
  card.textContent = message;
  panel.appendChild(card);
}

/**
 * Launches a live attack scenario via POST /api/simulate/{scenario}.
 * @param {string} scenario
 */
async function launchScenario(scenario) {
  const badge = document.getElementById('sim-status-badge');
  const launchBtns = document.querySelectorAll('.sim-launch-btn');
  launchBtns.forEach((btn) => {
    btn.disabled = true;
    btn.classList.add('opacity-50', 'cursor-not-allowed');
  });
  badge.textContent = `Running ${scenario}...`;

  let succeeded = false;
  try {
    const resp = await fetch(`/api/simulate/${encodeURIComponent(scenario)}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Security-Mode': state.mode,
      },
      body: JSON.stringify({mode: state.mode}),
    });
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      badge.textContent = 'Failed';
      const errMsg =
        data.detail || data.error || `Simulation failed (HTTP ${resp.status})`;
      renderSimulationError(errMsg);
      return;
    }
    badge.textContent = `Completed (${scenario})`;
    renderSimulationReport(data);
    succeeded = true;
  } catch (err) {
    badge.textContent = 'Failed';
    renderSimulationError(
        `Simulation request error: ${err.message || 'Network error'}`,
    );
  } finally {
    launchBtns.forEach((btn) => {
      btn.disabled = false;
      btn.classList.remove('opacity-50', 'cursor-not-allowed');
    });
  }

  if (succeeded) {
    await refreshTelemetry();
    await refreshAlerts();
  }
}

/** Opens the reset confirmation modal. */
function openResetModal() {
  document.getElementById('reset-confirm-panel').classList.remove('hidden');
  document.getElementById('reset-running-panel').classList.add('hidden');
  document.getElementById('reset-progress-modal').classList.remove('hidden');
}

/** Runs POST /api/demo/reset and updates UI state cleanly. */
async function confirmReset() {
  const modal = document.getElementById('reset-progress-modal');
  const bar = document.getElementById('reset-progress-bar');
  const pct = document.getElementById('reset-progress-pct');
  const status = document.getElementById('reset-progress-status');

  document.getElementById('reset-confirm-panel').classList.add('hidden');
  document.getElementById('reset-running-panel').classList.remove('hidden');
  bar.style.width = '50%';
  pct.textContent = '50%';
  status.className = 'text-xs text-slate-600';
  status.textContent = 'Restoring Spanner tables and clearing alerts...';

  try {
    const resp = await fetch('/api/demo/reset', {method: 'POST'});
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }

    bar.style.width = '100%';
    pct.textContent = '100%';
    status.textContent = 'Demo state restored.';
    document.getElementById('sim-output-panel').innerHTML = '';

    await refreshTelemetry();
    await refreshAlerts();

    setTimeout(() => {
      modal.classList.add('hidden');
    }, 400);
  } catch (err) {
    bar.style.width = '100%';
    pct.textContent = 'ERR';
    status.className = 'text-xs text-red-700 font-medium';
    status.textContent = `Reset failed: ${err.message || 'Network error'}`;
    setTimeout(() => {
      modal.classList.add('hidden');
    }, 1800);
  }
}

/** Initializes the simulator view and binds event listeners. */
function initSimulator() {
  applyLanguage();
  renderModeToggle();
  document.getElementById('lql-alert-1').textContent = LQL_ALERT_1;
  document.getElementById('lql-alert-2').textContent = LQL_ALERT_2;

  const modeToggleBtn = document.getElementById('sim-mode-toggle-btn');
  modeToggleBtn.addEventListener('click', () => {
    state.mode = state.mode === 'vuln' ? 'safe' : 'vuln';
    localStorage.setItem(MODE_KEY, state.mode);
    renderModeToggle();
  });

  document.querySelectorAll('.sim-launch-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      launchScenario(btn.getAttribute('data-scenario'));
    });
  });

  const refreshAlertsBtn = document.getElementById('refresh-alerts-btn');
  refreshAlertsBtn.addEventListener('click', refreshAlerts);
  const refreshTelemetryBtn = document.getElementById('refresh-telemetry-btn');
  refreshTelemetryBtn.addEventListener('click', refreshTelemetry);

  document.getElementById('lang-toggle-btn').addEventListener('click', () => {
    state.lang = state.lang === 'en' ? 'ko' : 'en';
    localStorage.setItem(LANG_KEY, state.lang);
    applyLanguage();
  });
  document.getElementById('reset-demo-btn').addEventListener('click', () => {
    openResetModal();
  });
  document.getElementById('reset-cancel-btn').addEventListener('click', () => {
    document.getElementById('reset-progress-modal').classList.add('hidden');
  });
  const resetConfirmBtn = document.getElementById('reset-confirm-btn');
  resetConfirmBtn.addEventListener('click', confirmReset);

  refreshTelemetry();
  refreshAlerts();
}

document.addEventListener('DOMContentLoaded', initSimulator);
