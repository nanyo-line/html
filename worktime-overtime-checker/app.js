"use strict";
const $ = (s) => document.querySelector(s);
let me = null, summary = null, records = [];

const SETTING_LABELS = {
  weekly_frame_minutes: "週の枠（分）",
  overtime_cap_minutes: "時間外の上限（分）",
  alert_warning_minutes: "アラートの警告の境目（分）",
  deadline_days: "振替・代休の期限（元の休日出勤から何日後か）",
  week_start_weekday: "週の起算日（月=0〜日=6）",
  rounding_rule: "時間の丸めの決まり（文字）",
  break_rule: "休憩の決まり（文字）",
  fiscal_start_month: "年度の始まる月",
};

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
  if (msg) el.scrollIntoView({ block: "nearest" });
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

async function refresh() {
  const data = await api("/api/me");
  me = data.me; summary = data.summary;
  $("#login-view").hidden = true;
  $("#app-view").hidden = false;
  $("#user-box").hidden = false;
  $("#user-name").textContent = `${me.name}さん（${me.role}／${me.dept}）`;
  $("#payroll-section").hidden = me.role !== "給与担当";
  renderSummary();
  await loadRecords();
  renderBasis();
  if (me.role === "給与担当") { renderSettings(); await loadStaff(); }
  await loadHistory();
}

function renderSummary() {
  const band = $("#band");
  if (summary.band.length) {
    band.innerHTML = "<p>判断が要る状態があります</p>" +
      summary.band.map((b) => `<p>・${esc(b)}</p>`).join("");
    band.hidden = false;
  } else {
    band.hidden = true; // 判断待ちが残るときは安心表示を出さない。無いときも帯は出さない
  }
  const undecided = summary.undecided_settings.length
    ? "制度の数値の一部が未確定のため、上限のアラートと期限の判定は行っていません。未確定の項目は「計算の根拠」で確認できます。"
    : "";
  $("#summary-note").textContent = `今日は ${summary.today}（日本時間）です。${undecided}`;
  $("#summary-cards").innerHTML = summary.people.map((p) => `
    <article class="card">
      <h3>${esc(p.staff.name)}さん（${esc(p.staff.dept)}）</h3>
      <dl>
        <dt>今週の勤務</dt><dd>${p.week_period
          ? `${esc(p.week_period[0])}〜${esc(p.week_period[1])}：${fmt(p.week_total_minutes)}（枠との差 ${fmt(p.week_diff_minutes)}）`
          : "未確定（週の起算日が決まっていません）"}</dd>
        <dt>今月の時間外</dt><dd>${esc(p.month_period[0])}〜${esc(p.month_period[1])}：${fmt(p.month_overtime_minutes)}
          ${p.overtime_cap_minutes === null ? "（上限は未確定）"
            : `（上限 ${fmt(p.overtime_cap_minutes)}、残り ${fmt(p.overtime_remaining_minutes)}）`}
          ${p.alert_level && p.alert_level !== "通常"
            ? `<span class="tag ${p.alert_level === "超過" ? "tag-alert" : "tag-warn"}">${esc(p.alert_level)}</span>` : ""}</dd>
        <dt>振替・代休</dt><dd>期限が近い ${p.leave_near_ids.length}件／期限切れ ${p.leave_expired_ids.length}件</dd>
        <dt>承認待ち</dt><dd>${p.pending_count}件</dd>
      </dl>
    </article>`).join("") || '<p class="empty">表示できる職員がいません。</p>';
}

function recordActions(r) {
  const btns = [];
  const mine = r.staff_id === me.id;
  const editable = r.status !== "取り消し" &&
    ((mine && r.status === "入力済み") || (!mine && me.role !== "一般の職員"));
  if (editable) btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="edit" data-id="${r.id}">直す</button>`);
  if (editable) btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="cancel" data-id="${r.id}">取り消す</button>`);
  if (me.role === "幹部職員" && !mine && r.status === "入力済み")
    btns.push(`<button type="button" class="btn btn-main btn-small" data-act="approve" data-id="${r.id}">承認する</button>`);
  if (me.role === "幹部職員" && r.status === "承認済み")
    btns.push(`<button type="button" class="btn btn-sub btn-small" data-act="return" data-id="${r.id}">差し戻す</button>`);
  return btns.join(" ");
}

