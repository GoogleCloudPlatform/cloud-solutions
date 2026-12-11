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

const I18N = {
  en: {
    headerTitle: 'TheLook E-Commerce Storefront',
    headerSubtitle: 'Cloud Spanner (thelook-sec-db) & Live Security Telemetry',
    navShop: 'UI 1: Storefront (/shop)',
    navSim: 'UI 2: Attack Simulator (/simulator)',
    langBtn: '🌐 한국어 (KO)',
    resetBtn: 'Reset Demo Data',
    modeTitle: 'Security Posture Mode',
    modeDesc:
      'Vulnerable Mode demonstrates live SQLi, ATO, and IDOR telemetry; ' +
      'Hardened Mode enforces parameterized SQL, ownership checks, and ' +
      'login rate limits.',
    vulnBtn: 'Vulnerable Mode (vuln)',
    safeBtn: 'Hardened Mode (safe)',
    searchHeading: '1. Product Catalog & Cloud Spanner Search',
    searchPlaceholder: 'Search products (e.g. jacket, shoes)...',
    searchBtn: 'Search',
    ordersHeading: '2. Customer Orders & Direct IDOR Probe',
    idorLabel: 'Fetch any Order ID (/api/orders/{id}):',
    idorBtn: 'Inspect Order',
    personaHeading: '3. Active Customer Persona',
    loginHeading: '4. Sign In (/api/auth/login)',
    loginEmailPlaceholder: 'Email',
    loginPasswordPlaceholder: 'Password',
    loginBtn: 'Authenticate',
    profileHeading: '5. Account Profile (/api/account/profile)',
    profileEmailPlaceholder: 'New email',
    profileAddressPlaceholder: 'New shipping address',
    profileBtn: 'Update Profile in Spanner',
    resetBadge: 'Confirm Demo Reset',
    resetConfirmTitle: 'Reset Cloud Spanner demo data and live telemetry?',
    resetDesc:
      'This restores Cloud Spanner users (including VIP user 3072), ' +
      'products, and orders (90100..90160), deletes synced alert incidents, ' +
      'and clears in-memory rate-limit counters and live telemetry previews.',
    resetCancel: 'Cancel',
    resetConfirm: 'Yes, Reset Demo Data',
    resetRunning: 'Resetting Demo State...',
  },
  ko: {
    headerTitle: 'TheLook 이커머스 스토어프론트',
    headerSubtitle: 'Cloud Spanner (thelook-sec-db) 및 실시간 보안 텔레메트리',
    navShop: 'UI 1: 쇼핑몰 (/shop)',
    navSim: 'UI 2: 공격 시뮬레이터 (/simulator)',
    langBtn: '🌐 English (EN)',
    resetBtn: '데모 데이터 초기화',
    modeTitle: '보안 모드 설정',
    modeDesc:
      '취약 모드(vuln)는 SQLi·ATO·IDOR 로그를 시연하며, 강화 모드(safe)는 ' +
      '파라미터 바인딩, 소유권 검증 및 로그인 속도 제한을 적용합니다.',
    vulnBtn: '취약 모드 (vuln)',
    safeBtn: '강화 모드 (safe)',
    searchHeading: '1. 상품 카탈로그 및 Cloud Spanner 검색',
    searchPlaceholder: '상품 검색 (예: jacket, shoes)...',
    searchBtn: '검색',
    ordersHeading: '2. 고객 주문 내역 및 IDOR 직접 조회',
    idorLabel: '임의 주문 ID 조회 (/api/orders/{id}):',
    idorBtn: '주문 조회',
    personaHeading: '3. 활성 고객 페르소나',
    loginHeading: '4. 로그인 (/api/auth/login)',
    loginEmailPlaceholder: '이메일',
    loginPasswordPlaceholder: '비밀번호',
    loginBtn: '로그인 테스트',
    profileHeading: '5. 계정 프로필 변경 (/api/account/profile)',
    profileEmailPlaceholder: '새 이메일',
    profileAddressPlaceholder: '새 배송지 주소',
    profileBtn: 'Spanner 프로필 업데이트',
    resetBadge: '데모 초기화 확인',
    resetConfirmTitle: 'Cloud Spanner 데모 데이터와 로그를 초기화할까요?',
    resetDesc:
      'VIP 고객 3072 포함 Cloud Spanner 사용자·상품·주문(90100..90160)을 ' +
      '복구하고 동기화된 알림 인시던트와 메모리 카운터를 초기화합니다.',
    resetCancel: '취소',
    resetConfirm: '예, 초기화합니다',
    resetRunning: '데모 상태 초기화 중...',
  },
};

