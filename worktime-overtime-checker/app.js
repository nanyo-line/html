"use strict";
const $ = (s) => document.querySelector(s);
let me = null, summary = null, records = [];
let trialMode = false, trialStaff = [];

const SETTING_LABELS = {
  weekly_frame_minutes: "週の枠",
  overtime_cap_minutes: "時間外の上限",
  alert_warning_minutes: "アラートの警告の境目",
  deadline_days: "振替・代休の期限（元の休日出勤から何日後か）",
  week_start_weekday: "週の起算日",
  rounding_rule: "時間の丸めの決まり（文字）",
  break_rule: "休憩の決まり（文字）",
  fiscal_start_month: "年度の始まる月",
  night_start_minutes: "割増パラメータ: 深夜の開始時刻（0時からの分。1320=22時）",
  night_end_minutes: "割増パラメータ: 深夜の終了時刻（0時からの分。300=翌5時）",
  rate_a_percent: "割増パラメータ: 勤務日（深夜以外）（%）",
  rate_b_percent: "割増パラメータ: 勤務日の深夜（%）",
  rate_c_percent: "割増パラメータ: 週休日・休日（深夜以外）（%）",
  rate_d_percent: "割増パラメータ: 週休日・休日の深夜（%）",
  cumulative_threshold_minutes: "割増パラメータ: 累計の境目（分。3600=60時間）",
  rate_over_normal_percent: "割増パラメータ: 累計の境目を超えた分・通常（%）",
  rate_over_night_percent: "割増パラメータ: 累計の境目を超えた分・深夜（%）",
  weekly_excess_rate_percent: "割増パラメータ: 週の枠を超えた分の割増（%。25=0.25）",
  break_threshold1_minutes: "休憩パラメータ: 休憩が要る労働時間の境目（分。360=6時間）",
  break_min1_minutes: "休憩パラメータ: 境目1を超えたときの休憩の最低時間（分）",
  break_threshold2_minutes: "休憩パラメータ: 休憩が増える労働時間の境目（分。480=8時間）",
  break_min2_minutes: "休憩パラメータ: 境目2を超えたときの休憩の最低時間（分）",
};
const PREMIUM_DEFAULTS = {
  night_start_minutes: 1320, night_end_minutes: 300,
  rate_a_percent: 125, rate_b_percent: 150, rate_c_percent: 135,
  rate_d_percent: 160, cumulative_threshold_minutes: 3600,
  rate_over_normal_percent: 150, rate_over_night_percent: 175,
  weekly_excess_rate_percent: 25,
  break_threshold1_minutes: 360, break_min1_minutes: 45,
  break_threshold2_minutes: 480, break_min2_minutes: 60,
};
function premiumParams() {
  const out = { ...PREMIUM_DEFAULTS };
  if (summary && summary.settings) {
    for (const key of Object.keys(PREMIUM_DEFAULTS)) {
      const v = summary.settings[key]?.value;
      if (v !== null && v !== undefined) out[key] = v;
    }
  }
  return out;
}
function clockText(minutes) {
  const m = ((minutes % 1440) + 1440) % 1440;
  return `${Math.floor(m / 60)}時${String(m % 60).padStart(2, "0")}分`;
}
function nightText(params) {
  return `${clockText(params.night_start_minutes)}〜${
    params.night_end_minutes <= params.night_start_minutes ? "翌" : ""
  }${clockText(params.night_end_minutes)}`;
}
const WEEKDAY_NAMES = ["月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日"];
function settingValueText(key, value) {
  if (value === null || value === undefined) return "未確定";
  if (key === "night_start_minutes" || key === "night_end_minutes")
    return `${clockText(value)}（${value}分）`;
  if (key.endsWith("_percent")) return `${value}%`;
  if (key.endsWith("_minutes")) return fmt(value);
  if (key === "week_start_weekday") return WEEKDAY_NAMES[value] ?? String(value);
  if (key === "deadline_days") return `${value}日後`;
  if (key === "fiscal_start_month") return `${value}月`;
  return String(value);
}
function jpDate(iso) {
  if (!iso) return "";
  const [y, m, d] = String(iso).slice(0, 10).split("-").map(Number);
  return `${y}年${m}月${d}日`;
}
function jpDateTime(iso) {
  if (!iso) return "";
  const m = String(iso).match(/^(\d+)-(\d+)-(\d+)T(\d+):(\d+)/);
  return m ? `${Number(m[2])}月${Number(m[3])}日 ${Number(m[4])}時${m[5]}分` : String(iso);
}

function fmt(min) {
  if (min === null || min === undefined) return "未確定";
  const sign = min < 0 ? "-" : "";
  const m = Math.abs(min);
  return `${sign}${Math.floor(m / 60)}時間${m % 60}分`;
}
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function showError(msg) {
  const el = $("#error"); el.textContent = msg; el.hidden = !msg;
  if (msg) {
    el.setAttribute("tabindex", "-1");
    el.focus({ preventScroll: false });
    // 目的の未入力は、その欄へも焦点を移せるよう印を付ける
    const purpose = document.querySelector('#record-form [name="purpose"]');
    if (purpose && msg.includes("目的")) purpose.setAttribute("aria-invalid", "true");
  }
}
function showMessage(msg) {
  const el = $("#message"); el.textContent = msg; el.hidden = !msg;
}
async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.ok === false) throw new Error(data.error || "通信に失敗しました。画面を読み直してください");
  return data;
}


// ---- 試用・検証モード（サンプル職員が有効な間だけ、合言葉なしで立場を切り替え） ----
const TRIAL_ROLES = ["一般", "係長", "課長補佐", "主務課長", "給与担当"];
const MANAGER_ROLES = ["係長", "課長補佐", "主務課長"];
function trialButtonsHtml() {
  return TRIAL_ROLES.map((role) => {
    const staff = trialStaff.find((x) => x.role === role);
    if (!staff) return "";
    const current = me && me.id === staff.id;
    return `<button type="button" class="btn ${current ? "btn-current" : "btn-sub"} btn-small"
      data-trial-id="${esc(staff.id)}" ${current ? "disabled" : ""}>${esc(role)}（${esc(staff.name)}）${current ? "・いまこの立場" : "に切り替える"}</button>`;
  }).join("");
}
function renderTrial() {
  const banner = $("#trial-banner");
  const loginBox = $("#trial-login-box");
  const switchBox = $("#trial-switch");
  if (!trialMode) {
    banner.hidden = true; loginBox.hidden = true; switchBox.hidden = true;
    const d = $("#login-details"); if (d) d.open = true;
    return;
  }
  banner.hidden = false;
  banner.textContent = "試用・検証モードです。実在の職員の記録は入れないでください。";
  loginBox.hidden = false;
  if (trialStaff.length) $("#trial-login-buttons").innerHTML = trialButtonsHtml();
  switchBox.hidden = !me;
  switchBox.innerHTML = me
    ? `<label class="trial-label">立場（試用中）
       <select id="trial-select" aria-label="立場の切り替え（試用中）">
       ${TRIAL_ROLES.map((role) => {
         const staff = trialStaff.find((x) => x.role === role);
         return staff ? `<option value="${esc(staff.id)}"${me.id === staff.id ? " selected" : ""}>${esc(role)}（${esc(staff.name)}）</option>` : "";
       }).join("")}</select></label>`
    : "";
}
async function fetchTrial() {
  try {
    const d = await api("/api/trial");
    trialMode = !!d.trial_mode; trialStaff = d.trial_staff || [];
  } catch {
    // 確かめられなかったときも、試用の入口は消さない。
    // 消すと、IDと合言葉でも入れない詰まりになる。
    trialMode = true;
    const note = $("#trial-note");
    if (note) note.textContent = "試用の状態を確かめられませんでした。立場を選んでみてください。入れない場合は、画面を読み直してください。";
  }
  renderTrial();
}
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-trial-id]");
  if (!btn || btn.disabled) return;
  showError("");
  try {
    const res = await api("/api/trial/login", { staff_id: btn.dataset.trialId });
    trialMode = !!res.trial_mode; trialStaff = res.trial_staff || trialStaff;
    $("#premium-result").hidden = true;
    currentView = "summary-section"; history.replaceState(null, "", "#summary-section");
    await refresh();
    showMessage(`試用・検証モードで、${res.me.role}（${res.me.name}さん）の立場に切り替えました。合言葉は使っていません。`);
    window.scrollTo(0, 0);
  } catch (err) {
    showError(err.message);
    const el = $("#login-error");
    if (!$("#login-view").hidden) { el.textContent = err.message; el.hidden = false; }
  }
});

// ---- 入れた後に本人が割増状態を確認する表示 ----
function premiumCatsText(pc) {
  const entries = Object.entries(pc.categories || {});
  if (!pc.applicable) return "割増の対象ではありません（通常勤務）";
  if (!entries.length) return "区分の内訳はありません";
  return entries.map(([k, v]) =>
    `${(pc.category_labels || {})[k] || k} ${fmt(v)}`).join("、");
}
function premiumWeekText(pc) {
  const w = pc.week || {};
  if (!w.known) return `未確定（${w.note || "週の起算日が未確定です"}）`;
  return `${jpDate(w.period[0])}〜${jpDate(w.period[1])}の週の合計 ${fmt(w.total_minutes)}`
    + `（週38時間45分枠との差 ${fmt(w.diff_minutes)}${w.diff_minutes < 0 ? "、枠を超えています" : ""}）`;
}
function premiumHtml(rec, heading) {
  const pc = rec.premium_check;
  if (!pc) return "";
  const remaining = pc.remaining_to_sixty_combined_minutes;
  return `<h3>${esc(heading)}</h3>
    <p>${jpDate(rec.date)}の${esc(rec.kind)}（${esc(pc.day_type)}、状態は${esc(pc.status)}${pc.provisional ? "。承認前なので区分は仮の表示です" : ""}）</p>
    <dl>
      <dt>実際の時間</dt><dd>${fmt(pc.actual_minutes)}（開始から終了まで${fmt(pc.gross_minutes)}、休憩${fmt(pc.break_minutes_total)}を除く）</dd>
      <dt>割増区分の内訳</dt><dd>${esc(premiumCatsText(pc))}${pc.over_sixty_minutes ? `（うち累計の境目を超えた分 ${fmt(pc.over_sixty_minutes)}）` : ""}</dd>
      <dt>今月の累計</dt><dd>${esc(pc.month)}の時間外は、承認済み ${fmt(pc.month_approved_counted_minutes)}／承認待ち ${fmt(pc.month_pending_counted_minutes)}／合計 ${fmt(pc.month_combined_counted_minutes)}（休日勤務を含めない累計です）</dd>
      <dt>累計の境目（${fmt(pc.threshold_minutes)}）まで</dt><dd>${remaining >= 0
        ? `あと${fmt(remaining)}です（承認待ちを含めた合計で見た場合。承認済みだけならあと${fmt(pc.remaining_to_sixty_approved_minutes)}）`
        : `承認待ちを含めた合計では${fmt(-remaining)}超えています。超えた分は通常${pc.parameters.rate_over_normal_percent}%・深夜${pc.parameters.rate_over_night_percent}%の区分になります`}</dd>
      <dt>週の合計</dt><dd>${esc(premiumWeekText(pc))}</dd>
    </dl>
    ${breakCheckHtml(pc.break_check)}
    <p class="note">パラメータ: ${(pc.parameter_text || []).map(esc).join("／")}</p>`;
}
// 休憩の法的な最低時間の確認。足りなくても確定は止めず、警告として示す
// （休憩を与える義務は任命権者側にあり、止めると事実の記録ができないため）。
function breakCheckHtml(bc) {
  if (!bc) return "";
  const rule = `労働時間が${fmt(bc.threshold1_minutes)}を超えたら休憩${fmt(bc.min1_minutes)}以上、`
    + `${fmt(bc.threshold2_minutes)}を超えたら休憩${fmt(bc.min2_minutes)}以上が要ります`
    + `（出典: ${bc.source}）。`;
  const day = `この日の記録の合計は、実際の時間${fmt(bc.day_actual_minutes)}、休憩${fmt(bc.day_break_minutes)}です。`;
  const placement = (bc.placement_warnings || []).join("。");
  if (bc.ok) {
    return `<p class="note">休憩の確認: ${day}必要な休憩は${fmt(bc.required_minutes)}で、足りています。${rule}</p>`;
  }
  if (!bc.short_minutes && placement) {
    return `<div class="error-box" role="alert"><p><strong>休憩の置き方を確かめてください。</strong>${esc(placement)}。</p><p>${rule}${bc.note}</p></div>`;
  }
  return `<div class="error-box" role="alert">
    <p><strong>休憩が足りていません。</strong>${day}`
    + `必要な休憩は${fmt(bc.required_minutes)}で、あと${fmt(bc.short_minutes)}足りません。</p>
    <p>${rule}${bc.note}</p>
    <p>休憩の入力が間違っている場合は、戻って直してください。`
    + `実際に休憩が足りなかった場合は、そのまま確定できます。承認する人にもこの警告が見えます。</p></div>`;
}
function premiumLineHtml(rec) {
  const pc = rec.premium_check;
  if (!pc) return "";
  const remaining = pc.remaining_to_sixty_combined_minutes;
  return `<br><span class="premium-line">割増${pc.provisional ? "（仮）" : ""}: ${esc(premiumCatsText(pc))}`
    + `<br>今月の累計（休日勤務を含めない）合計 ${fmt(pc.month_combined_counted_minutes)}`
    + `（承認済み ${fmt(pc.month_approved_counted_minutes)}／承認待ち ${fmt(pc.month_pending_counted_minutes)}）、`
    + `累計の境目（${fmt(pc.threshold_minutes)}）まで${remaining >= 0 ? `あと${fmt(remaining)}` : `${fmt(-remaining)}超過`}`
    + `<br>週: ${esc(premiumWeekText(pc))}`
    + (pc.break_check && (pc.break_check.placement_warnings || []).length
      ? `<br><span class="tag tag-warn">${esc(pc.break_check.placement_warnings.join("。"))}</span>` : "")
    + (pc.break_check && pc.break_check.short_minutes
      ? `<br><span class="tag tag-warn">休憩が${fmt(pc.break_check.short_minutes)}足りていません`
        + `（この日の合計 実際${fmt(pc.break_check.day_actual_minutes)}・休憩${fmt(pc.break_check.day_break_minutes)}`
        + `・必要${fmt(pc.break_check.required_minutes)}）</span>` : "")
    + `</span>`;
}


