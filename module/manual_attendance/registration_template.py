"""Registration overlay HTML fragment injected into the main attendance page."""

REGISTRATION_OVERLAY_CSS = """
/* ===== Registration Overlay ===== */
.reg-overlay {
  position: fixed; inset: 0; z-index: 20;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  background: rgba(2,6,23,0.96);
  backdrop-filter: blur(20px);
  transition: opacity 0.3s;
}
.reg-overlay[hidden] { display: none; }

.reg-cancel {
  position: absolute; top: 22px; right: 28px;
  background: rgba(148,163,184,0.18); border: 1px solid rgba(226,232,240,0.22);
  color: var(--text); border-radius: 999px; width: 52px; min-height: 52px;
  font-size: 24px; box-shadow: none; cursor: pointer;
}

/* Step 1: Name input */
.reg-step-name { text-align: center; max-width: 440px; width: 100%; }
.reg-step-name h2 {
  font-size: 36px; margin: 0 0 8px; letter-spacing: -0.04em; text-transform: uppercase;
}
.reg-step-name .eyebrow { margin-bottom: 18px; }
.reg-name-input {
  width: 100%; min-height: 60px; border-radius: 18px;
  border: 1px solid rgba(34,211,238,0.36); background: rgba(2,6,23,0.72);
  color: var(--text); font: inherit; font-size: 20px; padding: 0 16px; outline: none;
  margin-bottom: 14px;
}
.reg-name-input:focus { border-color: var(--cyan); box-shadow: 0 0 0 4px rgba(34,211,238,0.12); }
.reg-start-btn {
  width: 100%; min-height: 62px; border-radius: 18px; border: 0;
  background: linear-gradient(135deg, #22d3ee, #f472b6); color: #031018;
  font-size: 18px; font-weight: 950; cursor: pointer;
  box-shadow: inset 0 -3px 0 rgba(0,0,0,0.18), 0 14px 28px rgba(0,0,0,0.25);
}
.reg-err { color: #fecdd3; margin-top: 10px; font-weight: 800; min-height: 22px; }

/* Step 2: Face scan */
.reg-step-scan { display: flex; flex-direction: column; align-items: center; gap: 20px; }
.reg-step-scan[hidden] { display: none; }

.face-ring-wrap {
  position: relative; width: 320px; height: 320px;
}
.face-ring-svg {
  position: absolute; inset: 0; width: 100%; height: 100%;
  transform: rotate(-90deg);
}
.face-ring-bg { fill: none; stroke: rgba(148,163,184,0.15); stroke-width: 6; }
.face-ring-progress {
  fill: none; stroke: var(--cyan); stroke-width: 6;
  stroke-linecap: round;
  transition: stroke-dashoffset 0.6s ease;
}
.face-ring-progress.just-captured { stroke: var(--lime); }

.face-circle {
  position: absolute; inset: 18px;
  border-radius: 50%; overflow: hidden;
  border: 3px solid rgba(34,211,238,0.35);
  background: #030712;
}
.face-circle.captured {
  border-color: var(--lime);
  box-shadow: 0 0 40px rgba(163,230,53,0.3);
}
.face-circle img {
  width: 100%; height: 100%; object-fit: cover; display: block;
  transform: scaleX(-1);
}

.pose-arrow {
  font-size: 64px; color: var(--cyan); line-height: 1;
  animation: pulse-arrow 1.2s ease-in-out infinite;
  min-height: 72px; display: flex; align-items: center; justify-content: center;
}
@keyframes pulse-arrow {
  0%, 100% { opacity: 0.6; transform: scale(1); }
  50% { opacity: 1; transform: scale(1.15); }
}

.pose-label {
  font-size: 28px; font-weight: 950; letter-spacing: -0.03em;
  text-align: center; color: var(--text);
}
.pose-sublabel {
  font-size: 15px; color: var(--muted); text-align: center; min-height: 22px;
}

.step-dots {
  display: flex; gap: 12px; align-items: center; margin-top: 8px;
}
.step-dot {
  width: 14px; height: 14px; border-radius: 50%;
  background: rgba(148,163,184,0.2); border: 2px solid rgba(148,163,184,0.3);
  transition: all 0.3s;
}
.step-dot.done { background: var(--lime); border-color: var(--lime); }
.step-dot.active {
  background: var(--cyan); border-color: var(--cyan);
  box-shadow: 0 0 16px var(--cyan);
  animation: dot-pulse 1s ease-in-out infinite;
}
@keyframes dot-pulse {
  0%, 100% { box-shadow: 0 0 8px var(--cyan); }
  50% { box-shadow: 0 0 22px var(--cyan); }
}

/* Step 3: Complete */
.reg-step-done { text-align: center; }
.reg-step-done[hidden] { display: none; }
.reg-done-icon { font-size: 80px; margin-bottom: 12px; }
.reg-done-msg {
  font-size: 28px; font-weight: 950; margin-bottom: 18px;
  letter-spacing: -0.03em;
}
.reg-done-btn {
  min-height: 60px; border-radius: 18px; border: 0; padding: 0 40px;
  background: linear-gradient(135deg, #a3e635, #4ade80); color: #031018;
  font-size: 18px; font-weight: 950; cursor: pointer;
  box-shadow: inset 0 -3px 0 rgba(0,0,0,0.18);
}
"""