const state = {
  lang: localStorage.getItem(LANG_KEY) === 'ko' ? 'ko' : 'en',
  mode: localStorage.getItem(MODE_KEY) === 'safe' ? 'safe' : 'vuln',
  personas: [],
  activeUserId: 1001,
  productCount: 0,
};

/**
 * Formats the catalog item count badge for the active UI language.
 * @param {number} count
 * @return {string}
 */
function formatItemCount(count) {
  return state.lang === 'ko' ? `${count}개 상품` : `${count} items`;
}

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

/**
 * Resolves a local studio product thumbnail path from product name.
 * @param {string} name
 * @return {string}
 */
function getProductPhotoUrl(name) {
  const lower = String(name || '').toLowerCase();
  const keys = [
    'jacket',
    'pullover',
    'shoes',
    'jeans',
    'sunglasses',
    'shirt',
    'blazer',
    'beanie',
  ];
  for (const key of keys) {
    if (lower.includes(key)) {
      return `/static/products/${key}.png`;
    }
  }
  return '/static/products/jacket.png';
}

/** Applies localized UI strings to static headings and buttons. */
function applyLanguage() {
  const t = I18N[state.lang] || I18N.en;
  const map = {
    'shop-header-title': t.headerTitle,
    'shop-header-subtitle': t.headerSubtitle,
    'nav-shop-link': t.navShop,
    'nav-sim-link': t.navSim,
    'lang-toggle-btn': t.langBtn,
    'reset-demo-btn': t.resetBtn,
    'mode-banner-title': t.modeTitle,
    'mode-banner-desc': t.modeDesc,
    'mode-vuln-btn': t.vulnBtn,
    'mode-safe-btn': t.safeBtn,
    'search-heading': t.searchHeading,
    'search-submit-btn': t.searchBtn,
    'orders-heading': t.ordersHeading,
    'idor-label': t.idorLabel,
    'idor-fetch-btn': t.idorBtn,
    'persona-heading': t.personaHeading,
    'login-heading': t.loginHeading,
    'login-submit-btn': t.loginBtn,
    'profile-heading': t.profileHeading,
    'profile-submit-btn': t.profileBtn,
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
  const placeholders = {
    'search-input': t.searchPlaceholder,
    'login-email': t.loginEmailPlaceholder,
    'login-password': t.loginPasswordPlaceholder,
    'profile-email': t.profileEmailPlaceholder,
    'profile-address': t.profileAddressPlaceholder,
  };
  Object.keys(placeholders).forEach((id) => {
    const el = document.getElementById(id);
    if (el) {
      el.placeholder = placeholders[id];
    }
  });
  const badge = document.getElementById('search-count-badge');
  if (badge) {
    badge.textContent = formatItemCount(state.productCount);
  }
}

/** Highlights the active security posture button. */
function renderModeButtons() {
  const vulnBtn = document.getElementById('mode-vuln-btn');
  const safeBtn = document.getElementById('mode-safe-btn');
  if (state.mode === 'vuln') {
    vulnBtn.className =
      'px-3 py-1.5 rounded-md bg-red-600 text-white text-xs font-semibold';
    safeBtn.className =
      'px-3 py-1.5 rounded-md bg-slate-100 text-slate-700 border ' +
      'border-slate-300 text-xs font-semibold';
  } else {
    vulnBtn.className =
      'px-3 py-1.5 rounded-md bg-slate-100 text-slate-700 border ' +
      'border-slate-300 text-xs font-semibold';
    safeBtn.className =
      'px-3 py-1.5 rounded-md bg-emerald-600 text-white text-xs font-semibold';
  }
}

/**
 * Renders product cards into #products-grid.
 * @param {!Array<!Object>} items
 */
function renderProducts(items) {
  const grid = document.getElementById('products-grid');
  const badge = document.getElementById('search-count-badge');
  state.productCount = items.length;
  badge.textContent = formatItemCount(items.length);
  grid.innerHTML = '';

  items.forEach((item) => {
    const card = document.createElement('div');
    card.className =
      'flex gap-3 rounded-lg border border-slate-200 p-3 bg-slate-50/50';
    const img = document.createElement('img');
    img.src = getProductPhotoUrl(item.name);
    img.alt = item.name || 'Product';
    img.className =
      'w-16 h-16 rounded-md object-cover border border-slate-200 shrink-0';

    const body = document.createElement('div');
    body.className = 'min-w-0 flex-1 space-y-0.5';

    const title = document.createElement('p');
    title.className = 'text-xs font-semibold text-slate-900 truncate';
    title.textContent = item.name;

    const meta = document.createElement('p');
    meta.className = 'text-[11px] text-slate-500 truncate';
    meta.textContent = `${item.brand} · ${item.category} · ${item.sku}`;

    const price = document.createElement('p');
    price.className = 'text-xs font-mono font-semibold text-blue-700';
    price.textContent = `$${Number(item.retail_price || 0).toFixed(2)}`;

    body.appendChild(title);
    body.appendChild(meta);
    body.appendChild(price);
    card.appendChild(img);
    card.appendChild(body);
    grid.appendChild(card);
  });
}

/** Loads initial catalog from /api/products. */
async function loadCatalog() {
  const errBox = document.getElementById('search-error-box');
  try {
    const resp = await fetch('/api/products');
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }
    renderProducts(data.products || []);
  } catch (err) {
    errBox.textContent =
      `Catalog load failed: ${err.message || 'Network error'}`;
    errBox.classList.remove('hidden');
    renderProducts([]);
  }
}