// ---- 画面の切り替え（1画面1目的。全部を縦に並べない） ----
const VIEW_IDS = ["summary-section", "input-section", "list-section",
  "approval-section", "orderbook-section", "leavebook-section",
  "logic-section", "basis-section", "payroll-section",
  "history-section", "password-section"];
let currentView = "summary-section";
function showView(id, focus) {
  if (!VIEW_IDS.includes(id)) id = "summary-section";
  if (id === "payroll-section" && me && me.role !== "給与担当") id = "summary-section";
  currentView = id;
  document.querySelectorAll("[data-view]").forEach((el) => {
    el.hidden = el.id !== id;
  });
  document.querySelectorAll("[data-view-link]").forEach((a) => {
    const active = a.dataset.viewLink === id;
    a.classList.toggle("active", active);
    if (active) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  if (location.hash !== "#" + id) history.replaceState(null, "", "#" + id);
  window.scrollTo(0, 0);
  if (focus) {
    const h = document.querySelector("#" + id + " h1, #" + id + " h2");
    if (h) { h.setAttribute("tabindex", "-1"); h.focus({ preventScroll: true }); }
  }
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-view-link], a[href^='#']");
  if (!a) return;
  const id = (a.getAttribute("href") || "").slice(1);
  if (VIEW_IDS.includes(id)) { e.preventDefault(); showView(id, true); }
});

// ---- 入口の「今やること」（判断と次の一手を1つ先出しする） ----
function renderNextAction() {
  const box = $("#next-action");
  if (!box || !me) return;
  const mine = records.filter((r) => r.staff_id === me.id);
  const returned = mine.filter((r) => r.return_reason && r.status !== "取り消し"
    && r.approval && r.approval.step === 0);
  const approveMine = records.filter((r) => r.can_approve);
  const pendingMine = mine.filter((r) => r.status !== "取り消し"
    && r.approval && r.approval.step > 0 && r.approval.step < 4);
  const navCount = $("#nav-approval-count");
  if (navCount) {
    navCount.hidden = !approveMine.length;
    navCount.textContent = approveMine.length ? `${approveMine.length}件` : "";
  }
  let title, text, view, btn;
  const attention = summary.attention || {};
  const closing = summary.closing || {};
  if (attention.reconfirm_count) {
    title = `再確認が必要な記録が${attention.reconfirm_count}件あります`;
    text = "過去の記録の追加・修正で累計が変わった記録です。給与審査の前に確かめてください。";
    view = "approval-section"; btn = "承認画面を開く";
  } else if (attention.leave_expired_count) {
    title = `期限切れの振替・代休が${attention.leave_expired_count}件あります`;
    text = "未消化のまま残っています。確認簿で残りと期限を確かめてください。";
    view = "leavebook-section"; btn = "確認簿を開く";
  } else if (me.role === "給与担当" && closing.unapproved_count) {
    title = `今月の時間外に未承認が${closing.unapproved_count}件あります`;
    text = "このままでは給与CSVは出せません。出す前に締めの状態を確かめてください。";
    view = "payroll-section"; btn = "給与担当の仕事を開く";
  } else if (returned.length) {
    title = `差し戻された記録が${returned.length}件あります`;
    text = "理由を見て直し、もう一度ロジックを確認して確定してください。";
    view = "list-section"; btn = "差し戻しを見る";
  } else if (approveMine.length) {
    title = `あなたが${me.role === "給与担当" ? "審査" : "承認"}する記録が${approveMine.length}件あります`;
    text = "目的と従事事務、割増の内訳を見て判断してください。";
    view = "approval-section"; btn = "承認画面を開く";
  } else if (me.role === "給与担当") {
    title = "審査待ちの記録はありません";
    text = "給与CSVの出力や、職員の登録・設定は「給与担当の仕事」から行えます。";
    view = "payroll-section"; btn = "給与担当の仕事を開く";
  } else if (!mine.length) {
    title = "まず、記録を1件入れてみましょう";
    text = "3つの手順で入れます。開始時間と終了時間、その間の休憩を入れるだけです。割増率は確認画面で見られます。";
    view = "input-section"; btn = "記録を入力する";
  } else if (pendingMine.length) {
    title = `承認待ちの記録が${pendingMine.length}件あります`;
    text = "係長→課長補佐→主務課長→給与審査の順に進みます。新しい記録も入力できます。";
    view = "input-section"; btn = "記録を入力する";
  } else {
    title = "今日の記録を入力しましょう";
    text = "開始時間と終了時間、その間の休憩を入れるだけです。";
    view = "input-section"; btn = "記録を入力する";
  }
  box.innerHTML = `<p class="next-title">${esc(title)}</p>
    <p class="next-text">${esc(text)}</p>
    <button type="button" class="btn btn-main btn-big" data-goto="${view}">${esc(btn)}</button>`;
  box.querySelector("[data-goto]").addEventListener("click", () => showView(view, true));
}

async function refresh() {
  const data = await api("/api/me");
  me = data.me; summary = data.summary;
  trialMode = !!data.trial_mode; trialStaff = data.trial_staff || [];
  renderTrial();
  $("#login-view").hidden = true;
  if (me.must_change_password) {
    $("#password-view").hidden = false;
    $("#app-view").hidden = true;
    $("#user-box").hidden = false;
    $("#user-name").textContent = `${me.name}さん（${me.role}／${me.dept}）`;
    return;
  }
  $("#password-view").hidden = true;
  $("#app-view").hidden = false;
  $("#user-box").hidden = false;
  $("#user-name").textContent = `${me.name}さん（${me.role}／${me.dept}）`;
  $("#payroll-section").hidden = me.role !== "給与担当";
  $("#toc-payroll").hidden = me.role !== "給与担当";
  renderSummary();
  renderBookStaff();
  await loadRecords();
  await loadBooks();
  renderBasis();
  await loadLogic();
  if (me.role === "給与担当") { renderSettings(); await loadStaff(); }
  await loadProxies();
  await loadHistory();
  renderNextAction();
  const dateEl = document.querySelector('#record-form [name="date"]');
  if (dateEl && !dateEl.value && !document.querySelector('#record-form [name="id"]').value) {
    dateEl.value = summary.today; updateDateNote();
  }
  const csvMonth = $("#csv-month");
  if (csvMonth && !csvMonth.value) csvMonth.value = summary.today.slice(0, 7);
  const hashId = location.hash.slice(1);
  showView(VIEW_IDS.includes(hashId) ? hashId : currentView);
}

function renderSummary() {
  const band = $("#band");
  if (summary.band.length) {
    band.innerHTML = "<p>判断が要る状態があります</p>" +
      summary.band.map((b) => `<p>・${esc(b)}</p>`).join("") +
      '<p><a href="#approval-section">承認画面で確かめる</a>／<a href="#list-section">記録の一覧で確かめる</a></p>';
    band.hidden = false;
  } else {
    band.hidden = true;
  }
  const undecidedKeys = summary.undecided_settings;
  const undecided = undecidedKeys.length
    ? `制度の数値の一部（${undecidedKeys.length}項目）が未確定のため、その判定は行っていません。`
    : "";
  $("#summary-note").textContent =
    `今日は${jpDate(summary.today)}（日本時間）です。${undecided}` +
    (me.role === "給与担当" ? "給与担当の画面には、主務課長まで承認された記録（給与審査待ちを含む）だけが出ます。" : "");
  const cardHtml = (p) => `
    <article class="card${p.is_self ? " self" : ""}">
      <h3>${esc(p.staff.name)}さん（${esc(p.staff.dept)}）${p.is_self ? "（あなた）" : ""}</h3>
      <p class="sub">今月の時間外（今日まで）</p>
      <p class="big">${fmt(p.month_overtime_minutes)}</p>
      <dl>
        <dt>内訳</dt><dd>承認済み ${fmt(p.month_overtime_approved_minutes)}／承認待ち ${fmt(p.month_overtime_pending_minutes)}${p.month_overtime_future_minutes ? `／未来の予定 ${fmt(p.month_overtime_future_minutes)}` : ""}</dd>
        <dt>上限</dt><dd>${p.overtime_cap_minutes === null ? "未確定"
          : `${fmt(p.overtime_cap_minutes)}（残り ${fmt(p.overtime_remaining_minutes)}）`}
          ${p.alert_level && p.alert_level !== "通常"
            ? `<span class="tag ${p.alert_level === "超過" ? "tag-alert" : "tag-warn"}">${esc(p.alert_level)}</span>` : ""}</dd>
        <dt>今週の勤務</dt><dd>${p.week_period
          ? `${jpDate(p.week_period[0])}〜${jpDate(p.week_period[1])}のうち今日まで ${fmt(p.week_total_minutes)}（枠との差 ${fmt(p.week_diff_minutes)}）`
          : "未確定（週の起算日）"}</dd>
        <dt>振替・代休</dt><dd>期限が近い ${p.leave_near_ids.length}件／期限切れ ${p.leave_expired_ids.length}件</dd>
        ${me.role === "給与担当" ? "" : `<dt>承認待ち</dt><dd>${p.pending_count}件${p.returned_count ? `（うち差し戻し ${p.returned_count}件）` : ""}</dd>`}
      </dl>
    </article>`;
  const selfPeople = summary.people.filter((p) => p.is_self);
  const otherPeople = summary.people.filter((p) => !p.is_self);
  const compactRow = (p) => `<li><strong>${esc(p.staff.name)}さん</strong>（${esc(p.staff.dept)}）
    今月の時間外 <strong>${fmt(p.month_overtime_minutes)}</strong>
    ／承認待ち ${p.pending_count}件${p.returned_count ? `（差し戻し ${p.returned_count}件）` : ""}
    ／振替・代休 期限が近い ${p.leave_near_ids.length}件・期限切れ ${p.leave_expired_ids.length}件</li>`;
  $("#summary-cards").innerHTML =
    (selfPeople.map(cardHtml).join("") || '<p class="empty">表示できる職員がいません。</p>')
    + (otherPeople.length
      ? `<h3 class="others-head">ほかの職員（${otherPeople.length}人）</h3>
         <ul class="compact-people">${otherPeople.map(compactRow).join("")}</ul>`
      : "");
}

function stampButtons(r) {
  const prog = r.stamp_progress || { stages: [], done: [], missing: [] };
  const mine = r.staff_id === me.id;
  const can = (stage) => {
    if (prog.done.includes(stage) || r.status === "取り消し") return false;
    if (["起票", "従事者確認", "振替確認（本人）"].includes(stage)) return mine;
    if (stage === "未消化分振替確認") return mine || MANAGER_ROLES.includes(me.role);
    return false; // 係長・課長補佐・主務課長・確認・審査は順番承認のボタンで行う
  };
  const btns = prog.missing.filter(can).map((stage) =>
    `<button type="button" class="btn btn-sub btn-small" data-stamp="${esc(stage)}" data-id="${r.id}">「${esc(stage)}」に印を付ける</button>`);
  return `<p class="progress">印の進み具合 ${prog.done.length}／${prog.stages.length}` +
    (prog.missing.length ? `（まだ: ${prog.missing.map(esc).join("、")}）` : "（そろっています）") +
    `</p>` + (btns.length ? `<div class="stamp-btns">${btns.join(" ")}</div>` : "");
}
function purposeHtml(r) {
  if (!["時間外", "振替・代休"].includes(r.kind)) return "";
  return `<br>目的: ${r.purpose ? esc(r.purpose) : '<span class="tag tag-warn">目的の記入なし</span>'}`;
}
function remarksHtml(r) {
  return r.remarks ? `<br>備考: ${esc(r.remarks)}` : "";
}
const MANUAL_CATS = [["A", "勤務日（深夜以外）"], ["B", "勤務日の深夜"],
  ["C", "週休日・休日（深夜以外）"], ["D", "週休日・休日の深夜"],
  ["B_125", "累計の境目を超えた分・勤務日（深夜以外）"], ["B_135", "累計の境目を超えた分・週休日・休日（深夜以外）"],
  ["E_150", "累計の境目を超えた分・勤務日の深夜"], ["E_160", "累計の境目を超えた分・週休日・休日の深夜"],
  ["時刻なし", "時刻なし（区分未定）"]];
