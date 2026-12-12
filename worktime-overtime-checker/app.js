"use strict";
const $ = (s) => document.querySelector(s);
let me = null, summary = null, records = [];

const SETTING_LABELS = {
  weekly_frame_minutes: "週の枠",
  overtime_cap_minutes: "時間外の上限",
  alert_warning_minutes: "アラートの警告の境目",
  deadline_days: "振替・代休の期限（元の休日出勤から何日後か）",
  week_start_weekday: "週の起算日",
  rounding_rule: "時間の丸めの決まり（文字）",
  break_rule: "休憩の決まり（文字）",
  fiscal_start_month: "年度の始まる月",
};
const WEEKDAY_NAMES = ["月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日"];
function settingValueText(key, value) {
  if (value === null || value === undefined) return "未確定";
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
  if (me.role === "給与担当") { renderSettings(); await loadStaff(); }
  await loadHistory();
}

function renderSummary() {
  const band = $("#band");
  if (summary.band.length) {
    band.innerHTML = "<p>判断が要る状態があります</p>" +
      summary.band.map((b) => `<p>・${esc(b)}</p>`).join("") +
      '<p><a href="#list-section">記録の一覧で確かめる</a></p>';
    band.hidden = false;
  } else {
    band.hidden = true;
  }
  const undecidedKeys = summary.undecided_settings;
  const undecided = undecidedKeys.length
    ? `制度の数値の一部（${undecidedKeys.map((k) => SETTING_LABELS[k] || k).join("、")}）が未確定です。` +
      "未確定の項目に関わる判定は行っていません。詳しくは「計算の根拠」で確認できます。"
    : "";
  $("#summary-note").textContent =
    `今日は${jpDate(summary.today)}（日本時間）です。${undecided}` +
    (me.role === "給与担当" ? "給与担当の画面には、承認済みの記録だけが出ます。" : "");
  $("#summary-cards").innerHTML = summary.people.map((p) => `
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
    </article>`).join("") || '<p class="empty">表示できる職員がいません。</p>';
}