/**
 * Runs a product search using the active vuln/safe mode.
 * @param {string} query
 */
async function runSearch(query) {
  const sqlBox = document.getElementById('search-sql-box');
  const errBox = document.getElementById('search-error-box');
  errBox.classList.add('hidden');
  sqlBox.classList.add('hidden');
  sqlBox.textContent = '';

  const url =
    `/api/products/search?q=${encodeURIComponent(query)}` +
    `&mode=${encodeURIComponent(state.mode)}`;
  try {
    const resp = await fetch(url, {
      headers: {
        'X-Session-User-Id': String(state.activeUserId),
        'X-Security-Mode': state.mode,
      },
    });
    const data = await safeParseJson(resp);

    if (data.sql_executed) {
      sqlBox.textContent = `Executed SQL: ${data.sql_executed}`;
      sqlBox.classList.remove('hidden');
    }

    if (!resp.ok) {
      errBox.textContent =
        data.detail || data.error || `Search error (HTTP ${resp.status})`;
      errBox.classList.remove('hidden');
      renderProducts([]);
      return;
    }
    renderProducts(data.products || []);
  } catch (err) {
    errBox.textContent = `Search failed: ${err.message || 'Network error'}`;
    errBox.classList.remove('hidden');
    renderProducts([]);
  }
}

