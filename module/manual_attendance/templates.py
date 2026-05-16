_TEMPLATE_SHELL = """
<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>HR Robot Manual Attendance</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #05070a;
      --steel: #111827;
      --steel-2: #182235;
      --line: rgba(186, 230, 253, 0.18);
      --line-strong: rgba(125, 211, 252, 0.42);
      --text: #eef8ff;
      --muted: #8ea6b8;
      --cyan: #22d3ee;
      --lime: #a3e635;
      --amber: #f59e0b;
      --red: #fb3b52;
      --black: #020617;
      --shadow: 0 28px 90px rgba(0, 0, 0, 0.55);
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      min-height: 100vh;
      overflow-x: hidden;
      font-family: Bahnschrift, "DIN Condensed", "Segoe UI", sans-serif;
      color: var(--text);
      background:
        linear-gradient(135deg, rgba(34, 211, 238, 0.12), transparent 32%),
        radial-gradient(circle at 86% 12%, rgba(163, 230, 53, 0.16), transparent 28rem),
        radial-gradient(circle at 18% 86%, rgba(251, 59, 82, 0.12), transparent 26rem),
        var(--bg);
    }

    body::before {
      content: "";
      position: fixed;
      inset: 0;
      pointer-events: none;
      background-image:
        linear-gradient(rgba(255,255,255,0.025) 1px, transparent 1px),
        linear-gradient(90deg, rgba(255,255,255,0.025) 1px, transparent 1px);
      background-size: 38px 38px;
      mask-image: radial-gradient(circle at center, black, transparent 82%);
    }

    .shell {
      width: min(1220px, calc(100vw - 32px));
      margin: 0 auto;
      padding: 26px 0;
    }

    .topbar {
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 22px;
      align-items: end;
      margin-bottom: 22px;
    }

    .eyebrow {
      color: var(--cyan);
      font-size: 13px;
      font-weight: 900;
      letter-spacing: 0.24em;
      text-transform: uppercase;
    }

    h1 {
      margin: 7px 0 5px;
      font-size: clamp(38px, 6vw, 72px);
      line-height: 0.88;
      letter-spacing: -0.055em;
      text-transform: uppercase;
    }

    .subtitle {
      margin: 0;
      color: var(--muted);
      font-size: 18px;
      letter-spacing: 0.02em;
    }

    .offline {
      justify-self: end;
      border: 1px solid rgba(163, 230, 53, 0.44);
      color: #d9f99d;
      background: linear-gradient(135deg, rgba(163, 230, 53, 0.18), rgba(34, 211, 238, 0.07));
      padding: 13px 16px;
      border-radius: 999px;
      font-weight: 900;
      box-shadow: 0 0 32px rgba(163, 230, 53, 0.12);
      white-space: nowrap;
    }

    .grid {
      display: grid;
      grid-template-columns: minmax(0, 1.5fr) minmax(340px, 0.72fr);
      gap: 20px;
    }

    .panel {
      position: relative;
      border: 1px solid var(--line);
      background: linear-gradient(145deg, rgba(17, 24, 39, 0.92), rgba(2, 6, 23, 0.9));
      border-radius: 28px;
      box-shadow: var(--shadow);
      overflow: hidden;
    }

    .panel::after {
      content: "";
      position: absolute;
      inset: 0;
      pointer-events: none;
      border-radius: inherit;
      background: linear-gradient(135deg, rgba(34, 211, 238, 0.18), transparent 24%, transparent 76%, rgba(163, 230, 53, 0.12));
      opacity: 0.65;
    }

    .camera-pad {
      padding: 18px;
    }

    .camera-frame {
      position: relative;
      aspect-ratio: 16 / 10;
      border-radius: 22px;
      overflow: hidden;
      background:
        linear-gradient(135deg, rgba(34, 211, 238, 0.08), rgba(163, 230, 53, 0.04)),
        #030712;
      border: 1px solid var(--line-strong);
    }

    .camera-frame img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      display: block;
    }

    .reticle {
      position: absolute;
      inset: 7%;
      border: 1px solid rgba(34, 211, 238, 0.32);
      border-radius: 22px;
      pointer-events: none;
    }

    .reticle::before,
    .reticle::after {
      content: "";
      position: absolute;
      width: 86px;
      height: 86px;
      border-color: var(--lime);
      opacity: 0.78;
    }

    .reticle::before {
      left: -1px;
      top: -1px;
      border-left: 4px solid;
      border-top: 4px solid;
      border-top-left-radius: 20px;
    }

    .reticle::after {
      right: -1px;
      bottom: -1px;
      border-right: 4px solid;
      border-bottom: 4px solid;
      border-bottom-right-radius: 20px;
    }

    .sweep {
      position: absolute;
      left: 0;
      right: 0;
      top: -22%;
      height: 22%;
      background: linear-gradient(180deg, transparent, rgba(34, 211, 238, 0.24), transparent);
      animation: sweep 3.2s ease-in-out infinite;
      pointer-events: none;
    }

    @keyframes sweep {
      0%, 100% { transform: translateY(0); opacity: 0; }
      18%, 78% { opacity: 1; }
      52% { transform: translateY(560%); }
    }

    .controls {
      position: relative;
      z-index: 1;
      display: grid;
      grid-template-columns: repeat(6, 1fr);
      gap: 13px;
      padding: 18px;
      border-top: 1px solid var(--line);
      background: rgba(2, 6, 23, 0.48);
    }

    button {
      border: 0;
      min-height: 68px;
      border-radius: 18px;
      padding: 16px 15px;
      font-size: 17px;
      font-weight: 950;
      letter-spacing: 0.01em;
      color: #031018;
      cursor: pointer;
      box-shadow: inset 0 -3px 0 rgba(0, 0, 0, 0.18), 0 14px 28px rgba(0, 0, 0, 0.25);
      transition: transform 140ms ease, opacity 140ms ease, filter 140ms ease;
    }

    button:hover:not(:disabled) { transform: translateY(-2px); filter: brightness(1.08); }
    button:active:not(:disabled) { transform: translateY(1px); }
    button:disabled { opacity: 0.35; cursor: not-allowed; filter: grayscale(0.55); }

    .capture { background: linear-gradient(135deg, #22d3ee, #67e8f9); }
    .reset { background: linear-gradient(135deg, #e2e8f0, #94a3b8); }
    .register { background: linear-gradient(135deg, #f472b6, #22d3ee); }
    .checkin { background: linear-gradient(135deg, #a3e635, #4ade80); }
    .checkout { background: linear-gradient(135deg, #f59e0b, #fde047); }
    .members-btn { background: linear-gradient(135deg, #818cf8, #c084fc); }

    .side {
      position: relative;
      z-index: 1;
      padding: 22px;
    }

    .status-chip {
      display: inline-flex;
      align-items: center;
      gap: 9px;
      padding: 10px 13px;
      border-radius: 999px;
      border: 1px solid rgba(34, 211, 238, 0.32);
      background: rgba(34, 211, 238, 0.11);
      color: #a5f3fc;
      font-size: 13px;
      font-weight: 950;
      letter-spacing: 0.13em;
      text-transform: uppercase;
      margin-bottom: 18px;
    }

    .status-chip::before {
      content: "";
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: currentColor;
      box-shadow: 0 0 18px currentColor;
    }

    .message {
      min-height: 96px;
      margin-bottom: 16px;
      font-size: clamp(28px, 4vw, 40px);
      line-height: 0.98;
      font-weight: 950;
      letter-spacing: -0.04em;
    }

    .metric {
      display: grid;
      grid-template-columns: 112px 1fr;
      gap: 14px;
      align-items: center;
      padding: 15px 0;
      border-top: 1px solid var(--line);
      color: var(--muted);
      font-size: 16px;
    }

    .metric strong {
      color: var(--text);
      text-align: right;
      font-size: 18px;
      overflow-wrap: anywhere;
    }

    .hint {
      margin-top: 20px;
      padding: 16px;
      border: 1px solid rgba(245, 158, 11, 0.28);
      border-radius: 18px;
      background: rgba(245, 158, 11, 0.08);
      color: #fed7aa;
      line-height: 1.42;
      font-size: 15px;
    }

    .modal {
      position: fixed;
      inset: 0;
      z-index: 10;
      display: grid;
      place-items: center;
      padding: 22px;
      background: rgba(2, 6, 23, 0.72);
      backdrop-filter: blur(14px);
    }

    .modal[hidden] { display: none; }

    .dialog {
      width: min(520px, 100%);
      border: 1px solid var(--line-strong);
      border-radius: 28px;
      background:
        linear-gradient(145deg, rgba(24, 34, 53, 0.98), rgba(2, 6, 23, 0.98)),
        var(--black);
      box-shadow: var(--shadow), 0 0 60px rgba(34, 211, 238, 0.16);
      padding: 24px;
    }

    .dialog-head {
      display: flex;
      justify-content: space-between;
      gap: 16px;
      align-items: flex-start;
      margin-bottom: 18px;
    }

    .dialog h2 {
      margin: 0;
      font-size: 34px;
      line-height: 0.95;
      letter-spacing: -0.045em;
      text-transform: uppercase;
    }

    .close {
      width: 46px;
      min-height: 46px;
      border-radius: 999px;
      padding: 0;
      color: var(--text);
      background: rgba(148, 163, 184, 0.16);
      border: 1px solid rgba(226, 232, 240, 0.22);
      box-shadow: none;
    }

    label {
      display: block;
      color: var(--muted);
      font-size: 13px;
      font-weight: 950;
      letter-spacing: 0.15em;
      text-transform: uppercase;
      margin-bottom: 9px;
    }

    input {
      width: 100%;
      min-height: 60px;
      border-radius: 18px;
      border: 1px solid rgba(34, 211, 238, 0.36);
      background: rgba(2, 6, 23, 0.72);
      color: var(--text);
      font: inherit;
      font-size: 20px;
      padding: 0 16px;
      outline: none;
    }

    input:focus {
      border-color: var(--cyan);
      box-shadow: 0 0 0 4px rgba(34, 211, 238, 0.12);
    }

    .confirm-register {
      width: 100%;
      margin-top: 16px;
      background: linear-gradient(135deg, #22d3ee, #f472b6);
    }

    .register-result {
      margin-top: 14px;
      min-height: 22px;
      color: var(--muted);
      line-height: 1.35;
      font-weight: 800;
    }

    .register-result.success { color: #d9f99d; }
    .register-result.error { color: #fecdd3; }

    @media (max-width: 900px) {
      .topbar { grid-template-columns: 1fr; align-items: start; }
      .offline { justify-self: start; }
      .grid { grid-template-columns: 1fr; }
      .controls { grid-template-columns: 1fr 1fr; }
    }
    /* REG_CSS_PLACEHOLDER */
  </style>
</head>
<body>
  <main class="shell">
    <header class="topbar">
      <div>
        <div class="eyebrow">RK3588S Edge-AI Kiosk</div>
        <h1>Manual Attendance</h1>
        <p class="subtitle">Camera → SCRFD → MiniFASNet → GhostFaceNet → Matching → Attendance</p>
      </div>
      <div class="offline">Local-only · Không cần Internet</div>
    </header>

    <section class="grid">
      <div class="panel">
        <div class="camera-pad">
          <div class="camera-frame">
            <img id="preview" src="/api/preview.jpg" alt="Camera preview" />
            <div class="reticle"></div>
            <div class="sweep"></div>
          </div>
        </div>
        <div class="controls">
          <button class="capture" id="capture">Chụp ảnh</button>
          <button class="reset" id="reset">Reset</button>
          <button class="register" id="register">Đăng ký</button>
          <button class="checkin" id="checkin" disabled>Check In</button>
          <button class="checkout" id="checkout" disabled>Check Out</button>
          <button class="members-btn" id="membersBtn">DS NV</button>
        </div>
      </div>

      <aside class="panel side">
        <div class="status-chip" id="status">IDLE</div>
        <div class="message" id="message">Sẵn sàng chụp ảnh</div>
        <div class="metric"><span>Thành viên</span><strong id="member">—</strong></div>
        <div class="metric"><span>Matching</span><strong id="match">—</strong></div>
        <div class="metric"><span>Liveness</span><strong id="liveness">—</strong></div>
        <div class="metric"><span>Điểm danh</span><strong id="attendance">—</strong></div>
        <div class="hint">Mỗi lần chụp chỉ chấp nhận đúng một khuôn mặt. Nếu có nhiều người trong khung hình, hệ thống sẽ yêu cầu chụp lại.</div>
      </aside>
    </section>
  </main>
  <!-- REG_HTML_PLACEHOLDER -->
  
  <div class="modal" id="membersModal" hidden>
    <div class="dialog" style="width: min(600px, 100%)">
      <div class="dialog-head">
        <h2>Danh sách NV</h2>
        <button class="close" id="membersClose" type="button">×</button>
      </div>
      <div style="max-height: 400px; overflow-y: auto; margin-top: 20px;">
        <table style="width: 100%; border-collapse: collapse; text-align: left; color: var(--text);">
          <thead>
            <tr style="border-bottom: 1px solid var(--line); color: var(--muted); font-size: 13px; text-transform: uppercase;">
              <th style="padding: 12px 8px;">ID</th>
              <th style="padding: 12px 8px;">Họ tên</th>
              <th style="padding: 12px 8px; text-align: right;">Số ảnh</th>
            </tr>
          </thead>
          <tbody id="membersTableBody">
            <!-- Populated via JS -->
          </tbody>
        </table>
      </div>
    </div>
  </div>

  <script>
    const preview = document.getElementById('preview');
    const statusEl = document.getElementById('status');
    const messageEl = document.getElementById('message');
    const memberEl = document.getElementById('member');
    const matchEl = document.getElementById('match');
    const livenessEl = document.getElementById('liveness');
    const attendanceEl = document.getElementById('attendance');
    const captureBtn = document.getElementById('capture');
    const resetBtn = document.getElementById('reset');
    const checkinBtn = document.getElementById('checkin');
    const checkoutBtn = document.getElementById('checkout');

    function percent(value) {
      if (value === null || value === undefined) return '—';
      return `${Math.round(value * 100)}%`;
    }

    function render(state) {
      statusEl.textContent = state.status.toUpperCase();
      messageEl.textContent = state.message;
      memberEl.textContent = state.matched_member ? state.matched_member.name : '—';
      matchEl.textContent = state.match ? percent(state.match.confidence) : '—';
      livenessEl.textContent = state.liveness
        ? `${state.liveness.is_real ? 'REAL' : 'FAKE'} · ${percent(state.liveness.is_real ? state.liveness.real_score : state.liveness.fake_score)}`
        : '—';
      attendanceEl.textContent = state.attendance_result ? state.attendance_result.message : '—';
      checkinBtn.disabled = !state.can_attend;
      checkoutBtn.disabled = !state.can_attend;
    }

    async function post(url) {
      const response = await fetch(url, { method: 'POST' });
      render(await response.json());
    }

    async function refreshState() {
      const response = await fetch('/api/state');
      render(await response.json());
    }

    const membersBtn = document.getElementById('membersBtn');
    const membersModal = document.getElementById('membersModal');
    const membersClose = document.getElementById('membersClose');
    const membersTableBody = document.getElementById('membersTableBody');

    membersBtn.addEventListener('click', async () => {
      membersModal.hidden = false;
      membersTableBody.innerHTML = '<tr><td colspan="3" style="padding: 12px 8px; text-align: center; color: var(--muted);">Đang tải...</td></tr>';
      try {
        const res = await fetch('/api/members');
        const data = await res.json();
        if (data.members && data.members.length > 0) {
          membersTableBody.innerHTML = data.members.map(m => `
            <tr style="border-bottom: 1px solid rgba(255,255,255,0.05);">
              <td style="padding: 12px 8px; color: var(--muted);">#${m.id}</td>
              <td style="padding: 12px 8px; font-weight: bold;">${m.name}</td>
              <td style="padding: 12px 8px; text-align: right;"><span style="background: rgba(34, 211, 238, 0.2); padding: 4px 8px; border-radius: 99px; font-size: 13px;">${m.images_count} ảnh</span></td>
            </tr>
          `).join('');
        } else {
          membersTableBody.innerHTML = '<tr><td colspan="3" style="padding: 12px 8px; text-align: center; color: var(--muted);">Chưa có nhân viên nào</td></tr>';
        }
      } catch (e) {
        membersTableBody.innerHTML = '<tr><td colspan="3" style="padding: 12px 8px; text-align: center; color: #fecdd3;">Lỗi tải dữ liệu</td></tr>';
      }
    });

    membersClose.addEventListener('click', () => { membersModal.hidden = true; });

    captureBtn.addEventListener('click', async () => post('/api/capture'));
    resetBtn.addEventListener('click', () => post('/api/reset'));
    checkinBtn.addEventListener('click', () => post('/api/check-in'));
    checkoutBtn.addEventListener('click', () => post('/api/check-out'));

    function refreshPreview() {
      preview.src = `/api/preview.jpg?t=${Date.now()}`;
    }

    setInterval(refreshPreview, 250);
    refreshState();
    refreshPreview();
  </script>
  <!-- REG_JS_PLACEHOLDER -->
</body>
</html>
"""


def _build_template() -> str:
    from src.manual_attendance.registration_template import (
        REGISTRATION_OVERLAY_CSS,
        REGISTRATION_OVERLAY_HTML,
        REGISTRATION_JS,
    )
    html = _TEMPLATE_SHELL
    html = html.replace('/* REG_CSS_PLACEHOLDER */', REGISTRATION_OVERLAY_CSS)
    html = html.replace('<!-- REG_HTML_PLACEHOLDER -->', REGISTRATION_OVERLAY_HTML)
    html = html.replace('<!-- REG_JS_PLACEHOLDER -->', '<script>' + REGISTRATION_JS + '</script>')
    return html


# Lazy-build on import to avoid circular import issues
class _LazyHTML:
    def __init__(self):
        self._html = None

    def __str__(self):
        if self._html is None:
            self._html = _build_template()
        return self._html


MANUAL_ATTENDANCE_HTML = _LazyHTML()