function stampButtons(r) {
  const prog = r.stamp_progress || { stages: [], done: [], missing: [] };
  const mine = r.staff_id === me.id;
  const titleStage = { "課長": "主務課長", "課長補佐": "課長補佐", "係長": "係長" }[me.title];
  const can = (stage) => {
    if (prog.done.includes(stage) || r.status === "取り消し") return false;
    if (["起票", "従事者確認", "振替確認（本人）"].includes(stage)) return mine;
    if (["係長", "課長補佐", "主務課長"].includes(stage))
      return me.role === "幹部職員" && titleStage === stage && !mine;
    if (stage === "審査") return me.role === "給与担当" && r.status === "承認済み";
    if (stage === "未消化分振替確認") return mine || me.role === "幹部職員";
    return false; // 「確認」は承認ボタンで行う
  };
  const btns = prog.missing.filter(can).map((stage) =>
    `<button type="button" class="btn btn-sub btn-small" data-stamp="${esc(stage)}" data-id="${r.id}">「${esc(stage)}」に印を付ける</button>`);
  return `<p class="progress">印の進み具合 ${prog.done.length}／${prog.stages.length}` +
    (prog.missing.length ? `（まだ: ${prog.missing.map(esc).join("、")}）` : "（そろっています）") +
    `</p>` + (btns.length ? `<div class="stamp-btns">${btns.join(" ")}</div>` : "");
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
      '<p class="empty">記録がまだありません。<a href="#input-section">記録の入力</a>から1件ずつ入力してください。対象の月を変えると、他の月の記録が見えます。</p>';
    return;
  }
  $("#record-list").innerHTML = `<table>
    <thead><tr><th>日付</th><th>職員</th><th>種類</th><th>時間</th><th>状態</th><th>期限・残り</th><th>理由</th><th class="no-print">操作</th></tr></thead>
    <tbody>${records.map((r) => `<tr>
      <td data-label="日付">${esc(r.date)}</td><td data-label="職員">${esc(r.staff_name)}</td>
      <td data-label="種類">${esc(r.kind)}${r.leave_kind ? `（${esc(r.leave_kind)}）` : ""}${r.holiday_work ? "・休日出勤" : ""}</td>
      <td data-label="時間">${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}<br>` : ""}実際 ${fmt(r.minutes)}${r.break_minutes_total ? `<br>休憩 ${fmt(r.break_minutes_total)}を除く` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います（差 ${fmt(r.order_difference.diff_minutes)}）</span>` : ""}</td>
      <td data-label="状態"><span class="tag">${esc(r.status)}</span>${r.leave_status ? ` <span class="tag ${r.leave_status === "期限切れ" ? "tag-alert" : ""}">${esc(r.leave_status)}</span>` : ""}</td>
      <td data-label="期限・残り">${r.kind === "振替・代休"
        ? (r.deadline ? `期限 ${esc(r.deadline)}` : "期限は未確定") + `／残り ${fmt(r.remaining_minutes)}`
        : ""}</td>
      <td data-label="理由">${esc(r.reason)}${r.return_reason ? `<br><span class="tag tag-warn">差し戻しの理由: ${esc(r.return_reason)}</span>` : ""}</td>
      <td data-label="操作" class="no-print">${recordActions(r)}${stampButtons(r)}</td></tr>`).join("")}
    </tbody></table>`;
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
    ${book.near_sixty && book.form === "60時間以下用"
      ? '<p class="band">月の累計が60時間に近づいています。60時間を超えると60時間超用の形（追加の割増）になります。</p>' : ""}
    <table class="ledger"><tbody>
    <tr><th>会計</th><td>${esc(exp.account || "未記入")}</td><th>款・項・目</th>
      <td>${esc(exp.kan || "―")}・${esc(exp.kou || "―")}・${esc(exp.moku || "―")}</td>
      <th>事業</th><td>${esc(exp.business || "未記入")}</td><th>予算所属</th><td>${esc(exp.budget_dept || "未記入")}</td></tr>
    <tr><th>課</th><td>${esc(s.dept)}</td><th>職員番号</th><td>${esc(s.id)}</td>
      <th>氏名</th><td>${esc(s.name)}</td><th>職</th><td>${esc(s.title || "未記入")}</td></tr>
    <tr><th>決裁</th><td colspan="7">主務課長／課長補佐／係長（各行の印の欄に表示）</td></tr>
    </tbody></table></div>`;
  if (!book.rows.length) {
    $("#orderbook").innerHTML = head +
      '<p class="empty">この月の時間外の記録はありません。<a href="#input-section">記録の入力</a>から入力してください。</p>';
    return;
  }
  const rows = book.rows.map((r) => `<tr>
    <td class="col-date">${esc(r.date.slice(5))}（${esc(r.weekday)}）<br>${esc(r.day_type)}<br>${esc(r.status)}${r.status !== "承認済み" ? "<br>（累計外）" : ""}<br>累計 ${fmtHours(r.cumulative_minutes)}</td>
    <td class="col-reason">${esc(r.reason)}</td>
    <td class="col-order">実際 ${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}` : "―"}（${fmt(r.minutes)}）<br>命令 ${r.order_start ? `${esc(r.order_start)}〜${r.order_end_next_day ? "翌日" : ""}${esc(r.order_end)}` : "―"}${r.change_start ? `<br>変更 ${esc(r.change_start)}〜${r.change_end_next_day ? "翌日" : ""}${esc(r.change_end)}` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います（差 ${fmt(r.order_difference.diff_minutes)}）</span>` : ""}<br>命令者 ${esc(r.commander || "―")}<br>従事者 ${stampText(r.stamps, "従事者確認")}</td>
    ${catCells(r.categories)}
    <td class="col-num">${r.weekly_excess_minutes === null ? "未確定" : fmtHours(r.weekly_excess_minutes)}</td>
    <td class="col-sub">${r.sub_date ? `${esc(r.sub_date)}<br>${esc(r.sub_start || "")}〜${esc(r.sub_end || "")}` : "―"}</td>
    <td class="col-note">${(r.breaks || []).map((b) => b.start ? `${esc(b.start)}〜${b.end_next_day ? "翌日" : ""}${esc(b.end)} ${esc(b.note)}` : `${fmt(b.minutes)} ${esc(b.note)}`).join("<br>") || "―"}</td>
    <td class="col-stamp">係長 ${stampText(r.stamps, "係長")}<br>課長補佐 ${stampText(r.stamps, "課長補佐")}<br>主務課長 ${stampText(r.stamps, "主務課長")}</td>
  </tr>`).join("");
  $("#orderbook").innerHTML = head + `<div class="ledger-wrap"><table class="ledger ledger-order">
    <thead><tr><th>日付・区分<br>状態・累計</th><th>従事事務の内容</th><th>実際・勤務命令・変更<br>命令者・従事者</th>
    <th>A<br>125%</th><th>B<br>150%</th><th>C<br>135%</th><th>D<br>160%</th>
    <th>B<br>60超・通常</th><th>E<br>60超・深夜</th>
    <th>週超<br>0.25対象</th><th>振替・代休<br>の指定</th>
    <th>備考（休憩・休息等）</th><th>決裁</th></tr></thead>
    <tbody>${rows}</tbody>
    <tfoot>
    <tr><th colspan="3">合計（承認済み。時間数）</th>${catCells(book.totals_approved || {})}
    <td>${book.weekly_excess_total === null ? "未確定" : fmtHours(book.weekly_excess_total)}</td>
    <td colspan="3">起票・確認・審査は各行の印と履歴で確認できます</td></tr>
    <tr><th colspan="3">承認待ち（仮の区分。給与CSVには入れません）</th>${catCells(book.totals_pending || {})}
    <td colspan="3"></td></tr>
    </tfoot>
    </table></div>
    <p class="note">区分の率と深夜（22時〜翌5時）、60時間の境目は、${esc(book.ledger_source)}によります。累計は承認済みの記録だけを数え、休日勤務を含めません（週休日の分は含めます。時間外勤務命令簿の留意事項）。承認前の行の区分は仮の表示で、給与CSVの区分と一致します。金額（時間単価・手当額）は計算しません。</p>`;
}
function renderLeaveBook(book) {
  const s = book.staff;
  const nextDeadline = book.rows.filter((r) => r.deadline && r.balance_minutes > 0)
    .map((r) => r.deadline).sort()[0];
  const head = `<div class="ledger-head"><h3>振替等命令（代休日指定）確認簿 ${esc(book.month)}</h3>
    <p class="big">あと取れる振替・代休は ${fmt(book.undigested_minutes)}${nextDeadline ? `（いちばん近い期限 ${jpDate(nextDeadline)}）` : "（期限は未確定）"}</p>
    <p class="note">帳票の数字は時間数（小数、例: 7.75時間）で示しています。入口と一覧は「○時間○分」です。</p>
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
    <td>${esc(r.date)}<br>実際 ${r.start_time ? `${esc(r.start_time)}〜${r.end_next_day ? "翌日" : ""}${esc(r.end_time)}` : "―"}${r.order_start ? `<br>命令 ${esc(r.order_start)}〜${r.order_end_next_day ? "翌日" : ""}${esc(r.order_end)}` : ""}${r.order_difference ? `<br><span class="tag tag-warn">命令と実際が違います</span>` : ""}</td>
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