function catsText(cats) {
  const e = Object.entries(cats || {});
  const labels = Object.fromEntries(MANUAL_CATS);
  return e.length ? e.map(([k, v]) => `${labels[k] || k} ${fmt(v)}`).join("、") : "なし";
}
function manualHtml(r) {
  const mc = r.manual_correction;
  if (!mc) return "";
  return `<br><span class="tag tag-warn">手修正あり</span>`
    + `<br>システムの計算値: ${esc(catsText(r.system_categories || mc.system_categories))}`
    + `<br>手修正の値: ${esc(catsText(mc.categories))}`
    + (mc.weekly_excess_minutes !== null && mc.weekly_excess_minutes !== undefined
        ? `<br>週の枠を超えた分の対象（手修正）: ${fmt(mc.weekly_excess_minutes)}` : "")
    + `<br>手修正の理由: ${esc(mc.reason || "")}（${esc(mc.by_name || mc.by || "")}さん、${esc(jpDateTime(mc.at))}）`;
}
function approvalHtml(r) {
  const a = r.approval || { label: r.status, approvals: [] };
  const done = (a.approvals || []).map((x) =>
    `${esc(x.stage)}: ${esc(x.by_name || x.by)}${x.proxy_for ? `（${esc(x.proxy_for_name || x.proxy_for)}さんの代理）` : ""}`).join("／");
  return `<br><span class="tag">${esc(a.label)}</span>`
    + (done ? `<br>承認の記録: ${done}` : "")
    + (r.can_approve && r.approve_proxy_for_name
        ? `<br><span class="tag tag-warn">あなたは${esc(r.approve_proxy_for_name)}さんの代理として「${esc(r.approve_stage)}」を承認できます</span>` : "");
}
function recordActions(r) {
  const btns = [];
  const mine = r.staff_id === me.id;
  const step = r.approval ? r.approval.step : 0;
  const editable = mine && r.status === "入力済み" && step === 0;
  if (editable) btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="edit" data-id="${r.id}">直す</button>`);
  if (editable) btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="cancel" data-id="${r.id}">取り消す</button>`);
  if (r.can_approve)
    btns.push(`<button type="button" class="btn btn-main btn-small" data-act="approve" data-id="${r.id}">「${esc(r.approve_stage)}」として${r.approve_stage === "給与審査" ? "審査する" : "承認する"}${r.approve_proxy_for_name ? "（代理）" : ""}</button>`);
  const canReturn = !mine && r.status !== "取り消し" &&
    (r.can_approve || (r.status === "承認済み" &&
      (MANAGER_ROLES.includes(me.role) || me.role === "給与担当")));
  const canManual = !mine && r.kind === "時間外" && r.status !== "取り消し"
    && MANAGER_ROLES.includes(me.role) && step < 3;
  if (canManual)
    btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="manual" data-id="${r.id}">割増区分を手修正する</button>`);
  if (canReturn)
    btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="return" data-id="${r.id}">差し戻す（理由必須）</button>`);
  return btns.join(" ");
}
function renderApproval() {
  const box = $("#approval-list");
  if (!box) return;
  const mine = records.filter((r) => r.can_approve);
  const pending = records.filter((r) => r.status !== "取り消し" &&
    r.approval && r.approval.step < 4)
    .sort((a, b) => (b.can_approve - a.can_approve)
      || String(a.date).localeCompare(String(b.date)));
  const row = (r) => `<tr>
    <td data-label="日付">${esc(r.date)}</td><td data-label="職員">${esc(r.staff_name)}</td>
    <td data-label="内容">${esc(r.kind)}（${esc(r.day_type || "")}）${r.start_time ? ` ${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}` : ""} 実際 ${fmt(r.minutes)}<br>従事事務: ${esc(r.reason || "記入なし")}${purposeHtml(r)}${remarksHtml(r)}${premiumLineHtml(r)}${manualHtml(r)}</td>
    <td data-label="承認の状態">${r.waiting_days !== null && r.waiting_days !== undefined ? `<span class="tag ${r.waiting_days >= 7 ? "tag-warn" : ""}">提出から${r.waiting_days}日</span><br>` : ""}${approvalHtml(r)}${r.needs_reconfirm ? `<br><span class="tag tag-warn">再確認が必要: ${esc(r.reconfirm_reason || "")}</span>` : ""}${r.return_reason ? `<br><span class="tag tag-warn">差し戻しの理由: ${esc(r.return_reason)}</span>` : ""}</td>
    <td data-label="操作" class="no-print">${recordActions(r)}</td></tr>`;
  box.innerHTML =
    (mine.length
      ? `<p class="band">あなたが承認・審査する記録が${mine.length}件あります。</p>`
      : '<p class="empty">いまあなたが承認・審査する記録はありません。承認は係長→課長補佐→主務課長→給与審査の順で、自分の番の記録だけにボタンが出ます。</p>')
    + (pending.length
      ? `<h3>承認の途中・待ちの記録（見られる範囲）</h3>
         <table><thead><tr><th>日付</th><th>職員</th><th>内容</th><th>承認の状態</th><th class="no-print">操作</th></tr></thead>
         <tbody>${pending.map(row).join("")}</tbody></table>`
      : "");
}
async function loadProxies() {
  try {
    const data = await api("/api/proxies");
    const opts = data.staff.map((x) =>
      `<option value="${esc(x.id)}">${esc(x.name)}さん（${esc(x.role)}／${esc(x.dept)}）</option>`).join("");
    $("#proxy-absent").innerHTML = opts;
    $("#proxy-proxy").innerHTML = opts;
    $("#proxy-list").innerHTML = data.proxies.length
      ? `<h3>登録されている不在代理</h3><table>
         <thead><tr><th>不在者</th><th>代理の人</th><th>期間</th><th>理由</th><th>状態</th><th class="no-print">操作</th></tr></thead>
         <tbody>${data.proxies.map((px) => `<tr>
           <td>${esc(px.absent_name)}さん（${esc(px.absent_role)}）</td>
           <td>${esc(px.proxy_name)}さん</td>
           <td>${esc(px.from)}〜${esc(px.to)}</td><td>${esc(px.reason || "")}</td>
           <td>${px.active_today ? '<span class="tag tag-warn">今日、代理が有効です</span>' : "期間外"}</td>
           <td class="no-print"><button type="button" class="btn btn-sub btn-small" data-proxy-delete="${esc(px.id)}">取り消す</button></td>
         </tr>`).join("")}</tbody></table>`
      : '<p class="empty">不在代理の登録はありません。</p>';
  } catch (err) {
    $("#proxy-list").innerHTML = `<p class="error-box">不在代理を読み込めませんでした。${esc(err.message)}</p>`;
  }
}

async function loadRecords() {
  const month = $("#month-filter").value;
  const data = await api("/api/records" + (month ? `?month=${month}` : ""));
  records = data.records;
  $("#print-head").textContent =
    `勤務時間・時間外・振替休日 一覧（対象: ${month || "全期間"}／印刷した人: ${me.name}さん）`;
  if (!records.length) {
    $("#record-list").innerHTML =
      '<p class="empty">記録がまだありません。<a href="#input-section">記録の入力</a>から1件ずつ入力してください。対象の月を変えると、他の月の記録が見えます。</p>';
    renderApproval();
    return;
  }
  $("#record-list").innerHTML = `<table>
    <thead><tr><th>日付</th><th>職員</th><th>種類</th><th>時間</th><th>状態</th><th>期限・残り</th><th>従事事務・目的</th><th class="no-print">操作</th></tr></thead>
    <tbody>${records.map((r) => `<tr>
      <td data-label="日付">${esc(r.date)}</td><td data-label="職員">${esc(r.staff_name)}</td>
      <td data-label="種類">${esc(r.kind)}${r.leave_kind ? `（${esc(r.leave_kind)}）` : ""}${r.holiday_work ? "・休日出勤" : ""}</td>
      <td data-label="時間">${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}<br>` : ""}実際 ${fmt(r.minutes)}${r.break_minutes_total ? `<br>休憩 ${fmt(r.break_minutes_total)}を除く` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います（差 ${fmt(r.order_difference.diff_minutes)}）</span>` : ""}${premiumLineHtml(r)}</td>
      <td data-label="状態"><span class="tag">${esc(r.status)}</span>${approvalHtml(r)}${r.leave_status ? ` <span class="tag ${r.leave_status === "期限切れ" ? "tag-alert" : ""}">${esc(r.leave_status)}</span>` : ""}</td>
      <td data-label="期限・残り">${r.kind === "振替・代休"
        ? (r.deadline ? `期限 ${esc(r.deadline)}` : "期限は未確定") + `／残り ${fmt(r.remaining_minutes)}`
        : ""}</td>
      <td data-label="従事事務・目的">従事事務: ${esc(r.reason || "記入なし")}${purposeHtml(r)}${remarksHtml(r)}${manualHtml(r)}${r.return_reason ? `<br><span class="tag tag-warn">差し戻しの理由: ${esc(r.return_reason)}</span>` : ""}</td>
      <td data-label="操作" class="no-print">${recordActions(r)}${stampButtons(r)}</td></tr>`).join("")}
    </tbody></table>`;
  renderApproval();
}
function fmtHours(min) {
  // 帳票の時間数表示（小数）。内部は分単位の整数のまま
  if (min === null || min === undefined) return "未確定";
  return (min / 60).toFixed(2).replace(/\.?0+$/, "");
}
function stampText(stamps, stage) {
  const s = (stamps || {})[stage];
  return s ? `${esc(s.by_name || s.by)}<br>${esc(jpDate(s.at))}` : "―（まだ）";
}
function renderBookStaff() {
  const sel = $("#book-staff");
  const current = sel.value;
  sel.innerHTML = summary.people.map((p) =>
    `<option value="${esc(p.staff.id)}">${esc(p.staff.name)}さん（${esc(p.staff.dept)}）</option>`).join("");
  if (current && summary.people.some((p) => p.staff.id === current)) sel.value = current;
  if (!$("#book-month").value) $("#book-month").value = summary.today.slice(0, 7);
}
async function loadBooks() {
  const staffId = $("#book-staff").value || me.id;
  const month = $("#book-month").value || summary.today.slice(0, 7);
  const [ob, lb] = await Promise.all([
    api(`/api/orderbook?staff_id=${encodeURIComponent(staffId)}&month=${month}`),
    api(`/api/leavebook?staff_id=${encodeURIComponent(staffId)}&month=${month}`),
  ]);
  renderOrderBook(ob.book);
  renderLeaveBook(lb.book);
}
function catCells(cats) {
  const keys = ["A", "B", "C", "D"];
  const over = (cats["B_125"] || 0) + (cats["B_135"] || 0);
  const overNight = (cats["E_150"] || 0) + (cats["E_160"] || 0);
  return keys.map((k) => `<td class="col-num">${cats[k] ? fmtHours(cats[k]) : ""}</td>`).join("") +
    `<td class="col-num">${over ? fmtHours(over) : ""}</td><td class="col-num">${overNight ? fmtHours(overNight) : ""}</td>`;
}
function renderOrderBook(book) {
  const s = book.staff, exp = s.expense || {};
  const head = `<div class="ledger-head">
    <h3>時間外勤務命令簿【${esc(book.form)}】 ${esc(book.month)}</h3>
    ${book.near_sixty && book.form.endsWith("以下用")
      ? `<p class="band">月の累計が境目（${fmt(book.premium_summary.threshold_minutes)}）に近づいています。境目を超えると超用の形（追加の割増）になります。</p>` : ""}
    <details class="more ledger-meta"><summary>会計・課・氏名・決裁欄を見る</summary>
    <table class="ledger"><tbody>
    <tr><th>会計</th><td>${esc(exp.account || "未記入")}</td><th>款・項・目</th>
      <td>${esc(exp.kan || "―")}・${esc(exp.kou || "―")}・${esc(exp.moku || "―")}</td>
      <th>事業</th><td>${esc(exp.business || "未記入")}</td><th>予算所属</th><td>${esc(exp.budget_dept || "未記入")}</td></tr>
    <tr><th>課</th><td>${esc(s.dept)}</td><th>職員番号</th><td>${esc(s.id)}</td>
      <th>氏名</th><td>${esc(s.name)}</td><th>職</th><td>${esc(s.title || "未記入")}</td></tr>
    <tr><th>決裁</th><td colspan="7">主務課長／課長補佐／係長（各行の印の欄に表示）</td></tr>
    </tbody></table></details>
    ${book.premium_summary ? `<p class="premium-line">割増の確認: 今月の累計（承認済みだけ、休日勤務を含めない）は${fmt(book.premium_summary.cumulative_minutes)}で、累計の境目（${fmt(book.premium_summary.threshold_minutes)}）まで${book.premium_summary.remaining_to_sixty_minutes >= 0 ? `あと${fmt(book.premium_summary.remaining_to_sixty_minutes)}` : `${fmt(-book.premium_summary.remaining_to_sixty_minutes)}超えています`}。<br>パラメータ: ${(book.parameter_text || []).map(esc).join("／")}</p>` : ""}
    </div>`;
  if (!book.rows.length) {
    $("#orderbook").innerHTML = head +
      '<p class="empty">この月の時間外の記録はありません。<a href="#input-section">記録の入力</a>から入力してください。</p>';
    return;
  }
  const catChips = (cats) => {
    const rates = { A: book.parameters.rate_a_percent, B: book.parameters.rate_b_percent,
      C: book.parameters.rate_c_percent, D: book.parameters.rate_d_percent };
    const words = { A: "勤務日（深夜以外）", B: "勤務日の深夜",
      C: "週休日・休日（深夜以外）", D: "週休日・休日の深夜" };
    const chips = Object.keys(rates).filter((k) => cats[k])
      .map((k) => `<span class="cat-chip">${words[k]} ${rates[k]}% ${fmtHours(cats[k])}時間</span>`);
    const over = (cats["B_125"] || 0) + (cats["B_135"] || 0);
    const overNight = (cats["E_150"] || 0) + (cats["E_160"] || 0);
    if (over) chips.push(`<span class="cat-chip">累計の境目を超えた分（深夜以外） ${fmtHours(over)}時間</span>`);
    if (overNight) chips.push(`<span class="cat-chip">累計の境目を超えた分（深夜） ${fmtHours(overNight)}時間</span>`);
    return chips.length ? chips.join(" ") : "区分なし";
  };
  const totalsCard = `<article class="order-card order-totals">
    <h4>合計（承認済み）</h4>
    <p class="order-cats">${catChips(book.totals_approved || {})}</p>
    <p>週の枠を超えた分の対象: ${book.weekly_excess_total === null ? "未確定" : `${fmtHours(book.weekly_excess_total)}時間`}</p>
    <p class="note">承認待ち（仮）: ${catChips(book.totals_pending || {})}。給与CSVには入れません。</p>
    </article>`;
  const cards = book.rows.map((r) => `<article class="order-card">
    <div class="order-card-head">
      <strong>${esc(r.date.slice(5))}（${esc(r.weekday)}）${esc(r.day_type)}</strong>
      <span class="tag">${esc(r.status)}</span>
      <span>累計 ${fmtHours(r.cumulative_minutes)}時間${r.status !== "承認済み" ? "（累計外）" : ""}</span>
    </div>
    <p class="order-actual">実際 ${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}` : "―"}（${fmt(r.minutes)}）</p>
    <p>従事事務: ${esc(r.reason || "記入なし")}${purposeHtml(r)}${manualHtml(r)}</p>
    <p class="order-cats">${catChips(r.categories)}
      <span class="cat-chip">週超 ${r.weekly_excess_minutes === null ? "未確定" : `${fmtHours(r.weekly_excess_minutes)}時間`}</span></p>
    <dl class="order-dl">
      <dt>勤務命令</dt><dd>${r.order_start ? `${esc(r.order_start)}〜${r.order_end_next_day ? "翌日" : ""}${esc(r.order_end)}` : "―"}${r.change_start ? `<br>変更 ${esc(r.change_start)}〜${r.change_end_next_day ? "翌日" : ""}${esc(r.change_end)}` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います（差 ${fmt(r.order_difference.diff_minutes)}）</span>` : ""}<br>命令者 ${esc(r.commander || "―")}／従事者 ${stampText(r.stamps, "従事者確認")}</dd>
      <dt>振替・代休の指定</dt><dd>${r.sub_date ? `${esc(r.sub_date)} ${esc(r.sub_start || "")}〜${esc(r.sub_end || "")}` : "―"}</dd>
      <dt>備考</dt><dd>${(r.breaks || []).map((b) => b.start ? `${esc(b.start)}〜${b.end_next_day ? "翌日" : ""}${esc(b.end)} ${esc(b.note)}` : `${fmt(b.minutes)} ${esc(b.note)}`).join("<br>") || "―"}${remarksHtml(r)}</dd>
      <dt>決裁</dt><dd>係長 ${stampText(r.stamps, "係長")}／課長補佐 ${stampText(r.stamps, "課長補佐")}／主務課長 ${stampText(r.stamps, "主務課長")}</dd>
      ${r.premium_check ? `<dt>週</dt><dd>${r.premium_check.week.known ? `${fmt(r.premium_check.week.total_minutes)}（枠との差 ${fmt(r.premium_check.week.diff_minutes)}）` : "未確定（週の起算日）"}</dd>` : ""}
    </dl>
  </article>`).join("");
  const rows = book.rows.map((r) => `<tr>
    <td class="col-date">${esc(r.date.slice(5))}（${esc(r.weekday)}）<br>${esc(r.day_type)}<br>${esc(r.status)}${r.status !== "承認済み" ? "<br>（累計外）" : ""}<br>累計 ${fmtHours(r.cumulative_minutes)}${r.premium_check ? `<br>週 ${r.premium_check.week.known ? `${fmt(r.premium_check.week.total_minutes)}（枠との差 ${fmt(r.premium_check.week.diff_minutes)}）` : "未確定（週の起算日）"}` : ""}</td>
    <td class="col-reason">従事事務: ${esc(r.reason || "記入なし")}${purposeHtml(r)}${manualHtml(r)}</td>
    <td class="col-order">実際 ${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}` : "―"}（${fmt(r.minutes)}）<br>命令 ${r.order_start ? `${esc(r.order_start)}〜${r.order_end_next_day ? "翌日" : ""}${esc(r.order_end)}` : "―"}${r.change_start ? `<br>変更 ${esc(r.change_start)}〜${r.change_end_next_day ? "翌日" : ""}${esc(r.change_end)}` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います（差 ${fmt(r.order_difference.diff_minutes)}）</span>` : ""}<br>命令者 ${esc(r.commander || "―")}<br>従事者 ${stampText(r.stamps, "従事者確認")}</td>
    ${catCells(r.categories)}
    <td class="col-num">${r.weekly_excess_minutes === null ? "未確定" : fmtHours(r.weekly_excess_minutes)}</td>
    <td class="col-sub">${r.sub_date ? `${esc(r.sub_date)}<br>${esc(r.sub_start || "")}〜${esc(r.sub_end || "")}` : "―"}</td>
    <td class="col-note">${(r.breaks || []).map((b) => b.start ? `${esc(b.start)}〜${b.end_next_day ? "翌日" : ""}${esc(b.end)} ${esc(b.note)}` : `${fmt(b.minutes)} ${esc(b.note)}`).join("<br>") || "―"}${remarksHtml(r)}</td>
    <td class="col-stamp">係長 ${stampText(r.stamps, "係長")}<br>課長補佐 ${stampText(r.stamps, "課長補佐")}<br>主務課長 ${stampText(r.stamps, "主務課長")}</td>
  </tr>`).join("");
  $("#orderbook").innerHTML = head
    + `<div class="order-cards">${totalsCard}${cards}</div>`
    + `<details class="more ledger-details"><summary>帳票の表を見る（印刷・PDFと同じ形）</summary>
    <div class="ledger-wrap"><table class="ledger ledger-order">
    <thead><tr><th>日付・区分<br>状態・累計</th><th>従事事務の内容<br>時間外の目的</th><th>実際・勤務命令・変更<br>命令者・従事者</th>
    <th>A<br>${book.parameters.rate_a_percent}%</th><th>B<br>${book.parameters.rate_b_percent}%</th><th>C<br>${book.parameters.rate_c_percent}%</th><th>D<br>${book.parameters.rate_d_percent}%</th>
    <th>B<br>境目超・通常<br>${book.parameters.rate_over_normal_percent}%</th><th>E<br>境目超・深夜<br>${book.parameters.rate_over_night_percent}%</th>
    <th>週超<br>${book.parameters.weekly_excess_rate_percent / 100}対象</th><th>振替・代休<br>の指定</th>
    <th>備考（休憩・休息等／自由記入）</th><th>決裁</th></tr></thead>
    <tbody>${rows}</tbody>
    <tfoot>
    <tr><th colspan="3">合計（承認済み。時間数）</th>${catCells(book.totals_approved || {})}
    <td>${book.weekly_excess_total === null ? "未確定" : fmtHours(book.weekly_excess_total)}</td>
    <td colspan="3">起票・確認・審査は各行の印と履歴で確認できます</td></tr>
    <tr><th colspan="3">承認待ち（仮の区分。給与CSVには入れません）</th>${catCells(book.totals_pending || {})}
    <td colspan="3"></td></tr>
    </tfoot>
    </table></div></details>
    <p class="note">累計は承認済みだけ（休日勤務を含めない）。承認前は仮の区分です。</p>`;
}