async function loadRecords() {
  const month = $("#month-filter").value;
  const data = await api("/api/records" + (month ? `?month=${month}` : ""));
  records = data.records;
  $("#print-head").textContent =
    `勤務時間・時間外・振替休日 一覧（対象: ${month || "全期間"}／印刷した人: ${me.name}さん）`;
  if (!records.length) {
    $("#record-list").innerHTML =
      '<p class="empty">記録がまだありません。上の「記録の入力」から1件ずつ入力してください。</p>';
    return;
  }
  $("#record-list").innerHTML = `<table>
    <thead><tr><th>日付</th><th>職員</th><th>種類</th><th>時間</th><th>状態</th><th>期限・残り</th><th>理由</th><th class="no-print">操作</th></tr></thead>
    <tbody>${records.map((r) => `<tr>
      <td>${esc(r.date)}</td><td>${esc(r.staff_name)}</td>
      <td>${esc(r.kind)}${r.leave_kind ? `（${esc(r.leave_kind)}）` : ""}${r.holiday_work ? "・休日出勤" : ""}</td>
      <td>${fmt(r.minutes)}</td>
      <td><span class="tag">${esc(r.status)}</span>${r.leave_status ? ` <span class="tag ${r.leave_status === "期限切れ" ? "tag-alert" : ""}">${esc(r.leave_status)}</span>` : ""}</td>
      <td>${r.kind === "振替・代休"
        ? (r.deadline ? `期限 ${esc(r.deadline)}` : "期限は未確定") + `／残り ${fmt(r.remaining_minutes)}`
        : ""}</td>
      <td>${esc(r.reason)}</td>
      <td class="no-print">${recordActions(r)}</td></tr>`).join("")}
    </tbody></table>
    <div id="reason-area"></div>`;
}

function renderBasis() {
  const rows = Object.entries(summary.settings).map(([key, v]) => `<tr>
    <td>${esc(SETTING_LABELS[key] || key)}</td>
    <td>${v.value === null ? "未確定" : esc(v.value)}</td>
    <td>${esc(v.source)}</td><td>${esc(v.effective || "未定")}</td></tr>`).join("");
  const leaveBasis = records.filter((r) => r.kind === "振替・代休")
    .map((r) => `<li>${esc(r.staff_name)}さん ${esc(r.date)} の休日出勤：${esc(r.deadline_basis || "")}</li>`).join("");
  $("#basis-box").innerHTML = `
    <p class="note">計算は分単位の整数で行い、表示のときだけ「○時間○分」に直しています。未確定の数値は判定に使っていません。</p>
    <table><thead><tr><th>設定</th><th>値</th><th>根拠の出典</th><th>適用日</th></tr></thead>
    <tbody>${rows}</tbody></table>
    ${leaveBasis ? `<h3>振替・代休の期限の根拠</h3><ul>${leaveBasis}</ul>` : ""}`;
}

function renderSettings() {
  $("#settings-fields").innerHTML = Object.entries(summary.settings).map(([key, v]) => `
    <fieldset class="reason-box"><legend>${esc(SETTING_LABELS[key] || key)}</legend>
      <label>値（未確定なら空欄）<input name="${key}_value" value="${v.value === null ? "" : esc(v.value)}"></label>
      <label>根拠の出典<input name="${key}_source" value="${esc(v.source)}"></label>
      <label>適用日<input name="${key}_effective" type="date" value="${esc(v.effective || "")}"></label>
    </fieldset>`).join("");
}

async function loadStaff() {
  const data = await api("/api/staff");
  $("#staff-list").innerHTML = data.staff.map((s) => `
    <div class="row"><span>${esc(s.id)} ${esc(s.name)}さん（${esc(s.role)}）</span>
      <label>所属<input id="dept-${esc(s.id)}" value="${esc(s.dept)}"></label>
      <button type="button" class="btn btn-sub btn-small" data-dept="${esc(s.id)}">所属を修正する</button>
    </div>`).join("");
}

async function loadHistory() {
  const data = await api("/api/history");
  $("#history-list").innerHTML = data.history.length
    ? "<ul>" + data.history.slice().reverse().map((h) =>
        `<li>${esc(h.at)} ${esc(h.actor_id)}：${esc(h.content)}</li>`).join("") + "</ul>"
    : '<p class="empty">変更の履歴はまだありません。</p>';
}

function syncKindFields() {
  const kind = document.querySelector('#record-form [name="kind"]').value;
  document.querySelectorAll("#record-form [data-kind]").forEach((el) => {
    el.hidden = el.dataset.kind !== kind;
  });
}