function renderBasis() {
  const rows = Object.entries(summary.settings).map(([key, v]) => `<tr>
    <td>${esc(SETTING_LABELS[key] || key)}</td>
    <td>${esc(settingValueText(key, v.value))}</td>
    <td>${esc(v.source)}</td><td>${esc(v.effective ? jpDate(v.effective) : "未定")}</td></tr>`).join("");
  const leaveBasis = records.filter((r) => r.kind === "振替・代休")
    .map((r) => `<li>${esc(r.staff_name)}さん ${jpDate(r.date)} の休日出勤：${esc(r.deadline_basis || "")}</li>`).join("");
  const catLabels = { A: "A125%（勤務日・通常）", B: "B150%（勤務日・深夜）",
    C: "C135%（週休日・休日・通常）", D: "D160%（週休日・休日・深夜）",
    B_125: "B（60時間超・通常150%）", B_135: "B（60時間超・通常150%）",
    E_150: "E（60時間超・深夜175%）", E_160: "E（60時間超・深夜175%）",
    "時刻なし": "時刻なし（区分未定）" };
  const perRecord = records.filter((r) => r.kind === "時間外").map((r) => {
    const cats = Object.entries(r.categories || {})
      .map(([k, v]) => `${catLabels[k] || k} ${fmt(v)}`).join("、") || "なし";
    return `<li>${esc(r.staff_name)}さん ${jpDate(r.date)}（${esc(r.day_type || "")}、${esc(r.status)}）：${cats}</li>`;
  }).join("");
  $("#basis-box").innerHTML = `
    <p class="note">計算は分単位の整数で行い、入口では「○時間○分」、帳票では時間数（小数）で表示しています。未確定の数値は判定に使っていません。</p>
    <p class="note">実際の時間は「終了−開始−休憩」で計算します。開始・終了が22時と翌5時の境目をまたぐ場合は、その境目で時間を分けて区分ごとに数えます。休憩が深夜帯にかかる場合は、休憩分をその帯から引きます。命令の時間と実際の時間が違う場合は、実際の時間で計算し、違いを一覧と帳票に示します。</p>
    <table><thead><tr><th>区分（その日の区分）</th><th>通常（5時〜22時）</th><th>深夜（22時〜翌5時）</th></tr></thead>
    <tbody>
    <tr><td>勤務日</td><td>A 125%</td><td>B 150%</td></tr>
    <tr><td>週休日・休日</td><td>C 135%</td><td>D 160%</td></tr>
    <tr><td>月の累計（休日勤務を含めない）が60時間を超えた分</td><td>150%</td><td>175%</td></tr>
    </tbody></table>
    <p class="note">割増区分、深夜22時〜翌5時、60時間の境目、週38時間45分超の割増0.25は、時間外勤務命令簿の様式（2026-12-12に本人が提供した帳票）が根拠です。累計は承認済みの記録だけを数え、休日勤務を含めません（週休日の分は含めます。同帳票の留意事項「累計時間には休日勤務を含めない」によります）。給与CSVも同じ母集団・同じ計算です。</p>
    <p class="note">日をまたいだ先（翌日）の区分の扱いは未確定です。現在は、記録の日付（開始した日）の区分を、翌日にかかる分にもそのまま使っています。条例・規則・マニュアルで確かめてから決めます。</p>
    <table><thead><tr><th>設定</th><th>値</th><th>根拠の出典</th><th>適用日</th></tr></thead>
    <tbody>${rows}</tbody></table>
    ${perRecord ? `<h3>記録ごとの区分の内訳（表示中の月）</h3><ul>${perRecord}</ul>` : ""}
    ${leaveBasis ? `<h3>振替・代休の期限の根拠</h3><ul>${leaveBasis}</ul>` : ""}`;
}