function renderLeaveBook(book) {
  const s = book.staff;
  const nextDeadline = book.rows.filter((r) => r.deadline && r.balance_minutes > 0)
    .map((r) => r.deadline).sort()[0];
  const head = `<div class="ledger-head"><h3>振替等命令（代休日指定）確認簿 ${esc(book.month)}</h3>
    <p class="big">あと取れる振替・代休は ${fmt(book.undigested_minutes)}${nextDeadline ? `（いちばん近い期限 ${jpDate(nextDeadline)}）` : "（期限は未確定）"}</p>
    <table class="ledger"><tbody><tr>
    <th>所属（係）</th><td>${esc(s.dept)}</td><th>職</th><td>${esc(s.title || "未記入")}</td>
    <th>氏名</th><td>${esc(s.name)}</td>
    <th>前月までの未消化分（繰り越し）</th><td>${fmtHours(book.carryover_minutes)}時間</td>
    <th>未消化分 合計</th><td>${fmtHours(book.undigested_minutes)}時間</td>
    </tr></tbody></table></div>`;
  if (!book.rows.length) {
    $("#leavebook").innerHTML = head +
      '<p class="empty">この月の振替・代休の記録はありません。休日出勤をしたら、<a href="#input-section">記録の入力</a>で振替・代休として入力してください。</p>';
    return;
  }
  const rows = book.rows.map((r) => `<tr>
    <td>${esc(r.commander || "―")}</td>
    <td>${esc(r.date)}<br>実際 ${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}` : "―"}${r.order_start ? `<br>命令 ${esc(r.order_start)}〜${r.order_end_next_day ? "翌日" : ""}${esc(r.order_end)}` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います</span>` : ""}<br>従事事務: ${esc(r.reason || "記入なし")}${purposeHtml(r)}${remarksHtml(r)}</td>
    <td>${fmtHours(r.minutes)}</td><td>${fmtHours(r.work_cumulative)}</td>
    <td>${esc(r.leave_kind)}<br>${r.taken_date ? esc(r.taken_date) : "未取得"}${
      r.taken_start ? `<br>${esc(r.taken_start)}〜${r.taken_end_next_day ? "翌日" : ""}${esc(r.taken_end)}` : ""}</td>
    <td>${fmtHours(r.taken_minutes || 0)}</td><td>${fmtHours(r.taken_cumulative)}</td>
    <td>${fmt(r.balance_minutes)}<br>（${fmtHours(r.balance_minutes)}時間）</td>
    <td>${stampText(r.stamps, "振替確認（本人）")}</td>
    <td>${stampText(r.stamps, "未消化分振替確認")}</td>
    <td>課長 ${stampText(r.stamps, "主務課長")}<br>課長補佐 ${stampText(r.stamps, "課長補佐")}<br>係長 ${stampText(r.stamps, "係長")}</td>
    <td>${esc(r.leave_status || "")}${r.deadline ? `<br>期限 ${esc(r.deadline)}` : "<br>期限は未確定"}</td>
  </tr>`).join("");
  $("#leavebook").innerHTML = head + `<div class="ledger-wrap"><table class="ledger">
    <thead><tr><th>命令者</th><th>勤務 日付・時間</th><th>時間数</th><th>累計</th>
    <th>振替 日付・時間</th><th>時間数</th><th>累計</th><th>差引時間数</th>
    <th>振替確認（本人）</th><th>未消化分振替確認</th><th>決裁検印</th><th>状態・期限</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}


async function loadLogic() {
  try {
    const data = await api("/api/premium-logic");
    renderLogic(data.logic);
  } catch (err) {
    $("#logic-box").innerHTML =
      `<p class="error-box">割増ロジックの表を読み込めませんでした。${esc(err.message)}</p>`;
  }
}
function renderLogic(logic) {
  const baseRows = logic.base_rows.map((r) => `<tr>
    <td class="rate">${r.rate_percent === null ? "読み方" : `${r.rate_percent}%`}</td>
    <td>${esc(r.label)}</td><td>${esc(r.scene)}</td>
    <td>${esc(r.test)}</td></tr>`).join("");
  const weeklyRows = logic.weekly_scenes.map((w) => `<tr>
    <td>${esc(w.label)}</td>
    <td class="rate">+${w.rate_percent}%（${w.rate_percent / 100}）</td>
    <td>${esc(w.example)}</td><td>${esc(w.test)}</td></tr>`).join("");
  const matrixRows = (logic.matrix || []).map((m) => `<tr>
    <td>${esc(m.day_type)}</td><td>${esc(m.band)}</td><td>${esc(m.cumulative)}</td>
    <td>${esc(m.week)}</td><td class="rate">${esc(m.rate_text)}</td>
    <td>${esc(m.test)}</td></tr>`).join("");
  $("#logic-box").innerHTML = `
    <h3>100%と割増率の読み方（まずここ）</h3>
    <table><thead><tr><th>率</th><th>何の分</th><th>当てはまる場面</th><th>確かめるテスト</th></tr></thead>
    <tbody>${baseRows}</tbody></table>
    <details class="more"><summary>場面当てはめ表の全24マスを見る（区分 × 通常/深夜 × 累計 × 週）</summary>
    <table><thead><tr><th>区分</th><th>時間帯</th><th>月の累計</th><th>週の合計</th><th>当てはまる率</th><th>確かめるテスト</th></tr></thead>
    <tbody>${matrixRows}</tbody></table>
    <h3>週の合計で重なる割増</h3>
    <table><thead><tr><th>場面</th><th>追加の割増</th><th>具体例</th><th>確かめるテスト</th></tr></thead>
    <tbody>${weeklyRows}</tbody></table></details>`;
}

function renderBasis() {
  const leaveBasis = records.filter((r) => r.kind === "振替・代休")
    .map((r) => `<li>${esc(r.staff_name)}さん ${jpDate(r.date)} の休日出勤：${esc(r.deadline_basis || "")}</li>`).join("");
  const params = premiumParams();
  const perRecord = records.filter((r) => r.kind === "時間外")
    .map((r) => `<li>${esc(r.staff_name)}さん ${jpDate(r.date)}: ${esc(premiumCatsText(r.premium_check || {}))}（${esc(r.approval ? r.approval.label : r.status)}）</li>`).join("");
  $("#basis-box").innerHTML = `
    <p class="note">実際の時間＝終了−開始−休憩。深夜の境目（${nightText(params)}）で分けて数えます。</p>
    <table><thead><tr><th>区分</th><th>通常</th><th>深夜（${nightText(params)}）</th></tr></thead>
    <tbody>
    <tr><td>勤務日</td><td>勤務日（深夜以外）${params.rate_a_percent}%</td><td>勤務日の深夜${params.rate_b_percent}%</td></tr>
    <tr><td>週休日・休日</td><td>週休日・休日（深夜以外）${params.rate_c_percent}%</td><td>週休日・休日の深夜${params.rate_d_percent}%</td></tr>
    <tr><td>累計が${fmt(params.cumulative_threshold_minutes)}を超えた分</td><td>${params.rate_over_normal_percent}%</td><td>${params.rate_over_night_percent}%</td></tr>
    </tbody></table>
    <p class="note">累計は承認済みだけ（休日勤務を含めない）。翌日の区分の扱いは未確定です。</p>
    ${perRecord ? `<details class="more"><summary>記録ごとの区分の内訳を見る</summary><ul>${perRecord}</ul></details>` : ""}
    ${leaveBasis ? `<details class="more"><summary>振替・代休の期限の根拠を見る</summary><ul>${leaveBasis}</ul></details>` : ""}`;
}

function renderSettings() {
  $("#settings-fields").innerHTML = Object.entries(summary.settings).map(([key, v]) => `
    <details class="more setting-item"><summary>${esc(SETTING_LABELS[key] || key)}：${esc(settingValueText(key, v.value))}</summary>
      ${key in PREMIUM_DEFAULTS ? '<p class="note">割増パラメータ。空欄にはできません。</p>' : ""}
      <label>値（未確定なら空欄）<input name="${key}_value" value="${v.value === null ? "" : esc(v.value)}"></label>
      <label>根拠の出典<input name="${key}_source" value="${esc(v.source)}"></label>
      <label>適用日（年-月-日）<input name="${key}_effective" inputmode="numeric" placeholder="例: 2026-12-12" value="${esc(v.effective || "")}"></label>
    </details>`).join("");
}

async function loadStaff() {
  const data = await api("/api/staff");
  $("#staff-list").innerHTML = data.staff.map((s) => {
    const e = s.expense || {};
    return `<details class="more staff-item"><summary>${esc(s.name)}さん（${esc(s.role)}／${esc(s.dept)}）${s.active ? "" : "・無効"}</summary>
      <div class="row">
      <label>所属<input id="dept-${esc(s.id)}" value="${esc(s.dept)}"></label>
      <label>職<input id="title-${esc(s.id)}" value="${esc(s.title || "")}"></label>
      <label>会計<input id="exp-account-${esc(s.id)}" value="${esc(e.account || "")}"></label>
      <label>款<input id="exp-kan-${esc(s.id)}" value="${esc(e.kan || "")}"></label>
      <label>項<input id="exp-kou-${esc(s.id)}" value="${esc(e.kou || "")}"></label>
      <label>目<input id="exp-moku-${esc(s.id)}" value="${esc(e.moku || "")}"></label>
      <label>事業<input id="exp-business-${esc(s.id)}" value="${esc(e.business || "")}"></label>
      <label>予算所属<input id="exp-budget-${esc(s.id)}" value="${esc(e.budget_dept || "")}"></label>
      <button type="button" class="btn btn-sub btn-small" data-profile="${esc(s.id)}">修正する</button>
      ${s.id !== me.id ? `<button type="button" class="btn btn-sub btn-small" data-reset="${esc(s.id)}">合言葉を初期化する</button>` : ""}
      ${s.id !== me.id ? `<button type="button" class="btn btn-sub btn-small" data-active="${esc(s.id)}" data-next="${s.active ? "0" : "1"}">${s.active ? "無効にする" : "有効に戻す"}</button>` : ""}
      </div>
      <p class="note">${s.is_sample ? "架空のサンプル職員です。" : ""}${s.active ? "" : "無効になっています（ログインできません）。"}${s.must_change_password ? "合言葉の変更待ちです。" : ""}</p>
      </details>`;
  }).join("");
}

let historyCache = [];
async function loadHistory() {
  const data = await api("/api/history");
  historyCache = data.history;
  renderHistory();
}
function renderHistory() {
  const q = ($("#history-filter").value || "").trim();
  const items = historyCache.slice().reverse()
    .filter((h) => !q || `${h.actor_name} ${h.content}`.includes(q));
  $("#history-list").innerHTML = items.length
    ? "<ul>" + items.map((h) =>
        `<li>${esc(jpDateTime(h.at))} ${esc(h.actor_name)}さん：${esc(h.content)}</li>`).join("") + "</ul>"
    : '<p class="empty">当てはまる変更の履歴はありません。</p>';
}
$("#history-filter").addEventListener("input", renderHistory);

function updateDateNote() {
  const note = $("#date-note"); if (!note) return;
  const el = $("#record-form").elements;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(el.date.value || "");
  if (!m) { note.textContent = "日付を入れると、曜日とその日の記録がここに出ます。"; return; }
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  const weekday = "日月火水木金土"[d.getDay()];
  const same = records.filter((r) => me && r.staff_id === me.id
    && r.date === el.date.value && r.status !== "取り消し"
    && r.id !== el.id.value);
  const when = summary ? (el.date.value === summary.today ? "今日"
    : el.date.value > summary.today ? "未来の日付" : "過去の日付") : "";
  note.textContent = `${jpDate(el.date.value)}（${weekday}曜日・${when}）です。`
    + (same.length
      ? `この日には既に${same.length}件の記録があります（${same.map((r) => `${r.kind} ${r.start_time || ""}〜${r.end_time || ""}・${r.approval ? r.approval.label : r.status}`).join("／")}）。時間が重なる記録は二重に数えません。`
      : "この日の記録はまだありません。")
    + (kindValue() !== "振替・代休" && summary && el.date.value > summary.today
      ? " 未来の実績は入力できません。" : "");
}
function kindValue() {
  const checked = document.querySelector('#record-form [name="kind"]:checked');
  return checked ? checked.value : "勤務日";
}
let currentStep = 1;
let dayTypeTouched = false;
function syncConditionalTimes() {
  const el = $("#record-form").elements;
  const crosses = el.start_time.value && el.end_time.value
    && el.end_time.value < el.start_time.value;
  if (crosses) el.end_next_day.checked = true;
  $("#end-next-day-box").hidden = !(crosses || el.end_next_day.checked);
  const breakCrosses = el.break_start.value && el.break_end.value
    && el.break_end.value < el.break_start.value;
  if (breakCrosses) el.break_end_next_day.checked = true;
  $("#break-next-day-box").hidden = !(breakCrosses || el.break_end_next_day.checked);
}
function stepError(message, fieldName) {
  const box = $("#step-error");
  box.textContent = message; box.hidden = !message;
  document.querySelectorAll('#record-form [aria-invalid="true"]')
    .forEach((e) => e.removeAttribute("aria-invalid"));
  if (message && fieldName) {
    const field = document.querySelector(`#record-form [name="${fieldName}"]`);
    if (field) { field.setAttribute("aria-invalid", "true"); field.focus(); }
  }
  return !message;
}
function validateStep(step) {
  const el = $("#record-form").elements;
  if (step === 1) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(el.date.value || ""))
      return stepError("日付を「年-月-日」で入れてください。例: 2026-12-12", "date");
    if (kindValue() !== "勤務日" && !(el.reason.value || "").trim())
      return stepError("従事事務の内容（何をしたか）を入れてください。承認する人の判断材料になります。例: 提出物の作成", "reason");
    if (kindValue() !== "勤務日" && !(el.purpose.value || "").trim())
      return stepError("時間外・休日出勤の目的（なぜ必要か）を入れてください。例: 期限のある提出物のため", "purpose");
    if (summary && kindValue() !== "振替・代休" && el.date.value > summary.today)
      return stepError("未来の日付の実績は入力できません。勤務した日に入れてください。", "date");
    if (kindValue() === "振替・代休" && el.day_type.value === "勤務日")
      return stepError("振替・代休は週休日・休日に出勤した記録です。その日の区分を直してください。", "day_type");
    if (kindValue() === "勤務日" && el.day_type.value !== "勤務日")
      return stepError("週休日・休日に出勤した記録は、種類を「振替・代休」にしてください。", "day_type");
  }
  if (step === 2) {
    if (!el.start_time.value)
      return stepError("開始時間を入れてください。", "start_time");
    if (!el.end_time.value)
      return stepError("終了時間を入れてください。", "end_time");
    if (!el.end_next_day.checked && el.end_time.value <= el.start_time.value)
      return stepError("終了時間が開始時間より前です。日をまたぐ場合は「終了は翌日です」に印を付けてください。", "end_time");
    if ((el.break_start.value && !el.break_end.value)
        || (!el.break_start.value && el.break_end.value))
      return stepError("休憩は開始と終了の両方を入れるか、両方とも空欄にしてください。", el.break_start.value ? "break_end" : "break_start");
    if (el.break_start.value && !el.break_end_next_day.checked
        && el.break_end.value <= el.break_start.value)
      return stepError("休憩の終了が開始より前です。日をまたぐ場合は印を付けてください。", "break_end");
    if (treatmentValue() === "振替") {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(el.planned_date.value || ""))
        return stepError("振替の場合は、代わりに休む日を選んでください。", "planned_date");
      if (!(el.commander.value || "").trim())
        return stepError("振替を命じた命令者を入れてください。本人は確認する立場です。", "commander");
      if ((el.sub_start.value && !el.sub_end.value)
          || (!el.sub_start.value && el.sub_end.value))
        return stepError("休む時間は開始と終了の両方を入れるか、両方とも空欄にしてください。", "sub_start");
    }
  }
  return stepError("");
}
function renderStepSummary() {
  const el = $("#record-form").elements;
  const breakText = el.break_start.value
    ? `${el.break_start.value}〜${el.break_end_next_day.checked ? "翌日" : ""}${el.break_end.value}`
    : (el.break_length.value ? `${el.break_length.value}分` : "なし");
  $("#step-summary").innerHTML = `<dl>
    <dt>記録</dt><dd>${esc(kindValue())}・${esc(el.date.value)}（${esc(el.day_type.value)}）</dd>
    <dt>内容</dt><dd>従事事務: ${esc(el.reason.value || "記入なし")}${kindValue() !== "勤務日" ? `<br>目的: ${esc(el.purpose.value || "記入なし")}` : ""}</dd>
    <dt>時間</dt><dd>${esc(el.start_time.value)}〜${el.end_next_day.checked ? "翌日" : ""}${esc(el.end_time.value)}、休憩 ${esc(breakText)}</dd>
    <dt>扱い</dt><dd>${esc(treatmentValue())}${treatmentValue() === "振替" ? `（代わりに休む日 ${esc(el.planned_date.value || "未選択")}、命令者 ${esc(el.commander.value || "未記入")}）` : "（割増の計算に入ります）"}</dd>
    </dl>
    <p class="note" id="step-summary-note">${esc($("#actual-note").textContent)}</p>
    <div class="row">
      <button type="button" class="btn btn-sub btn-small" data-step-go="1">1を直す</button>
      <button type="button" class="btn btn-sub btn-small" data-step-go="2">2を直す</button>
    </div>`;
  document.querySelectorAll("#step-summary [data-step-go]").forEach((b) =>
    b.addEventListener("click", () => showStep(Number(b.dataset.stepGo), true)));
}
function showStep(step, focus) {
  currentStep = step;
  document.querySelectorAll("[data-step-panel]").forEach((panel) => {
    panel.hidden = Number(panel.dataset.stepPanel) !== step;
  });
  document.querySelectorAll(".step-progress [data-step-go]").forEach((b) => {
    const n = Number(b.dataset.stepGo);
    b.classList.toggle("active", n === step);
    b.classList.toggle("done", n < step);
    if (n === step) b.setAttribute("aria-current", "step");
    else b.removeAttribute("aria-current");
  });
  if (step === 3) renderStepSummary();
  window.scrollTo(0, 0);
  if (focus) {
    const h = document.querySelector(`[data-step-panel="${step}"] .step-head`);
    if (h) { h.setAttribute("tabindex", "-1"); h.focus({ preventScroll: true }); }
  }
}
function treatmentValue() {
  const checked = document.querySelector('#record-form [name="treatment"]:checked');
  return checked ? checked.value : "通常の時間外";
}
function syncTreatment() {
  const kind = kindValue();
  const box = $("#treatment-box");
  if (box) box.hidden = kind === "勤務日";
  if (kind === "振替・代休") {
    const r = document.querySelector('#record-form [name="treatment"][value="振替"]');
    if (r) r.checked = true;
  }
  const rest = $("#rest-day-box");
  if (rest) rest.hidden = treatmentValue() !== "振替";
}
function syncKindFields() {
  const kind = kindValue();
  syncTreatment();
  document.querySelectorAll("#record-form [data-kind]").forEach((el) => {
    // data-kind="時間外 振替・代休" のように複数書ける
    el.hidden = !el.dataset.kind.split(" ").includes(kind);
  });
  $("#actual-legend").textContent =
    { "勤務日": "実際に働いた時間（通常勤務）",
      "時間外": "実際に働いた時間（時間外）",
      "振替・代休": "実際に働いた時間（休日出勤）" }[kind];
  updateActualNote();
}