document.querySelector('#record-form [name="kind"]').addEventListener("change", syncKindFields);
syncKindFields();

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  try {
    await api("/api/login", { id: f.get("id"), password: f.get("password") });
    $("#login-error").hidden = true;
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
$("#print-btn").addEventListener("click", () => window.print());

$("#record-form").addEventListener("submit", async (e) => {
  e.preventDefault(); showError(""); showMessage("");
  const f = new FormData(e.target);
  const body = {
    id: f.get("id") || undefined, kind: f.get("kind"), date: f.get("date"),
    minutes: Number(f.get("hours")) * 60 + Number(f.get("mins")),
    reason: f.get("reason"),
    break_minutes: f.get("break_minutes") === "" ? null : Number(f.get("break_minutes")),
    holiday_work: f.get("holiday_work") === "on",
    leave_kind: f.get("leave_kind"),
    planned_date: f.get("planned_date") || null,
    taken_date: f.get("taken_date") || null,
    taken_minutes: Number(f.get("taken_minutes") || 0),
  };
  try {
    await api(body.id ? "/api/records/update" : "/api/records", body);
    showMessage(body.id ? "記録を直しました。" : "記録を入力しました。幹部職員の承認をお待ちください。");
    e.target.reset(); e.target.elements.id.value = "";
    $("#record-submit").textContent = "入力する";
    $("#record-cancel-edit").hidden = true; syncKindFields();
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#record-cancel-edit").addEventListener("click", () => {
  const form = $("#record-form"); form.reset(); form.elements.id.value = "";
  $("#record-submit").textContent = "入力する";
  $("#record-cancel-edit").hidden = true; syncKindFields();
});

$("#record-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-act]");
  if (!btn) return;
  const r = records.find((x) => x.id === btn.dataset.id);
  showError(""); showMessage("");
  try {
    if (btn.dataset.act === "edit") {
      const form = $("#record-form");
      form.elements.id.value = r.id; form.elements.kind.value = r.kind;
      form.elements.date.value = r.date;
      form.elements.hours.value = Math.floor(r.minutes / 60);
      form.elements.mins.value = r.minutes % 60;
      form.elements.reason.value = r.reason || "";
      if (r.leave_kind) form.elements.leave_kind.value = r.leave_kind;
      form.elements.taken_minutes.value = r.taken_minutes || 0;
      $("#record-submit").textContent = "直して保存する";
      $("#record-cancel-edit").hidden = false; syncKindFields();
      $("#input-section").scrollIntoView();
    } else if (btn.dataset.act === "approve") {
      await api("/api/records/approve", { id: r.id });
      showMessage("承認しました。給与担当が見られるようになりました。");
      await refresh();
    } else if (btn.dataset.act === "cancel" || btn.dataset.act === "return") {
      const label = btn.dataset.act === "cancel" ? "取り消し" : "差し戻し";
      $("#reason-area").innerHTML = `<div class="reason-box">
        <label>${label}の理由<input id="reason-input"></label>
        <button type="button" class="btn btn-main" id="reason-submit">${label}する</button></div>`;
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
});

$("#csv-btn").addEventListener("click", () => {
  const month = $("#csv-month").value;
  location.href = "/api/payroll.csv" + (month ? `?month=${month}` : "");
  setTimeout(() => refresh().catch(() => {}), 800);
});
$("#import-btn").addEventListener("click", async () => {
  showError("");
  try {
    const res = await api("/api/staff/import", { csv: $("#staff-csv").value });
    $("#import-result").innerHTML =
      `<p>取り込めた件数: ${res.imported}件</p>` +
      (res.failed.length ? "<ul>" + res.failed.map((f) => `<li>${esc(f)}</li>`).join("") + "</ul>" : "");
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#staff-list").addEventListener("click", async (e) => {
  const btn = e.target.closest("button[data-dept]");
  if (!btn) return;
  try {
    await api("/api/staff/dept", { id: btn.dataset.dept,
      dept: document.getElementById(`dept-${btn.dataset.dept}`).value });
    showMessage("所属を修正しました。");
    await refresh();
  } catch (err) { showError(err.message); }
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
    await api("/api/settings", { settings });
    showMessage("設定を変更しました。過去の集計と期限を計算し直し、履歴に残しました。");
    await refresh();
  } catch (err) { showError(err.message); }
});

refresh().catch(() => { /* 未ログインならログイン画面のまま */ });