REGISTRATION_OVERLAY_HTML = """
<div class="reg-overlay" id="regOverlay" hidden>
  <button class="reg-cancel" id="regCancelBtn" type="button" aria-label="Hủy">×</button>

  <!-- Step 1: Name -->
  <div class="reg-step-name" id="regStepName">
    <div class="eyebrow">ArcFace Multi-Angle</div>
    <h2>Đăng ký khuôn mặt</h2>
    <input class="reg-name-input" id="regNameInput" placeholder="Nhập họ tên..." autocomplete="name" />
    <button class="reg-start-btn" id="regStartBtn" type="button">Bắt đầu quét khuôn mặt</button>
    <div class="reg-err" id="regNameErr"></div>
  </div>

  <!-- Step 2: Scan -->
  <div class="reg-step-scan" id="regStepScan" hidden>
    <div class="pose-arrow" id="poseArrow">⬤</div>
    <div class="face-ring-wrap">
      <svg class="face-ring-svg" viewBox="0 0 320 320">
        <circle class="face-ring-bg" cx="160" cy="160" r="148" />
        <circle class="face-ring-progress" id="progressRing" cx="160" cy="160" r="148"
                stroke-dasharray="930" stroke-dashoffset="930" />
      </svg>
      <div class="face-circle" id="faceCircle">
        <img id="regPreview" src="/api/preview.jpg" alt="Camera" />
      </div>
    </div>
    <div class="pose-label" id="poseLabel">Nhìn thẳng vào camera</div>
    <div class="pose-sublabel" id="poseSublabel">Đang chờ phát hiện khuôn mặt...</div>
    <div class="step-dots" id="stepDots"></div>
  </div>

  <!-- Step 3: Done -->
  <div class="reg-step-done" id="regStepDone" hidden>
    <div class="reg-done-icon">✅</div>
    <div class="reg-done-msg" id="regDoneMsg">Đăng ký thành công!</div>
    <button class="reg-done-btn" id="regDoneBtn" type="button">Hoàn tất</button>
  </div>
</div>
"""

REGISTRATION_POSES = ["front", "left", "right"]
POSE_FEEDBACK = {
    "front": "Nhìn thẳng vào camera",
    "left": "Quay mặt sang trái",
    "right": "Quay mặt sang phải",
}