document.querySelectorAll('#record-form [name="kind"]').forEach((radio) =>
  radio.addEventListener("change", () => { syncKindFields(); stepError(""); }));
document.querySelectorAll('#record-form [name="treatment"]').forEach((radio) =>
  radio.addEventListener("change", () => { syncTreatment(); updateActualNote(); stepError(""); }));
syncKindFields();
showStep(1);
$("#step-next").addEventListener("click", () => {
  if (validateStep(1)) showStep(2, true);
});
$("#step-next-2").addEventListener("click", () => {
  syncConditionalTimes(); updateActualNote();
  if (validateStep(2)) showStep(3, true);
});
document.querySelectorAll("[data-step-back]").forEach((b) =>
  b.addEventListener("click", () => { stepError(""); showStep(Number(b.dataset.stepBack), true); }));
document.querySelectorAll(".step-progress [data-step-go]").forEach((b) =>
  b.addEventListener("click", () => {
    const target = Number(b.dataset.stepGo);
    if (target < currentStep) { stepError(""); showStep(target, true); return; }
    for (let s = currentStep; s < target; s++) {
      if (!validateStep(s)) { showStep(s); return; }
    }
    showStep(target, true);
  }));
document.querySelector('#record-form [name="date"]').addEventListener("input", updateDateNote);
document.querySelector('#record-form [name="date"]').addEventListener("change", (e) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(e.target.value || "");
  if (!m || dayTypeTouched) return;
  const day = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])).getDay();
  const el = $("#record-form").elements;
  el.day_type.value = (day === 0 || day === 6) ? "週休日" : "勤務日";
  $("#day-type-hint").textContent =
    `日付から「${el.day_type.value}」を自動で選びました。祝日などは直してください。`;
  updateActualNote(); updateDateNote();
});
document.querySelector('#record-form [name="day_type"]').addEventListener("change", () => {
  dayTypeTouched = true;
});
["start_time", "end_time", "end_next_day", "break_start", "break_end",
 "break_end_next_day"].forEach((name) => {
  document.querySelector(`#record-form [name="${name}"]`)
    .addEventListener("change", syncConditionalTimes);
});
syncConditionalTimes();

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    await api("/api/login", { id: f.get("id"), password: f.get("password") });
    $("#login-error").hidden = true;
    currentView = "summary-section"; history.replaceState(null, "", "#summary-section");
    await refresh();
  } catch (err) {
    const el = $("#login-error"); el.textContent = err.message; el.hidden = false;
  }
});
$("#logout-btn").addEventListener("click", async () => {
  await api("/api/logout", {}); location.reload();
});
$("#reload-btn").addEventListener("click", () => refresh().catch((e) => showError(e.message)));
$("#month-filter").addEventListener("change", () => loadRecords().catch((e) => showError(e.message)));
$("#print-btn").addEventListener("click", () => printOnly("list-section"));