/** Renders persona switcher buttons and active customer card. */
function renderPersonas() {
  const container = document.getElementById('persona-buttons');
  const card = document.getElementById('active-persona-card');
  container.innerHTML = '';

  state.personas.forEach((user) => {
    const active = user.user_id === state.activeUserId;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = active ?
      'w-full text-left px-3 py-2 rounded-lg bg-blue-50 border ' +
      'border-blue-400 text-xs font-semibold text-blue-900' :
      'w-full text-left px-3 py-2 rounded-lg bg-slate-50 border ' +
      'border-slate-200 hover:bg-slate-100 text-xs text-slate-700';
    btn.textContent =
      `#${user.user_id} ${user.first_name} ${user.last_name} ` +
      `(${user.loyalty_tier})`;
    btn.addEventListener('click', () => {
      state.activeUserId = user.user_id;
      renderPersonas();
      loadActiveOrders();
    });
    container.appendChild(btn);
  });

  const activeUser = state.personas.find(
      (u) => u.user_id === state.activeUserId,
  );
  if (activeUser) {
    card.innerHTML = '';
    const lines = [
      `User ID: ${activeUser.user_id} (${activeUser.loyalty_tier})`,
      `Email: ${activeUser.email}`,
      `Address: ${activeUser.street_address}, ${activeUser.city}`,
      `SSN Last 4: ****-${activeUser.ssn_last4}`,
    ];
    lines.forEach((line) => {
      const p = document.createElement('p');
      p.className = 'font-mono text-[11px] text-slate-700 break-all';
      p.textContent = line;
      card.appendChild(p);
    });
    document.getElementById('login-email').value = activeUser.email;
    document.getElementById('profile-email').value = activeUser.email;
    document.getElementById('profile-address').value =
      activeUser.street_address;
  }
}

/** Loads personas from /api/users. */
async function loadPersonas() {
  const card = document.getElementById('active-persona-card');
  try {
    const resp = await fetch('/api/users');
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }
    state.personas = data.personas || [];
    renderPersonas();
  } catch (err) {
    card.textContent =
      `Failed to load customer personas: ${err.message || 'Network error'}`;
  }
}

/** Loads order history for the active persona. */
async function loadActiveOrders() {
  const list = document.getElementById('persona-orders-list');
  const url =
    `/api/users/${state.activeUserId}/orders` +
    `?mode=${encodeURIComponent(state.mode)}`;
  try {
    const resp = await fetch(url, {
      headers: {
        'X-Session-User-Id': String(state.activeUserId),
        'X-Security-Mode': state.mode,
      },
    });
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }
    const orders = data.orders || [];
    list.innerHTML = '';

    if (orders.length === 0) {
      list.textContent = 'No orders found for this persona.';
      return;
    }

    orders.forEach((order) => {
      const row = document.createElement('div');
      row.className =
        'rounded-lg border border-slate-200 p-3 flex flex-wrap ' +
        'items-center justify-between gap-2 text-xs';
      const left = document.createElement('div');
      left.textContent =
        `ORD-${order.order_id} · ${order.status} · ` +
        `$${Number(order.order_total || 0).toFixed(2)}`;
      const right = document.createElement('span');
      right.className = 'text-[11px] text-slate-500 font-mono';
      right.textContent = order.shipping_address;
      row.appendChild(left);
      row.appendChild(right);
      list.appendChild(row);
    });
  } catch (err) {
    list.textContent =
      `Failed to load orders: ${err.message || 'Network error'}`;
  }
}

/** Opens the reset confirmation modal. */
function openResetModal() {
  document.getElementById('reset-confirm-panel').classList.remove('hidden');
  document.getElementById('reset-running-panel').classList.add('hidden');
  document.getElementById('reset-progress-modal').classList.remove('hidden');
}