function renderSettings() {
  $("#settings-fields").innerHTML = Object.entries(summary.settings).map(([key, v]) => `
    <fieldset class="reason-box"><legend>${esc(SETTING_LABELS[key] || key)}</legend>
      <label>値（未確定なら空欄）<input name="${key}_value" value="${v.value === null ? "" : esc(v.value)}"></label>
      <label>根拠の出典<input name="${key}_source" value="${esc(v.source)}"></label>
      <label>適用日（年-月-日）<input name="${key}_effective" inputmode="numeric" placeholder="例: 2026-12-12" value="${esc(v.effective || "")}"></label>
    </fieldset>`).join("");
}

async function loadStaff() {
  const data = await api("/api/staff");
  $("#staff-list").innerHTML = data.staff.map((s) => {
    const e = s.expense || {};
    return `<fieldset class="reason-box"><legend>${esc(s.id)} ${esc(s.name)}さん（${esc(s.role)}）</legend>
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
      </fieldset>`;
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

function syncKindFields() {
  const kind = document.querySelector('#record-form [name="kind"]').value;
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
$("#print-btn").addEventListener("click", () => printOnly("list-section"));

$("#record-form").addEventListener("submit", async (e) => {
  e.preventDefault(); showError(""); showMessage("");
  const f = new FormData(e.target);
  const breaks = [];
  if (f.get("break_start") || f.get("break_end")) {
    breaks.push({ start: f.get("break_start") || null,
                  end: f.get("break_end") || null,
                  end_next_day: f.get("break_end_next_day") === "on",
                  note: f.get("break_note") || "" });
  } else if (f.get("break_length")) {
    breaks.push({ minutes: Number(f.get("break_length")),
                  note: f.get("break_note") || "" });
  }
  const body = {
    id: f.get("id") || undefined, kind: f.get("kind"), date: f.get("date"),
    start_time: f.get("start_time") || null, end_time: f.get("end_time") || null,
    end_next_day: f.get("end_next_day") === "on",
    breaks,
    reason: f.get("reason"),
    holiday_work: f.get("holiday_work") === "on",
    leave_kind: f.get("leave_kind"),
    planned_date: f.get("planned_date") || null,
    taken_date: f.get("taken_date") || null,
    taken_break_minutes: Number(f.get("taken_break_minutes") || 0),
    day_type: f.get("day_type"), commander: f.get("commander"),
    order_start: f.get("order_start") || null, order_end: f.get("order_end") || null,
    order_end_next_day: f.get("order_end_next_day") === "on",
    change_start: f.get("change_start") || null, change_end: f.get("change_end") || null,
    change_end_next_day: f.get("change_end_next_day") === "on",
    worker_confirmed: f.get("worker_confirmed") === "on",
    sub_date: f.get("sub_date") || null, sub_start: f.get("sub_start") || null,
    sub_end: f.get("sub_end") || null,
    sub_end_next_day: f.get("sub_end_next_day") === "on",
    taken_start: f.get("taken_start") || null, taken_end: f.get("taken_end") || null,
    taken_end_next_day: f.get("taken_end_next_day") === "on",
  };
  try {
    await api(body.id ? "/api/records/update" : "/api/records", body);
    showMessage(body.id ? "記録を直しました。" : "記録を入力しました。幹部職員の承認をお待ちください。");
    e.target.reset(); e.target.elements.id.value = "";
    $("#record-submit").textContent = "入力する";
    $("#record-cancel-edit").hidden = true; syncKindFields(); updateActualNote();
    await refresh();
  } catch (err) { showError(err.message); }
});
$("#record-cancel-edit").addEventListener("click", () => {
  const form = $("#record-form"); form.reset(); form.elements.id.value = "";
  $("#record-submit").textContent = "入力する";
  $("#record-cancel-edit").hidden = true; syncKindFields(); updateActualNote();
});

$("#record-list").addEventListener("click", async (e) => {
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
      if (r.leave_kind) form.elements.leave_kind.value = r.leave_kind;
      form.elements.planned_date.value = r.planned_date || "";
      form.elements.taken_date.value = r.taken_date || "";
      form.elements.taken_break_minutes.value = r.taken_break_minutes || 0;
      form.elements.holiday_work.checked = !!r.holiday_work;
      form.elements.worker_confirmed.checked = !!(r.stamps && r.stamps["従事者確認"]);
      form.elements.day_type.value = r.day_type || "勤務日";
      form.elements.commander.value = r.commander || "";
      for (const k of ["order_start", "order_end", "change_start", "change_end",
                       "sub_date", "sub_start", "sub_end", "taken_start", "taken_end"])
        form.elements[k].value = r[k] || "";
      for (const k of ["order_end_next_day", "change_end_next_day",
                       "sub_end_next_day", "taken_end_next_day"])
        form.elements[k].checked = !!r[k];
      const br = (r.breaks || [])[0] || {};
      form.elements.break_start.value = br.start || "";
      form.elements.break_end.value = br.end || "";
      form.elements.break_end_next_day.checked = !!br.end_next_day;
      form.elements.break_length.value = br.minutes ?? "";
      form.elements.break_note.value = br.note || "";
      $("#record-submit").textContent = "直して保存する";
      $("#record-cancel-edit").hidden = false; syncKindFields(); updateActualNote();
      $("#input-section").scrollIntoView();
    } else if (btn.dataset.act === "approve") {
      await api("/api/records/approve", { id: r.id });
      showMessage("承認しました。給与担当が見られるようになりました。");
      await refresh();
    } else if (btn.dataset.act === "cancel" || btn.dataset.act === "return") {
      const label = btn.dataset.act === "cancel" ? "取り消し" : "差し戻し";
      let area = $("#reason-area");
      if (!area) {
        area = document.createElement("div"); area.id = "reason-area";
        $("#record-list").after(area);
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
function printOnly(sectionId) {
  document.body.classList.add("print-" + sectionId);
  const cleanup = () => {
    document.body.classList.remove("print-" + sectionId);
    window.removeEventListener("afterprint", cleanup);
  };
  window.addEventListener("afterprint", cleanup);
  window.print();
  setTimeout(cleanup, 1000);
}
$("#orderbook-print").addEventListener("click", () => printOnly("orderbook-section"));
$("#leavebook-print").addEventListener("click", () => printOnly("leavebook-section"));

function toMin(s) { const [h, m] = s.split(":").map(Number); return h * 60 + m; }
function intervalOf(start, end, nextDay) {
  if (!start || !end) return null;
  const a = toMin(start); let b = toMin(end);
  if (nextDay) b += 24 * 60;
  return [a, b];
}
// 22時と翌5時の境目で分け、休憩はかかった帯から引く（サーバーと同じ計算）
function categoryBreakdown(start, end, nextDay, breaks, dayType) {
  const iv = intervalOf(start, end, nextDay);
  if (!iv || iv[1] <= iv[0]) return null;
  const [a, b] = iv;
  const points = new Set([a, b]);
  for (const boundary of [5 * 60, 22 * 60, 24 * 60, 29 * 60, 46 * 60])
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
    const clock = mid % (24 * 60);
    const night = clock >= 22 * 60 || clock < 5 * 60;
    const key = dayType === "勤務日" ? (night ? "B150%" : "A125%")
                                    : (night ? "D160%" : "C135%");
    cats[key] = (cats[key] || 0) + (y - x);
  }
  const gross = b - a;
  const breakTotal = timed.reduce((t, [bs, be]) => t + (be - bs), 0) + lengthOnly;
  return { gross, breakTotal, actual: gross - breakTotal, cats, lengthOnly,
           crossesMidnight: b > 24 * 60 };
}
function updateActualNote() {
  const form = $("#record-form");
  if (!form || !form.elements.start_time) return;
  const el = form.elements;
  const breaks = [];
  if (el.break_start.value || el.break_end.value)
    breaks.push({ start: el.break_start.value, end: el.break_end.value,
                  end_next_day: el.break_end_next_day.checked });
  else if (el.break_length.value)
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
        ? "" : `区分の内訳は ${cats} です（22時と翌5時の境目で分け、休憩はかかった帯から引いています）。`) +
      (r.lengthOnly ? "休憩の長さだけでは、深夜にかかる分が分からないため、区分の内訳には休憩を反映していません。" : "") +
      (r.crossesMidnight ? "翌日にかかる分の区分は、開始した日の区分で数えています（翌日の区分の扱いは未確定です）。" : "");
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
    takenNote.textContent = takenIv
      ? `取得した時間は、休憩${fmt(Number(el.taken_break_minutes.value || 0))}を除いて${fmt(takenIv[1] - takenIv[0] - Number(el.taken_break_minutes.value || 0))}です。`
      : "";
  }
}
for (const name of ["kind", "day_type", "start_time", "end_time", "end_next_day",
                    "break_start", "break_end", "break_end_next_day",
                    "break_length", "order_start", "order_end",
                    "order_end_next_day", "change_start", "change_end",
                    "change_end_next_day", "taken_start", "taken_end",
                    "taken_end_next_day", "taken_break_minutes"])
  document.querySelector(`#record-form [name="${name}"]`)
    .addEventListener("change", updateActualNote);
document.querySelectorAll("#record-form input, #record-form select")
  .forEach((el) => el.addEventListener("input", updateActualNote));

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
// 試用注記は、サンプル職員が有効な間だけ出す
fetch("/api/sample-note").then((r) => r.json()).then((d) => {
  $("#sample-note").hidden = !d.show_sample_note;
}).catch(() => { $("#sample-note").hidden = true; });

refresh().catch(() => { /* 未ログインならログイン画面のまま */ });