let pendingBody = null;
$("#record-form").addEventListener("submit", async (e) => {
  e.preventDefault(); showError(""); showMessage("");
  for (const s of [1, 2]) {
    if (!validateStep(s)) { showStep(s); return; }
  }
  const f = new FormData(e.target);
  const breaks = [];
  if (f.get("break_start") || f.get("break_end")) {
    breaks.push({ start: f.get("break_start") || null,
                  end: f.get("break_end") || null,
                  end_next_day: f.get("break_end_next_day") === "on",
                  note: f.get("break_note") || "" });
  }
  if (f.get("break2_start") || f.get("break2_end")) {
    breaks.push({ start: f.get("break2_start") || null,
                  end: f.get("break2_end") || null,
                  end_next_day: f.get("break2_end_next_day") === "on",
                  note: f.get("break_note") || "" });
  } else if (!breaks.length && f.get("break_length")) {
    breaks.push({ minutes: Number(f.get("break_length")),
                  note: f.get("break_note") || "" });
  }
  const body = {
    id: f.get("id") || undefined, kind: f.get("kind"), date: f.get("date"),
    start_time: f.get("start_time") || null, end_time: f.get("end_time") || null,
    end_next_day: f.get("end_next_day") === "on",
    breaks,
    reason: f.get("reason"), purpose: f.get("purpose") || "",
    remarks: f.get("remarks") || "",
    holiday_work: f.get("holiday_work") === "on",
    leave_kind: f.get("leave_kind"),
    planned_date: f.get("planned_date") || null,
    taken_date: f.get("taken_date") || null,
    taken_break_minutes: Number(f.get("taken_break_minutes") || 0),
    day_type: f.get("day_type"), next_day_type: f.get("next_day_type") || null, commander: f.get("commander"),
    order_start: f.get("order_start") || null, order_end: f.get("order_end") || null,
    order_end_next_day: f.get("order_end_next_day") === "on",
    change_start: f.get("change_start") || null, change_end: f.get("change_end") || null,
    change_end_next_day: f.get("change_end_next_day") === "on",
    worker_confirmed: f.get("worker_confirmed") === "on",
    treatment: f.get("treatment") || "通常の時間外",
    sub_date: (f.get("treatment") === "振替" ? f.get("planned_date") : null) || null,
    sub_start: f.get("sub_start") || null,
    sub_end: f.get("sub_end") || null,
    sub_end_next_day: f.get("sub_end_next_day") === "on",
    taken_start: f.get("taken_start") || null, taken_end: f.get("taken_end") || null,
    taken_end_next_day: f.get("taken_end_next_day") === "on",
  };
  try {
    // まず保存せずにロジック確認画面を出す。OKで確定、戻って直すこともできる
    const res = await api("/api/records/preview", body);
    pendingBody = body;
    const pv = res.preview, rec = pv.record;
    const rows = pv.timeline.map((t) => `<tr>
      <td>${esc(t.start)}〜${esc(t.end)}</td><td>${esc(t.kind)}</td>
      <td>${esc(t.scene)}</td><td class="rate">${esc(t.rate_text)}</td>
      <td>${fmt(t.minutes)}</td></tr>`).join("");
    const panel = $("#confirm-panel");
    panel.innerHTML = `<h3>ロジック確認（まだ確定していません）</h3>
      <p>${jpDate(rec.date)}の${esc(rec.kind)}（区分は${esc(rec.day_type)}、従事事務: ${esc(rec.reason || "記入なし")}${["時間外", "振替・代休"].includes(rec.kind) ? `、目的: ${esc(rec.purpose || "記入なし")}` : ""}${rec.remarks ? `、備考: ${esc(rec.remarks)}` : ""}）。
      ${esc(rec.start_time)}〜${rec.end_next_day ? "翌日" : ""}${esc(rec.end_time)}、実際の時間は${fmt(rec.minutes)}です。
      時間帯ごとに、場面と割増率を確認してください。</p>
      ${breakCheckHtml(pv.break_check)}
      <table><thead><tr><th>時間帯</th><th>勤務／休憩</th><th>場面</th><th>割増率</th><th>長さ</th></tr></thead>
      <tbody>${rows}</tbody></table>
      <p class="note">パラメータ: ${pv.parameter_text.map(esc).join("／")}。累計の起点は${fmt(pv.cumulative_before_minutes)}。週: ${esc(premiumWeekText(pv.premium_check))}</p>
      <div class="row">
        <button type="button" class="btn btn-main" id="confirm-ok">OK、確定する</button>
        <button type="button" class="btn btn-sub" id="confirm-back">戻って直す</button>
      </div>`;
    panel.hidden = false;
    $("#record-form").hidden = true;
    window.scrollTo(0, 0);
    panel.querySelector("h3").setAttribute("tabindex", "-1");
    panel.querySelector("h3").focus({ preventScroll: true });
    $("#confirm-back").addEventListener("click", () => {
      panel.hidden = true; pendingBody = null;
      $("#record-form").hidden = false;
      showStep(3, true);
      showMessage("入力に戻りました。直してから、もう一度ロジックを確認してください。まだ保存されていません。");
    });
    $("#confirm-ok").addEventListener("click", async () => {
      try {
        const saved = await api(pendingBody.id ? "/api/records/update" : "/api/records", pendingBody);
        const wasEdit = !!pendingBody.id;
        pendingBody = null; panel.hidden = true;
        const form = $("#record-form");
        form.reset(); form.elements.id.value = "";
        $("#record-submit").textContent = "ロジックを確認する";
        document.querySelectorAll("[data-cancel-edit]").forEach((b) => { b.hidden = true; });
        dayTypeTouched = false; syncKindFields(); syncConditionalTimes(); updateActualNote(); showStep(1);
        await refresh();
        showMessage(wasEdit ? "記録を直して確定しました。下で割増状態を確認してください。"
                            : "記録を確定しました。下で割増状態を確認してください。承認は係長→課長補佐→主務課長→給与審査の順に進みます。");
        const result = $("#premium-result");
        result.innerHTML = premiumHtml(saved.record,
          wasEdit ? "直した記録の割増状態（本人の確認用）" : "確定した記録の割増状態（本人の確認用）");
        result.innerHTML += `<div class="row next-row">
          <button type="button" class="btn btn-main" id="result-to-list">記録の一覧で確かめる</button>
          <button type="button" class="btn btn-sub" id="result-continue">続けて入力する</button>
          <button type="button" class="btn btn-sub" id="result-to-summary">入口へ戻る</button></div>`;
        result.hidden = false;
        window.scrollTo(0, 0);
        $("#result-to-list").addEventListener("click", () => showView("list-section", true));
        $("#result-to-summary").addEventListener("click", () => showView("summary-section", true));
        $("#result-continue").addEventListener("click", () => {
          result.hidden = true;
          $("#record-form").hidden = false;
          showStep(1, true);
        });
      } catch (err) { showError(err.message); }
    });
  } catch (err) { showError(err.message); }
});
document.querySelectorAll("[data-cancel-edit]").forEach((btn) =>
  btn.addEventListener("click", () => {
    const form = $("#record-form"); form.reset(); form.elements.id.value = "";
    $("#record-submit").textContent = "ロジックを確認する";
    document.querySelectorAll("[data-cancel-edit]").forEach((b) => { b.hidden = true; });
    dayTypeTouched = false; syncKindFields(); syncConditionalTimes(); updateActualNote();
    stepError(""); showStep(1, true);
  }));

async function handleRecordClick(e) {
  const stampBtn = e.target.closest("button[data-stamp]");
  if (stampBtn) {
    showError(""); showMessage("");
    try {
      await api("/api/records/stage", { id: stampBtn.dataset.id, stage: stampBtn.dataset.stamp });
      showMessage(`「${stampBtn.dataset.stamp}」に印を付けました。`);
      await refresh();
    } catch (err) { showError(err.message); }
    return;
  }
  const btn = e.target.closest("button[data-act]");
  if (!btn) return;
  const r = records.find((x) => x.id === btn.dataset.id);
  showError(""); showMessage("");
  try {
    if (btn.dataset.act === "edit") {
      const form = $("#record-form");
      form.elements.id.value = r.id; form.elements.kind.value = r.kind;
      form.elements.date.value = r.date;
      form.elements.start_time.value = r.start_time || "";
      form.elements.end_time.value = r.end_time || "";
      form.elements.end_next_day.checked = !!r.end_next_day;
      form.elements.reason.value = r.reason || "";
      form.elements.purpose.value = r.purpose || "";
      form.elements.remarks.value = r.remarks || "";
      if (r.leave_kind) form.elements.leave_kind.value = r.leave_kind;
      form.elements.planned_date.value = r.planned_date || r.sub_date || "";
      const treatment = (r.kind === "振替・代休" || r.sub_date || r.planned_date)
        ? "振替" : "通常の時間外";
      document.querySelectorAll('#record-form [name="treatment"]').forEach((x) => {
        x.checked = x.value === treatment;
      });
      form.elements.taken_date.value = r.taken_date || "";
      form.elements.taken_break_minutes.value = r.taken_break_minutes || 0;
      form.elements.holiday_work.checked = !!r.holiday_work;
      form.elements.worker_confirmed.checked = !!(r.stamps && r.stamps["従事者確認"]);
      form.elements.day_type.value = r.day_type || "勤務日";
      if (form.elements.next_day_type) form.elements.next_day_type.value = r.next_day_type || "";
      form.elements.commander.value = r.commander || "";
      for (const k of ["order_start", "order_end", "change_start", "change_end",
                       "sub_start", "sub_end", "taken_start", "taken_end"])
        form.elements[k].value = r[k] || "";
      for (const k of ["order_end_next_day", "change_end_next_day",
                       "sub_end_next_day", "taken_end_next_day"])
        form.elements[k].checked = !!r[k];
      const br = (r.breaks || [])[0] || {};
      form.elements.break_start.value = br.start || "";
      form.elements.break_end.value = br.end || "";
      form.elements.break_end_next_day.checked = !!br.end_next_day;
      const br2 = (r.breaks || [])[1] || {};
      form.elements.break2_start.value = br2.start || "";
      form.elements.break2_end.value = br2.end || "";
      form.elements.break2_end_next_day.checked = !!br2.end_next_day;
      form.elements.break_length.value = br.minutes ?? "";
      form.elements.break_note.value = br.note || "";
      $("#record-submit").textContent = "直してロジックを確認する";
      document.querySelectorAll("[data-cancel-edit]").forEach((b) => { b.hidden = false; });
      dayTypeTouched = true; syncKindFields(); syncConditionalTimes(); updateActualNote();
      $("#record-form").hidden = false;
      $("#confirm-panel").hidden = true; $("#premium-result").hidden = true;
      showView("input-section");
      showStep(1, true);
    } else if (btn.dataset.act === "approve") {
      const res = await api("/api/records/approve", { id: r.id });
      await refresh();
      showMessage(res.message || "承認しました。");
    } else if (btn.dataset.act === "reconfirm") {
      const res = await api("/api/records/reconfirm", { id: r.id });
      await refresh();
      showMessage(res.message || "再確認を完了しました。");
    } else if (btn.dataset.act === "manual") {
      let area = $("#manual-area");
      if (!area) {
        area = document.createElement("div"); area.id = "manual-area";
        (e.target.closest("#approval-list") || $("#record-list")).after(area);
      }
      const cur = (r.manual_correction && r.manual_correction.categories) || r.categories || {};
      const sys = r.system_categories || (r.manual_correction || {}).system_categories || r.categories || {};
      area.innerHTML = `<div class="reason-box">
        <h3>割増区分の手修正（幹部職員だけ）</h3>
        <p>${esc(r.staff_name)}さん ${jpDate(r.date)} の時間外（実際の時間 ${fmt(r.minutes)}）。
        システムで区分を計算できない場合や、計算結果と実態が違う場合に、区分ごとの時間数を直接直します。</p>
        <p>システムの計算値: ${esc(catsText(sys))}</p>
        <p class="note">合計が実際の時間（${fmt(r.minutes)}）と合わない修正は止めます。
        主務課長の承認が終わった記録は手修正できません。承認の途中で直すと、承認は最初からやり直しになり、本人へ知らせます。</p>
        ${MANUAL_CATS.map(([k, label]) =>
          `<label>${esc(label)}（分）<input id="manual-${k}" type="number" min="0" step="1" value="${cur[k] || 0}"></label>`).join("")}
        <label>週の枠を超えた分の対象（分。空欄ならシステムの計算のまま）
          <input id="manual-weekly" type="number" min="0" step="1"
            value="${r.manual_correction && r.manual_correction.weekly_excess_minutes !== null && r.manual_correction.weekly_excess_minutes !== undefined ? r.manual_correction.weekly_excess_minutes : ""}"></label>
        <label>手修正の理由（必須）<input id="manual-reason" placeholder="例: 命令の区分が実態と違うため"></label>
        <div class="row">
          <button type="button" class="btn btn-main" id="manual-submit">手修正を確定する</button>
          ${r.manual_correction ? '<button type="button" class="btn btn-sub" id="manual-clear">手修正を取り消して計算値に戻す</button>' : ""}
          <button type="button" class="btn btn-sub" id="manual-cancel">やめる</button>
        </div></div>`;
      area.scrollIntoView({ block: "nearest" });
      $("#manual-cancel").addEventListener("click", () => { area.innerHTML = ""; });
      const sendManual = async (clear) => {
        try {
          const categories = {};
          for (const [k] of MANUAL_CATS) {
            const v = Number(document.getElementById(`manual-${k}`).value || 0);
            if (v) categories[k] = v;
          }
          const weeklyRaw = $("#manual-weekly").value;
          const res = await api("/api/records/manual-correction", {
            id: r.id, clear: !!clear, categories,
            weekly_excess_minutes: weeklyRaw === "" ? null : Number(weeklyRaw),
            reason: $("#manual-reason").value });
          showMessage(res.message || "手修正しました。");
          await refresh();
        } catch (err) { showError(err.message); }
      };
      $("#manual-submit").addEventListener("click", () => sendManual(false));
      const clearBtn = $("#manual-clear");
      if (clearBtn) clearBtn.addEventListener("click", () => sendManual(true));
    } else if (btn.dataset.act === "cancel" || btn.dataset.act === "return") {
      const label = btn.dataset.act === "cancel" ? "取り消し" : "差し戻し";
      let area = $("#reason-area");
      if (!area) {
        area = document.createElement("div"); area.id = "reason-area";
        (e.target.closest("#approval-list") || $("#record-list")).after(area);
      }
      area.innerHTML = `<div class="reason-box">
        <p>${esc(r.staff_name)}さん ${jpDate(r.date)} の${esc(r.kind)}の記録を${label}します。理由は履歴に残ります。</p>
        <label>${label}の理由（必須）<input id="reason-input"></label>
        <div class="row"><button type="button" class="btn btn-main" id="reason-submit">${label}する</button>
        <button type="button" class="btn btn-sub" id="reason-cancel">やめる</button></div></div>`;
      area.scrollIntoView({ block: "nearest" });
      $("#reason-input").focus();
      $("#reason-cancel").addEventListener("click", () => { area.innerHTML = ""; });
      $("#reason-submit").addEventListener("click", async () => {
        try {
          const res = await api(
            btn.dataset.act === "cancel" ? "/api/records/cancel" : "/api/records/return",
            { id: r.id, reason: $("#reason-input").value });
          showMessage(res.message || `${label}しました。`);
          await refresh();
        } catch (err) { showError(err.message); }
      });
    }
  } catch (err) { showError(err.message); }
}
$("#record-list").addEventListener("click", handleRecordClick);
$("#approval-list").addEventListener("click", handleRecordClick);