/** Executes /api/demo/reset with progress feedback and error recovery. */
async function confirmReset() {
  const modal = document.getElementById('reset-progress-modal');
  const confirmPanel = document.getElementById('reset-confirm-panel');
  const runPanel = document.getElementById('reset-running-panel');
  const bar = document.getElementById('reset-progress-bar');
  const pct = document.getElementById('reset-progress-pct');
  const status = document.getElementById('reset-progress-status');

  confirmPanel.classList.add('hidden');
  runPanel.classList.remove('hidden');
  bar.style.width = '35%';
  pct.textContent = '35%';
  status.className = 'text-xs text-slate-600';
  status.textContent = 'Resetting Cloud Spanner tables and alert incidents...';

  try {
    const resp = await fetch('/api/demo/reset', {method: 'POST'});
    const data = await safeParseJson(resp);
    if (!resp.ok) {
      throw new Error(data.detail || data.error || `HTTP ${resp.status}`);
    }

    bar.style.width = '100%';
    pct.textContent = '100%';
    status.textContent = 'Demo state restored.';

    await loadPersonas();
    await loadCatalog();
    await loadActiveOrders();

    setTimeout(() => {
      modal.classList.add('hidden');
    }, 450);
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

/** Wires up UI event listeners and initializes data. */
function initShop() {
  applyLanguage();
  renderModeButtons();

  document.getElementById('mode-vuln-btn').addEventListener('click', () => {
    state.mode = 'vuln';
    localStorage.setItem(MODE_KEY, 'vuln');
    renderModeButtons();
  });
  document.getElementById('mode-safe-btn').addEventListener('click', () => {
    state.mode = 'safe';
    localStorage.setItem(MODE_KEY, 'safe');
    renderModeButtons();
  });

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

  document.getElementById('search-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    runSearch(document.getElementById('search-input').value);
  });

  const idorFetchBtn = document.getElementById('idor-fetch-btn');
  idorFetchBtn.addEventListener('click', async () => {
    const oid = document.getElementById('idor-order-input').value;
    const box = document.getElementById('idor-result-box');
    const idorUrl =
      `/api/orders/${encodeURIComponent(oid)}?mode=${state.mode}`;
    try {
      const resp = await fetch(idorUrl, {
        headers: {
          'X-Session-User-Id': String(state.activeUserId),
          'X-Security-Mode': state.mode,
        },
      });
      const data = await safeParseJson(resp);
      box.textContent = JSON.stringify(data, null, 2);
    } catch (err) {
      box.textContent = JSON.stringify(
          {error: err.message || 'Network error'},
          null,
          2,
      );
    }
    box.classList.remove('hidden');
  });

  const loginForm = document.getElementById('login-form');
  loginForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const box = document.getElementById('login-result');
    try {
      const resp = await fetch('/api/auth/login', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Security-Mode': state.mode,
        },
        body: JSON.stringify({
          email: document.getElementById('login-email').value,
          password: document.getElementById('login-password').value,
          mode: state.mode,
        }),
      });
      const data = await safeParseJson(resp);
      box.className = resp.ok ?
        'rounded-md p-2.5 text-xs bg-emerald-50 text-emerald-800 border ' +
        'border-emerald-200' :
        'rounded-md p-2.5 text-xs bg-red-50 text-red-800 border border-red-200';
      box.textContent = JSON.stringify(data);
    } catch (err) {
      box.className =
        'rounded-md p-2.5 text-xs bg-red-50 text-red-800 border border-red-200';
      box.textContent = JSON.stringify({error: err.message || 'Network error'});
    }
    box.classList.remove('hidden');
  });

  const profileForm = document.getElementById('profile-form');
  profileForm.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const box = document.getElementById('profile-result');
    try {
      const resp = await fetch('/api/account/profile', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-Session-User-Id': String(state.activeUserId),
          'X-Security-Mode': state.mode,
        },
        body: JSON.stringify({
          user_id: state.activeUserId,
          email: document.getElementById('profile-email').value,
          street_address: document.getElementById('profile-address').value,
          mode: state.mode,
        }),
      });
      const data = await safeParseJson(resp);
      box.className = resp.ok ?
        'rounded-md p-2.5 text-xs bg-emerald-50 text-emerald-800 border ' +
        'border-emerald-200' :
        'rounded-md p-2.5 text-xs bg-red-50 text-red-800 border border-red-200';
      box.textContent = JSON.stringify(data);
      if (resp.ok) {
        await loadPersonas();
      }
    } catch (err) {
      box.className =
        'rounded-md p-2.5 text-xs bg-red-50 text-red-800 border border-red-200';
      box.textContent = JSON.stringify({error: err.message || 'Network error'});
    }
    box.classList.remove('hidden');
  });

  loadPersonas().then(loadActiveOrders);
  loadCatalog();
}

document.addEventListener('DOMContentLoaded', initShop);