REGISTRATION_JS = """
(function() {
  const POSE_ARROWS = {front:'⬤', left:'⬅', right:'➡', up:'⬆', down:'⬇'};
  const TOTAL_POSES = 3;
  const RING_CIRCUMFERENCE = 930;

  const overlay = document.getElementById('regOverlay');
  const stepName = document.getElementById('regStepName');
  const stepScan = document.getElementById('regStepScan');
  const stepDone = document.getElementById('regStepDone');
  const nameInput = document.getElementById('regNameInput');
  const nameErr = document.getElementById('regNameErr');
  const startBtn = document.getElementById('regStartBtn');
  const cancelBtn = document.getElementById('regCancelBtn');
  const poseArrow = document.getElementById('poseArrow');
  const poseLabel = document.getElementById('poseLabel');
  const poseSublabel = document.getElementById('poseSublabel');
  const progressRing = document.getElementById('progressRing');
  const faceCircle = document.getElementById('faceCircle');
  const regPreview = document.getElementById('regPreview');
  const stepDots = document.getElementById('stepDots');
  const doneMsg = document.getElementById('regDoneMsg');
  const doneBtn = document.getElementById('regDoneBtn');

  let isScanning = false;
  let isPreviewRunning = false;

  function buildDots() {
    stepDots.innerHTML = '';
    for (let i = 0; i < TOTAL_POSES; i++) {
      const dot = document.createElement('div');
      dot.className = 'step-dot';
      dot.id = 'dot-' + i;
      stepDots.appendChild(dot);
    }
  }

  function updateDots(index) {
    for (let i = 0; i < TOTAL_POSES; i++) {
      const dot = document.getElementById('dot-' + i);
      if (!dot) continue;
      dot.className = 'step-dot' + (i < index ? ' done' : i === index ? ' active' : '');
    }
  }

  function setProgress(fraction) {
    const offset = RING_CIRCUMFERENCE * (1 - fraction);
    progressRing.style.strokeDashoffset = offset;
  }

  function showStep(step) {
    stepName.hidden = step !== 'name';
    stepScan.hidden = step !== 'scan';
    stepDone.hidden = step !== 'done';
  }

  function updatePreview() {
    if (!isPreviewRunning) return;
    const img = new Image();
    img.onload = () => {
      regPreview.src = img.src;
      requestAnimationFrame(updatePreview);
    };
    img.onerror = () => {
      setTimeout(updatePreview, 100);
    };
    img.src = '/api/preview.jpg?t=' + Date.now();
  }

  function openRegistration() {
    overlay.hidden = false;
    nameInput.value = '';
    nameErr.textContent = '';
    showStep('name');
    nameInput.focus();
  }

  function closeRegistration() {
    overlay.hidden = true;
    stopScanning();
    fetch('/api/register/cancel', {method:'POST'}).catch(()=>{});
  }

  function startScanning() {
    buildDots();
    updateDots(0);
    setProgress(0);
    faceCircle.classList.remove('captured');
    progressRing.classList.remove('just-captured');
    showStep('scan');
    isScanning = true;
    isPreviewRunning = true;
    updatePreview();
    doScan();
  }

  function stopScanning() {
    isScanning = false;
    isPreviewRunning = false;
  }

  const FEEDBACK_LABELS = {
    no_face: 'Không thấy khuôn mặt',
    multiple_faces: 'Chỉ 1 người trong khung hình',
    fake_face: 'Phát hiện ảnh giả, dùng khuôn mặt thật',
    cooldown: 'Đã chụp! Chuẩn bị hướng tiếp...',
    no_embedding: 'Không trích xuất được đặc trưng',
    no_frame: 'Đang chờ camera...',
    too_far: 'Hãy đưa mặt lại gần camera hơn',
    too_close: 'Khuôn mặt quá gần camera',
  };

  async function doScan() {
    if (!isScanning) return;
    try {
      const res = await fetch('/api/register/scan', {method:'POST'});
      const data = await res.json();

      if (data.error) { poseSublabel.textContent = data.message; return; }
      if (!data.reg_active) return;

      if (data.is_complete) {
        stopScanning();
        setProgress(1);
        updateDots(TOTAL_POSES);
        await completeRegistration(data.full_name);
        return;
      }

      const idx = data.current_pose_index || 0;
      const pose = data.current_pose || 'front';
      poseArrow.textContent = POSE_ARROWS[pose] || '⬤';
      poseLabel.textContent = data.current_pose_label || '';
      updateDots(idx);
      setProgress(data.progress || 0);

      if (data.just_captured) {
        faceCircle.classList.add('captured');
        progressRing.classList.add('just-captured');
        poseSublabel.textContent = '✓ Đã chụp!';
        setTimeout(() => {
          faceCircle.classList.remove('captured');
          progressRing.classList.remove('just-captured');
        }, 800);
      } else if (data.feedback) {
        poseSublabel.textContent = FEEDBACK_LABELS[data.feedback] || data.feedback;
      } else if (data.detected_pose && data.detected_pose !== pose) {
        poseSublabel.textContent = 'Hãy ' + (data.current_pose_label || '').toLowerCase();
      } else {
        poseSublabel.textContent = 'Giữ yên...';
      }
    } catch(e) {
      poseSublabel.textContent = 'Lỗi kết nối';
    } finally {
      if (isScanning) {
        setTimeout(doScan, 150);
      }
    }
  }

  async function completeRegistration(name) {
    try {
      const res = await fetch('/api/register/complete', {method:'POST'});
      const data = await res.json();
      doneMsg.textContent = data.message || 'Đăng ký thành công!';
      showStep('done');
    } catch(e) {
      doneMsg.textContent = 'Lỗi lưu dữ liệu';
      showStep('done');
    }
  }

  // Event listeners
  document.getElementById('register').addEventListener('click', openRegistration);
  cancelBtn.addEventListener('click', closeRegistration);
  overlay.addEventListener('click', (e) => { if (e.target === overlay) closeRegistration(); });

  startBtn.addEventListener('click', async () => {
    const name = nameInput.value.trim();
    if (!name) { nameErr.textContent = 'Vui lòng nhập họ tên'; return; }
    nameErr.textContent = '';
    startBtn.disabled = true;
    try {
      const res = await fetch('/api/register/start', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({full_name: name}),
      });
      const data = await res.json();
      if (!data.success) { nameErr.textContent = data.message; return; }
      startScanning();
    } catch(e) {
      nameErr.textContent = 'Lỗi kết nối server';
    } finally {
      startBtn.disabled = false;
    }
  });

  nameInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') startBtn.click(); });

  doneBtn.addEventListener('click', () => {
    overlay.hidden = true;
    refreshState();
  });
})();
"""