$("#csv-precheck-btn")?.addEventListener("click", async () => {
  showError(""); showMessage("");
  const month = $("#csv-month").value;
  try {
    const data = await api(`/api/payroll/precheck${month ? `?month=${month}` : ""}`);
    const x = data.precheck;
    const stages = Object.entries(x.unapproved_by_stage || {})
      .filter(([, n]) => n).map(([k, n]) => `${k}待ち${n}件`).join("／");
    $("#csv-precheck").innerHTML = `<div class="${x.can_export ? "message" : "error-box"}" role="status">
      <p><strong>${esc(x.month)}の締めの状態:</strong>
      ${x.can_export ? "未承認はありません。給与CSVを出せます。" : `未承認が${x.unapproved_count}件あるため、まだ出せません（${esc(stages)}）。`}</p>
      <p>承認済み ${x.approved_count}件（${fmt(x.approved_minutes)}）／出力済み ${x.exported_count}件
      ／再確認が必要 ${x.reconfirm_count}件／手修正 ${x.manual_correction_count}件
      ／休憩の警告 ${x.break_warning_count}件／支出費目が空 ${x.missing_expense_count}件</p>
      ${x.exported_count ? "<p>出力済みの記録があります。再び出すと二重に渡す恐れがあります。差分かどうかを確かめてください。</p>" : ""}
      </div>`;
  } catch (err) { showError(err.message); }
});
$("#csv-btn").addEventListener("click", async () => {
  showError(""); showMessage("");
  const month = $("#csv-month").value;
  try {
    const res = await fetch("/api/payroll.csv" + (month ? `?month=${month}` : ""));
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || "給与CSVを出力できませんでした");
    }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `payroll-${month || "current"}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
    showMessage("給与CSVを出力しました（給与審査まで終わった記録だけ。列の形は未確定のため仮です）。");
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#proxy-form").addEventListener("submit", async (e) => {
  e.preventDefault(); showError(""); showMessage("");
  const f = new FormData(e.target);
  try {
    await api("/api/proxies", { absent_id: f.get("absent_id"),
      proxy_id: f.get("proxy_id"), from: f.get("from"), to: f.get("to"),
      reason: f.get("reason") });
    showMessage("不在代理を登録しました。期間の中だけ、代理の人がその段階を承認できます。");
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#proxy-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-proxy-delete]");
  if (!btn) return;
  try {
    await api("/api/proxies/delete", { id: btn.dataset.proxyDelete });
    showMessage("不在代理の登録を取り消しました。");
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#import-btn").addEventListener("click", async () => {
  showError("");
  try {
    const res = await api("/api/staff/import", { csv: $("#staff-csv").value });
    $("#import-result").innerHTML =
      `<p class="message">一括登録の結果: 成功 ${res.imported}件／失敗 ${res.failed.length}件</p>` +
      (res.failed.length
        ? "<p>失敗した行は登録されていません。直して、失敗した行だけをもう一度登録してください。</p><ul>" +
          res.failed.map((f) => `<li>${esc(f)}</li>`).join("") + "</ul>" : "") +
      "<p class=\"note\">合言葉が書かれたCSVは、登録後に削除してください。</p>";
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#staff-list").addEventListener("click", async (e) => {
  const resetBtn = e.target.closest("button[data-reset]");
  if (resetBtn) {
    showError("");
    try {
      const res = await api("/api/staff/reset-password", { id: resetBtn.dataset.reset });
      $("#staff-action-result").innerHTML =
        `<div class="reason-box"><p>${esc(res.staff.name)}さんの仮の合言葉は ` +
        `<strong>${esc(res.temporary_password)}</strong> です。この表示は1回だけです。</p>` +
        "<p>本人に直接渡してください。本人はこの合言葉でログインし、新しい合言葉に変えます。初期化したことは履歴に残ります。</p></div>";
      $("#staff-action-result").scrollIntoView({ block: "nearest" });
      await loadStaff(); await loadHistory();
    } catch (err) { showError(err.message); }
    return;
  }
  const activeBtn = e.target.closest("button[data-active]");
  if (activeBtn) {
    showError("");
    try {
      const res = await api("/api/staff/active",
        { id: activeBtn.dataset.active, active: activeBtn.dataset.next === "1" });
      showMessage(`${res.staff.name}さんを${res.staff.active ? "有効にしました" : "無効にしました"}。`);
      await refresh();
    } catch (err) { showError(err.message); }
    return;
  }
  const btn = e.target.closest("button[data-profile]");
  if (!btn) return;
  const id = btn.dataset.profile;
  const val = (prefix) => document.getElementById(`${prefix}-${id}`).value;
  try {
    await api("/api/staff/profile", { id, dept: val("dept"), title: val("title"),
      account: val("exp-account"), kan: val("exp-kan"), kou: val("exp-kou"),
      moku: val("exp-moku"), business: val("exp-business"),
      budget_dept: val("exp-budget") });
    showMessage("所属・職・支出費目を修正しました。");
    await refresh();
  } catch (err) { showError(err.message); }
});
let settingsConfirmed = false;
$("#settings-form").addEventListener("input", () => {
  settingsConfirmed = false;
  $("#settings-submit").textContent = "影響を確かめてから変更する";
  $("#settings-preview").innerHTML = "";
});
$("#settings-form").addEventListener("submit", async (e) => {
  e.preventDefault(); showError("");
  const f = new FormData(e.target);
  const settings = {};
  for (const key of Object.keys(SETTING_LABELS)) {
    const raw = String(f.get(`${key}_value`) ?? "").trim();
    const numeric = !["rounding_rule", "break_rule"].includes(key);
    settings[key] = {
      value: raw === "" ? null : (numeric ? Number(raw) : raw),
      source: f.get(`${key}_source`),
      effective: f.get(`${key}_effective`) || null,
    };
  }
  try {
    if (!settingsConfirmed) {
      const prev = await api("/api/settings/preview", { settings });
      if (!prev.changed_keys.length) {
        $("#settings-preview").innerHTML =
          '<p class="note">値の変更はありません。出典や適用日だけを変える場合は、もう一度押してください。</p>';
      } else {
        $("#settings-preview").innerHTML = `<div class="reason-box">
          <p>次の設定の値を変えます: ${prev.changed_keys.map((k) => esc(SETTING_LABELS[k] || k)).join("、")}</p>
          <p>影響: 振替・代休の期限が計算し直される記録 ${prev.deadline_affected}件。
          割増パラメータの変更で区分の内訳が変わる時間外の記録 ${prev.premium_affected ?? 0}件${
            prev.premium_diff_minutes && Object.keys(prev.premium_diff_minutes).length
              ? `（区分ごとの合計の差: ${Object.entries(prev.premium_diff_minutes)
                  .map(([k, v]) => `${esc(k)} ${v > 0 ? "+" : ""}${fmt(v)}`).join("、")}）`
              : ""}。
          過去の集計と期限は新しい値で計算し直され、変更は履歴に残ります（対象の記録は全部で${prev.active_records}件）。</p>
          <p>よければ、もう一度「設定を変更する」を押してください。</p></div>`;
      }
      settingsConfirmed = true;
      $("#settings-submit").textContent = "設定を変更する";
      return;
    }
    await api("/api/settings", { settings });
    settingsConfirmed = false;
    showMessage("設定を変更しました。過去の集計と期限を計算し直し、履歴に残しました。");
    await refresh();
  } catch (err) { showError(err.message); }
});

$("#book-reload").addEventListener("click", () => loadBooks().catch((e) => showError(e.message)));
$("#book-staff").addEventListener("change", () => loadBooks().catch((e) => showError(e.message)));
$("#book-month").addEventListener("change", () => loadBooks().catch((e) => showError(e.message)));
let printOpenedDetails = [];
function openLedgerForPrint() {
  printOpenedDetails = [...document.querySelectorAll(
    "#orderbook-section details.ledger-meta, #orderbook-section details.ledger-details")]
    .filter((d) => !d.open);
  printOpenedDetails.forEach((d) => { d.open = true; });
}
function closeLedgerAfterPrint() {
  printOpenedDetails.forEach((d) => { d.open = false; });
  printOpenedDetails = [];
}
window.addEventListener("beforeprint", openLedgerForPrint);
window.addEventListener("afterprint", closeLedgerAfterPrint);
function printOnly(sectionId) {
  document.body.classList.add("print-" + sectionId);
  openLedgerForPrint();
  const cleanup = () => {
    document.body.classList.remove("print-" + sectionId);
    closeLedgerAfterPrint();
    window.removeEventListener("afterprint", cleanup);
  };
  window.addEventListener("afterprint", cleanup);
  window.print();
  setTimeout(cleanup, 1000);
}
async function downloadPdf(kind) {
  showError(""); showMessage("");
  const staffId = $("#book-staff").value || me.id;
  const month = $("#book-month").value || summary.today.slice(0, 7);
  try {
    const res = await fetch(`/api/${kind}.pdf?staff_id=${encodeURIComponent(staffId)}&month=${month}`);
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || "PDFを出力できませんでした");
    }
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${kind}-${staffId}-${month}.pdf`;
    a.click();
    URL.revokeObjectURL(a.href);
    showMessage("PDFを出力しました。送付に使えます。手修正した分は「手修正」と表示されます。");
    await loadHistory();
  } catch (err) { showError(err.message); }
}
$("#orderbook-pdf").addEventListener("click", () => downloadPdf("orderbook"));
$("#leavebook-pdf").addEventListener("click", () => downloadPdf("leavebook"));
$("#orderbook-print").addEventListener("click", () => printOnly("orderbook-section"));
$("#leavebook-print").addEventListener("click", () => printOnly("leavebook-section"));

function toMin(s) { const [h, m] = s.split(":").map(Number); return h * 60 + m; }
function intervalOf(start, end, nextDay) {
  if (!start || !end) return null;
  const a = toMin(start); let b = toMin(end);
  if (nextDay) b += 24 * 60;
  return [a, b];
}
// 深夜の境目（パラメータ）で分け、休憩はかかった帯から引く（サーバーと同じ計算）
function categoryBreakdown(start, end, nextDay, breaks, dayType) {
  const iv = intervalOf(start, end, nextDay);
  if (!iv || iv[1] <= iv[0]) return null;
  const [a, b] = iv;
  const params = premiumParams();
  const points = new Set([a, b]);
  for (const day of [-1, 0, 1, 2])
    for (const boundary of [day * 1440 + params.night_start_minutes,
                            day * 1440 + params.night_end_minutes,
                            day * 1440])
      if (a < boundary && boundary < b) points.add(boundary);
  const timed = [];
  let lengthOnly = 0;
  for (const br of breaks) {
    if (br.start && br.end) {
      let [bs, be] = intervalOf(br.start, br.end, br.end_next_day);
      while (be <= a) { bs += 24 * 60; be += 24 * 60; }
      timed.push([bs, be]);
      for (const pt of [bs, be]) if (a < pt && pt < b) points.add(pt);
    } else if (br.minutes) lengthOnly += br.minutes;
  }
  const cats = {};
  const ordered = [...points].sort((x, y) => x - y);
  for (let i = 0; i + 1 < ordered.length; i++) {
    const [x, y] = [ordered[i], ordered[i + 1]];
    if (y <= x) continue;
    const mid = (x + y) / 2;
    if (timed.some(([bs, be]) => bs <= mid && mid < be)) continue;
    const clock = ((mid % 1440) + 1440) % 1440;
    const ns = params.night_start_minutes, ne = params.night_end_minutes;
    const night = ns <= ne ? (ns <= clock && clock < ne)
                           : (clock >= ns || clock < ne);
    const key = dayType === "勤務日"
      ? (night ? `勤務日の深夜${params.rate_b_percent}%` : `勤務日（深夜以外）${params.rate_a_percent}%`)
      : (night ? `週休日・休日の深夜${params.rate_d_percent}%` : `週休日・休日（深夜以外）${params.rate_c_percent}%`);
    cats[key] = (cats[key] || 0) + (y - x);
  }
  const gross = b - a;
  const breakTotal = timed.reduce((t, [bs, be]) => t + (be - bs), 0) + lengthOnly;
  return { gross, breakTotal, actual: gross - breakTotal, cats, lengthOnly,
           crossesMidnight: b > 24 * 60 };
}
// 開始・終了を入れた段階で、取るべき休憩時間を示す（2026-12-12の指摘）。
// 後から「足りない」と知らせるだけではなく、入力の時点で先に示す。
// 必要な休憩は、休憩を引いた後の実際の時間で決まるため、
// 「この記録で最低これだけ休憩を取れば足りる」長さを解いて出す。
// 同日のほかの記録（通常勤務など）も合計に入れる。
function requiredBreakMinutes(actual, params) {
  if (actual > params.break_threshold2_minutes) return params.break_min2_minutes;
  if (actual > params.break_threshold1_minutes) return params.break_min1_minutes;
  return 0;
}
let breakFillMinutes = 0;
function updateBreakRequiredNote(el, r) {
  const note = $("#break-required-note");
  const btn = $("#break-fill-btn");
  if (!note) return;
  breakFillMinutes = 0;
  if (btn) btn.hidden = true;
  if (!el.start_time.value || !el.end_time.value || !r) {
    note.textContent = "開始時間と終了時間を入れると、取るべき休憩時間がここに出ます。";
    return;
  }
  const params = premiumParams();
  const editingId = el.id ? el.id.value : "";
  let otherActual = 0, otherBreak = 0;
  for (const rec of records) {
    if (!me || rec.staff_id !== me.id || rec.date !== el.date.value
        || rec.status === "取り消し" || rec.id === editingId) continue;
    otherActual += rec.actual_minutes ?? rec.minutes ?? 0;
    otherBreak += rec.break_minutes_total || 0;
  }
  // この記録で取る休憩の最低量（分）を解く
  let needed = 0;
  for (let b = 0; b <= r.gross; b++) {
    if (otherBreak + b >= requiredBreakMinutes(otherActual + r.gross - b, params)) {
      needed = b; break;
    }
    needed = b;
  }
  const rule = `労働時間が${fmt(params.break_threshold1_minutes)}を超えたら休憩${fmt(params.break_min1_minutes)}以上、`
    + `${fmt(params.break_threshold2_minutes)}を超えたら休憩${fmt(params.break_min2_minutes)}以上です`
    + "（労働基準法第34条。南陽市の条例は未確認）。";
  if (needed === 0) {
    note.textContent = `この長さでは、取るべき休憩時間はありません`
      + `（この日の合計の実際の時間は${fmt(otherActual + r.actual)}です）。`
      + `休憩を取った場合は、下の欄に入れてください。${rule}`;
    return;
  }
  const entered = r.breakTotal;
  if (entered >= needed) {
    note.textContent = `取るべき休憩時間は${fmt(needed)}以上です。今の入力の休憩は${fmt(entered)}で、足りています。${rule}`;
    return;
  }
  breakFillMinutes = needed;
  note.textContent = `取るべき休憩時間は${fmt(needed)}以上です。今の入力の休憩は${fmt(entered)}で、`
    + `あと${fmt(needed - entered)}足りません。実際に取った休憩を下の欄に入れてください。`
    + `それ以外の長さの休憩を取った場合は、その実際の長さを入れてください。${rule}`;
  if (btn) {
    btn.hidden = false;
    btn.textContent = `休憩の欄に${fmt(needed)}を入れる（目安）`;
  }
}
function updateActualNote() {
  const form = $("#record-form");
  if (!form || !form.elements.start_time) return;
  const el = form.elements;
  const breaks = [];
  if (el.break_start.value || el.break_end.value)
    breaks.push({ start: el.break_start.value, end: el.break_end.value,
                  end_next_day: el.break_end_next_day.checked });
  if (el.break2_start.value || el.break2_end.value)
    breaks.push({ start: el.break2_start.value, end: el.break2_end.value,
                  end_next_day: el.break2_end_next_day.checked });
  else if (!breaks.length && el.break_length.value)
    breaks.push({ minutes: Number(el.break_length.value) });
  const r = categoryBreakdown(el.start_time.value, el.end_time.value,
    el.end_next_day.checked, breaks, el.day_type.value);
  const note = $("#actual-note");
  if (!el.start_time.value || !el.end_time.value) {
    note.textContent = "開始時間と終了時間を入れると、実際の時間（終了−開始−休憩）と、割増区分の内訳がここに出ます。";
  } else if (!r) {
    note.textContent = "終了時間が開始時間より前です。日をまたぐ場合は「終了は翌日」に印を付けてください。";
  } else if (r.actual <= 0) {
    note.textContent = `開始から終了までは${fmt(r.gross)}、休憩は${fmt(r.breakTotal)}です。休憩を除くと実際の時間が0分以下になります。時刻と休憩を確かめてください。`;
  } else {
    const cats = Object.entries(r.cats).map(([k, v]) => `${k} ${fmt(v)}`).join("、");
    note.textContent =
      `開始から終了までは${fmt(r.gross)}${r.crossesMidnight ? "（日をまたぎます）" : ""}、` +
      `休憩は${fmt(r.breakTotal)}、実際の時間は${fmt(r.actual)}です。` +
      (el.kind.value === "勤務日" && el.day_type.value === "勤務日"
        ? "" : `区分の内訳は ${cats} です（深夜${nightText(premiumParams())}の境目で分け、休憩はかかった帯から引いています）。`) +
      (r.lengthOnly ? "休憩の長さだけでは、深夜にかかる分が分からないため、区分の内訳には休憩を反映していません。" : "") +
      (r.crossesMidnight ? "翌日にかかる分の区分は、開始した日の区分で数えています（翌日の区分の扱いは未確定です）。" : "")
      + (el.break_start.value && el.break_start.value <= el.start_time.value
        ? " 休憩が開始時刻から始まっています。休憩は労働時間の途中に置くものです。" : "")
      + (el.break_end.value && !el.break_end_next_day.checked && el.end_time.value
          && el.break_end.value >= el.end_time.value && !el.end_next_day.checked
        ? " 休憩が終了時刻まで続いています。休憩は労働時間の途中に置くものです。" : "");
  }
  updateBreakRequiredNote(el, r);
  // 先回り: この記録を入れると月・週がどうなるかを、確定前に出す
  const proj = $("#projection-note");
  if (proj) {
    if (!r || r.actual <= 0 || !el.date.value) proj.textContent = "";
    else {
      const month = el.date.value.slice(0, 7);
      const counted = (rec) => rec.day_type === "休日" ? 0 : (rec.actual_minutes ?? rec.minutes ?? 0);
      let monthTotal = 0;
      for (const rec of records) {
        if (!me || rec.staff_id !== me.id || rec.kind !== "時間外"
            || rec.status === "取り消し" || !String(rec.date).startsWith(month)
            || rec.id === el.id.value) continue;
        monthTotal += counted(rec);
      }
      const params = premiumParams();
      const cap = summary?.settings?.overtime_cap_minutes?.value;
      if (kindValue() === "時間外") {
        const after = monthTotal + (el.day_type.value === "休日" ? 0 : r.actual);
        proj.textContent = `この記録を入れると、${month}の時間外（休日勤務を含めない累計、承認待ちを含む）は${fmt(after)}になります。`
          + `累計の境目${fmt(params.cumulative_threshold_minutes)}まで${after <= params.cumulative_threshold_minutes ? `あと${fmt(params.cumulative_threshold_minutes - after)}` : `${fmt(after - params.cumulative_threshold_minutes)}超えます。超えた分は追加の割増になります`}。`
          + (cap === null || cap === undefined
            ? "時間外の上限は未確定のため、上限の判定はしていません。"
            : `上限${fmt(cap)}まで${after <= cap ? `あと${fmt(cap - after)}` : `${fmt(after - cap)}超えます`}。`);
      } else if (kindValue() === "振替・代休") {
        const deadlineDays = summary?.settings?.deadline_days?.value;
        proj.textContent = deadlineDays === null || deadlineDays === undefined
          ? "振替・代休の期限の決まりは未確定のため、期限は計算していません。取得の予定日を入れておくと、確認簿で残りが見えます。"
          : `振替・代休の期限は、元の休日出勤から${deadlineDays}日後です。`;
      } else proj.textContent = "";
    }
  }
  // 命令と実際の違い
  const orderIv = intervalOf(el.change_start.value || el.order_start.value,
    el.change_end.value || el.order_end.value,
    el.change_start.value ? el.change_end_next_day.checked
                           : el.order_end_next_day.checked);
  const actualIv = intervalOf(el.start_time.value, el.end_time.value,
                              el.end_next_day.checked);
  const diffNote = $("#order-diff-note");
  if (diffNote) {
    diffNote.textContent = (orderIv && actualIv &&
        (orderIv[0] !== actualIv[0] || orderIv[1] !== actualIv[1]))
      ? `命令の時間（${fmt(orderIv[1] - orderIv[0])}）と実際の時間（${fmt(actualIv[1] - actualIv[0])}、休憩を引く前）が違います。計算は実際の時間で行います。命令が変わった場合は、変更の欄に入力してください。`
      : "";
  }
  // 取得した時間
  const takenIv = intervalOf(el.taken_start.value, el.taken_end.value,
                             el.taken_end_next_day.checked);
  const takenNote = $("#taken-note");
  if (takenNote) {
    if (takenIv) {
      const taken = takenIv[1] - takenIv[0] - Number(el.taken_break_minutes.value || 0);
      const actual = intervalOf(el.start_time.value, el.end_time.value, el.end_next_day.checked);
      takenNote.textContent = `取得した時間は、休憩${fmt(Number(el.taken_break_minutes.value || 0))}を除いて${fmt(taken)}です。`
        + (actual ? `元の休日出勤の実際の時間との差は${fmt((actual[1] - actual[0]) - taken)}です（休憩を引く前との差のため、目安です）。` : "")
        + (el.taken_date.value && el.date.value && el.taken_date.value < el.date.value
          ? " 取得した日が元の休日出勤より前です。振替で先に休んだ場合以外は確かめてください。" : "");
    } else takenNote.textContent = "";
  }
}
$("#break-fill-btn")?.addEventListener("click", () => {
  const form = $("#record-form");
  const el = form.elements;
  if (!breakFillMinutes) return;
  if (el.break_start.value) {
    // 休憩の開始が入っていれば、終了を必要な長さに合わせる
    const [h, m] = el.break_start.value.split(":").map(Number);
    const endMin = h * 60 + m + breakFillMinutes;
    el.break_end.value = `${String(Math.floor(endMin / 60) % 24).padStart(2, "0")}:${String(endMin % 60).padStart(2, "0")}`;
    el.break_end_next_day.checked = endMin >= 24 * 60;
  } else if (el.kind.value === "勤務日") {
    // 通常勤務は長さだけでも入る。時刻が分かる場合は開始・終了へ直せる
    el.break_length.value = breakFillMinutes;
    showMessage(`休憩の長さに${fmt(breakFillMinutes)}を入れました。時刻が分かる場合は、手順2の休憩の開始・終了に入れ直してください。`);
  } else {
    // 時間外・振替・代休は休憩の時刻が要る。時刻は作らず、欄へ案内する
    showMessage(`取るべき休憩は${fmt(breakFillMinutes)}以上です。実際に休憩した開始時刻を入れてください。終了時刻は必要な長さに合わせます。`);
    el.break_start.focus();
    return;
  }
  syncConditionalTimes();
  updateActualNote();
});
for (const name of ["day_type", "start_time", "end_time", "end_next_day",
                    "break_start", "break_end", "break_end_next_day",
                    "break2_start", "break2_end", "break2_end_next_day",
                    "break_length", "order_start", "order_end",
                    "order_end_next_day", "change_start", "change_end",
                    "change_end_next_day", "taken_start", "taken_end",
                    "taken_end_next_day", "taken_break_minutes"])
  document.querySelector(`#record-form [name="${name}"]`)
    .addEventListener("change", updateActualNote);
document.querySelectorAll("#record-form input, #record-form select")
  .forEach((el) => el.addEventListener("input", () => {
    updateActualNote();
    if (currentStep === 3) renderStepSummary();
  }));

async function changePassword(form, errorEl) {
  const f = new FormData(form);
  if (f.get("new_password") !== f.get("new_password2")) {
    throw new Error("新しい合言葉が2つとも同じではありません。入力を確かめてください");
  }
  await api("/api/password/change", {
    current_password: f.get("current_password"),
    new_password: f.get("new_password"),
  });
  form.reset();
  showMessage("合言葉を変更しました。");
  await refresh();
}
for (const id of ["#password-form", "#password-form2"]) {
  $(id).addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      $("#password-error").hidden = true;
      await changePassword(e.target);
    } catch (err) {
      if (!$("#password-view").hidden) {
        const el = $("#password-error");
        el.textContent = err.message; el.hidden = false;
      } else {
        showError(err.message);
      }
    }
  });
}
// 試用・検証モードの切り替えは、サンプル職員が有効な間だけ出す
fetchTrial();

refresh().catch(() => { /* 未ログインならログイン画面のまま */ });

// ---- 給与担当の仕事は1つだけ表示（第2巡） ----
document.addEventListener("click", (e) => {
  const tab = e.target.closest("button[data-payroll-tab]");
  if (!tab) return;
  document.querySelectorAll("[data-payroll-job]").forEach((el) => {
    el.hidden = el.id !== tab.dataset.payrollTab;
  });
  document.querySelectorAll("button[data-payroll-tab]").forEach((b) => {
    const active = b === tab;
    b.classList.toggle("active", active);
    if (active) b.setAttribute("aria-current", "true");
    else b.removeAttribute("aria-current");
  });
});

// ---- 設定・職員の絞り込み（第3巡。長い一覧から探す負担を減らす） ----
document.addEventListener("input", (e) => {
  if (e.target.id === "settings-filter") {
    const q = e.target.value.trim();
    document.querySelectorAll(".setting-item").forEach((el) => {
      el.hidden = !!q && !el.textContent.includes(q);
    });
  }
  if (e.target.id === "staff-filter") {
    const q = e.target.value.trim();
    document.querySelectorAll(".staff-item").forEach((el) => {
      el.hidden = !!q && !el.textContent.includes(q);
    });
  }
});

document.addEventListener("change", (e) => {
  if (e.target.id !== "trial-select") return;
  const btn = document.createElement("button");
  btn.type = "button"; btn.hidden = true;
  btn.dataset.trialId = e.target.value;
  document.body.appendChild(btn);
  btn.click();
  btn.remove();
});
